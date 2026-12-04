import asyncio
import json
import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select, func
from app.main import create_app
from app.config import Settings
from app.db import Message, UserDialog
from app.i18n import CATALOGS


def voice_profile(client):
    cookies = httpx.Cookies(client.cookies); client.cookies.clear()
    assert client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'}).status_code == 200
    assert client.post('/api/model-config/voice', json={'api_key': 'VOICE_SECRET_ONLY_RAM', 'base_url': 'https://api.openai.com/v1'}).status_code == 200
    client.post('/api/logout'); client.cookies = cookies


def test_audio_pipeline_saves_text_and_tts_uses_stored_reply(tmp_path, monkeypatch):
    original = httpx.AsyncClient; calls = []
    question = CATALOGS['ru']['questions'][0]['question']
    async def handler(request):
        calls.append(request)
        assert request.headers['authorization'] == 'Bearer VOICE_SECRET_ONLY_RAM'
        if request.url.path.endswith('/transcriptions'):
            assert b'filename="recording.webm"' in request.content and b'gpt-4o-mini-transcribe' in request.content
            return httpx.Response(200, json={'text': question})
        return httpx.Response(200, content=b'test-mp3-audio', headers={'Content-Type': 'audio/mpeg'})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/voice.db')
    app = create_app(settings)
    with TestClient(app) as client:
        client.post('/api/auth/register', json={'login': 'speaker', 'password': 'personal-password'}); client.get('/')
        assert client.post('/api/voice/transcribe', content=b'audio', headers={'Content-Type':'audio/webm'}).status_code == 428
        voice_profile(client)
        assert client.post('/api/voice/transcribe', content=b'audio', headers={'Content-Type':'text/html'}).status_code == 415
        result = client.post('/api/voice/transcribe', content=b'recorded-audio', headers={'Content-Type':'audio/webm;codecs=opus'})
        assert result.status_code == 200
        data = result.json(); assert data['transcript'] == question and data['source'] == 'knowledge_base'
        assert question in client.get('/api/auth/me').json()['user']['context']
        assert data['answer'] in client.get('/api/auth/me').json()['user']['context']
        audio = client.post('/api/voice/synthesize', json={'message_id':data['message_id']})
        assert audio.status_code == 200 and audio.content == b'test-mp3-audio'
        assert audio.headers['cache-control'] == 'no-store'
        assert audio.headers['x-next-offset'] == '-1'
        assert json.loads(calls[-1].content)['input'] == data['answer']
        async def inspect():
            async with app.state.db.sessions() as session:
                assert await session.scalar(select(func.count()).select_from(Message)) == 2
        asyncio.run(inspect())
        client.post('/api/auth/register', json={'login':'other-speaker','password':'personal-password'}); client.get('/')
        assert client.post('/api/voice/synthesize', json={'message_id':data['message_id']}).status_code == 404
        assert 'VOICE_SECRET_ONLY_RAM' not in result.text
    assert b'VOICE_SECRET_ONLY_RAM' not in (tmp_path / 'voice.db').read_bytes()


def test_transcription_saved_without_reply_api_and_voice_errors_are_safe(tmp_path, monkeypatch):
    original = httpx.AsyncClient; fail = False
    async def handler(request):
        if fail: return httpx.Response(401, json={'error':'provider-secret-data'})
        return httpx.Response(200, json={'text':'A spoken custom question'})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw: original(transport=httpx.MockTransport(handler),**kw))
    with TestClient(create_app(Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/fallback.db'))) as client:
        client.get('/?lang=en')
        client.post('/api/auth/register', json={'login':'speech-user','password':'personal-password'}); client.get('/')
        voice_profile(client)
        result = client.post('/api/voice/transcribe', content=b'audio', headers={'Content-Type':'audio/mp4'})
        assert result.status_code == 200 and result.json()['answer'] is None
        assert 'Contact an administrator' in result.json()['detail']
        assert 'A spoken custom question' in client.get('/api/auth/me').json()['user']['context']
        fail = True
        response = client.post('/api/voice/transcribe', content=b'audio', headers={'Content-Type':'audio/ogg'})
        assert response.status_code == 502 and 'provider-secret-data' not in response.text
        assert response.json()['detail'] == 'Could not recognize speech.'
        assert client.post('/api/voice/transcribe', content=b'', headers={'Content-Type':'audio/wav'}).status_code == 422
        assert client.post('/api/voice/transcribe', content=b'x'*(8*1024*1024+1), headers={'Content-Type':'audio/wav'}).status_code == 413


def test_guest_speech_chunks_and_expired_key_block_provider_calls(tmp_path, monkeypatch):
    original = httpx.AsyncClient; inputs = []; failure = False
    async def handler(request):
        inputs.append(json.loads(request.content)['input'])
        if failure:
            return httpx.Response(401, json={'error': 'do-not-expose-provider-data'})
        return httpx.Response(200, content=b'mp3', headers={'Content-Type': 'audio/mpeg'})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    app = create_app(Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/chunks.db'))
    with TestClient(app) as client:
        client.get('/')
        cid = client.cookies.get('conversation')
        text = 'Первая часть ' * 400
        async def seed():
            async with app.state.db.sessions() as session:
                message = Message(conversation_id=cid, role='assistant', content=text)
                session.add(message); await session.commit()
                return message.id
        message_id = asyncio.run(seed())
        voice_profile(client)
        first = client.post('/api/voice/synthesize', json={'message_id': message_id})
        assert first.status_code == 200 and first.headers['x-next-offset'] == '3500'
        second = client.post('/api/voice/synthesize', json={'message_id': message_id, 'offset': 3500})
        assert second.status_code == 200 and second.headers['x-next-offset'] == '-1'
        assert ''.join(inputs) == text
        assert client.post('/api/voice/synthesize', json={'message_id': message_id, 'offset': len(text)}).status_code == 422
        failure = True
        failed = client.post('/api/voice/synthesize', json={'message_id': message_id})
        assert failed.status_code == 502 and 'do-not-expose-provider-data' not in failed.text
        calls_before = len(inputs)
        key = app.state.auxiliary_credentials['voice'].entries['shared']
        key.touched -= 31 * 60
        assert client.post('/api/voice/synthesize', json={'message_id': message_id}).status_code == 428
        assert client.post('/api/voice/transcribe', content=b'audio', headers={'Content-Type': 'audio/webm'}).status_code == 428
        assert len(inputs) == calls_before
