import asyncio
import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select, func
from app.config import Settings
from app.main import create_app
from app.db import UserDialog, User, AuthSession, Message, ApplicationConfig
from app.auth import token_hash
from app.knowledge import DEFAULT_QUESTIONS
from tests.support import seed_admin

KEY = {'api_key': 'shared-secret-test-key', 'base_url': 'https://api.openai.com/v1', 'model': 'test'}


def make_settings(tmp_path):
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/lifecycle.db', admin_login='operator', admin_password='operator-password')
    seed_admin(settings)
    return settings


def login(client, name='operator', password='operator-password'):
    client.cookies.clear()
    result = client.post('/api/auth/login', json={'login': name, 'password': password})
    assert result.status_code == 200, result.text
    client.get('/')
    return result.json()['user']


def test_idle_timeout_polling_and_real_activity(tmp_path):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        login(client)
        config = client.get('/api/application-config').json()
        assert config['session_timeout_minutes'] == 10 and config['llm_key_ttl_minutes'] == 30
        config['session_timeout_minutes'] = 1
        assert client.put('/api/application-config', json=config).status_code == 200
        user = client.post('/api/auth/register', json={'login': 'idle-user', 'password': 'personal-password'}).json()['user']
        client.get('/')
        digest = token_hash(client.cookies.get('auth_session'))
        async def age(seconds):
            async with app.state.db.sessions() as session:
                d = await session.scalar(select(UserDialog).where(UserDialog.auth_token_hash == digest))
                d.last_activity -= seconds
                await session.commit()
                return d.last_activity
        last = asyncio.run(age(30))
        assert client.get('/api/auth/me').json()['user']['id'] == user['id']
        client.get('/api/llm-status'); client.get('/api/questions')
        async def last_activity():
            async with app.state.db.sessions() as session:
                return await session.scalar(select(UserDialog.last_activity).where(UserDialog.auth_token_hash == digest))
        assert asyncio.run(last_activity()) == last
        assert client.post('/api/activity').status_code == 200
        assert asyncio.run(last_activity()) > last
        asyncio.run(age(61))
        assert client.get('/api/auth/me').json()['user'] is None
        assert client.post('/api/chat', json={'message': DEFAULT_QUESTIONS[0]['question']}).status_code == 401
        async def inspect():
            async with app.state.db.sessions() as session:
                d = await session.scalar(select(UserDialog).where(UserDialog.auth_token_hash == digest))
                assert d.ended_at is not None
                assert await session.get(AuthSession, digest) is None
        asyncio.run(inspect())
        client.get('/')
        assert not client.cookies.get('auth_session')


def test_shared_key_permissions_fixed_lifetime_and_deletion(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    calls = []
    original = httpx.AsyncClient
    async def handler(request):
        calls.append(request)
        assert request.headers['authorization'] == 'Bearer ' + KEY['api_key']
        return httpx.Response(200, json={'choices': [{'message': {'content': 'Общий ответ'}}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    app = create_app(settings)
    with TestClient(app) as client:
        assert client.get('/api/llm-config?reveal=true').status_code == 401
        login(client)
        config = client.get('/api/application-config').json(); config['llm_key_ttl_minutes'] = 2
        assert client.put('/api/application-config', json=config).status_code == 200
        assert client.post('/api/llm-config', json=KEY).status_code == 200
        assert client.get('/api/llm-config?reveal=true').json()['api_key'] == KEY['api_key']
        saved_at = app.state.credentials.entries['shared'].touched
        client.post('/api/logout'); client.get('/')
        assert client.post('/api/chat', json={'message': 'Вопрос гостя'}).json()['answer'] == 'Общий ответ'
        assert app.state.credentials.entries['shared'].touched == saved_at
        user = client.post('/api/auth/register', json={'login': 'audit-user', 'password': 'personal-password'}).json()['user']
        client.get('/')
        assert client.get('/api/llm-config?reveal=true').status_code == 403
        assert client.post('/api/llm-config', json=KEY).status_code == 403
        assert client.delete('/api/llm-config').status_code == 403
        assert client.post('/api/chat', json={'message': 'Вопрос клиента'}).status_code == 200
        login(client)
        assert client.patch(f"/api/users/{user['id']}", json={'role': 'auditor', 'comment': ''}).status_code == 200
        login(client, 'audit-user', 'personal-password')
        audit = client.get('/api/llm-config?reveal=true')
        assert audit.json()['api_key'] == '********' and audit.json()['read_only']
        assert KEY['api_key'] not in audit.text
        assert client.delete('/api/llm-config').status_code == 403
        assert client.post('/api/llm-config', json=KEY).status_code == 403
        assert app.state.credentials.entries['shared'].touched == saved_at
        app.state.credentials.entries['shared'].touched -= 121
        assert not client.get('/api/llm-status').json()['configured']
        login(client)
        assert client.post('/api/llm-config', json=KEY).status_code == 200
        assert client.delete('/api/llm-config').status_code == 200
        client.post('/api/logout')
        assert not client.get('/api/llm-status').json()['configured']
    assert KEY['api_key'].encode() not in (tmp_path / 'lifecycle.db').read_bytes()


def test_dialog_context_isolation_and_ten_session_retention(tmp_path):
    settings = make_settings(tmp_path)
    class Fake:
        def __init__(self): self.history = []
        async def answer(self, history): self.history = history; return 'Ответ'
    fake = Fake()
    app = create_app(settings, fake)
    with TestClient(app) as client:
        client.post('/api/auth/register', json={'login': 'dialog-user', 'password': 'personal-password'})
        client.get('/')
        client.post('/api/chat', json={'message': 'ONLY_OLD_MARKER'})
        first_cid = client.cookies.get('conversation')
        first_cookies = httpx.Cookies(client.cookies)
        client.post('/api/logout')
        login(client, 'dialog-user', 'personal-password')
        assert client.get('/api/auth/me').json()['user']['context'] == ''
        client.post('/api/chat', json={'message': 'NEW_MARKER'})
        assert 'ONLY_OLD_MARKER' not in str(fake.history)
        assert len(client.get('/api/dialogs').json()) == 2
        assert 'ONLY_OLD_MARKER' in client.get(f'/api/dialogs/{first_cid}').json()['context']
        current_cookies = httpx.Cookies(client.cookies)
        # A second active browser must not change /me context of the first one.
        login(client, 'dialog-user', 'personal-password')
        client.post('/api/chat', json={'message': 'OTHER_BROWSER'})
        client.cookies = current_cookies
        assert 'OTHER_BROWSER' not in client.get('/api/auth/me').json()['user']['context']
        for _ in range(11):
            login(client, 'dialog-user', 'personal-password')
            assert client.post('/api/chat', json={'message': DEFAULT_QUESTIONS[0]['question']}).status_code == 200
        dialogs = client.get('/api/dialogs').json()
        assert len(dialogs) == 10 and all(len(d['context']) <= 6000 for d in dialogs)
        assert client.get(f'/api/dialogs/{first_cid}').status_code == 404
        async def inspect():
            async with app.state.db.sessions() as session:
                uid = await session.scalar(select(User.id).where(User.login == 'dialog-user'))
                assert await session.scalar(select(func.count()).select_from(UserDialog).where(UserDialog.user_id == uid)) == 10
                assert await session.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == first_cid)) == 0
        asyncio.run(inspect())
        client.cookies = first_cookies
        assert client.get('/api/auth/me').json()['user'] is None


def test_system_prompt_settings_aliases_and_restart(tmp_path, monkeypatch):
    import json
    from app.knowledge import render_answer, validate_template
    settings = make_settings(tmp_path)
    calls = []
    original = httpx.AsyncClient
    async def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'message': {'content': 'Ответ'}}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    with TestClient(create_app(settings)) as client:
        login(client)
        config = client.get('/api/application-config').json()
        config['system_prompt'] = 'CUSTOM_SYSTEM: @название, @режим'
        config['hours'] = '09–18'
        config['session_timeout_minutes'] = 17; config['llm_key_ttl_minutes'] = 37
        assert client.put('/api/application-config', json=config).status_code == 200
        assert client.post('/api/llm-config', json=KEY).status_code == 200
        client.get('/')
        assert client.post('/api/chat', json={'message': 'Другой вопрос'}).status_code == 200
        prompt = calls[-1]['messages'][0]['content']
        assert prompt.startswith('CUSTOM_SYSTEM: ' + config['name'] + ', 09–18')
        assert '@режим' not in prompt
        config = client.get('/api/application-config').json()
        config['questions'] = [{'question': 'Раз?', 'answer': 'Два'}]
        assert validate_template('@сессия_минут @ключ_минут @шапка_фраза @вопрос_1 @ответ_1 @system_prompt')
        rendered = render_answer('@сессия_минут @ключ_минут @вопрос_1 @ответ_1 @шапка_фраза', config)
        assert rendered == '17 37 Раз? Два ' + config['interface_texts']['header_tagline']
    with TestClient(create_app(settings)) as client:
        login(client)
        config = client.get('/api/application-config').json()
        assert config['system_prompt'].startswith('CUSTOM_SYSTEM:')
        assert config['session_timeout_minutes'] == 17 and config['llm_key_ttl_minutes'] == 37
        assert not client.get('/api/llm-status').json()['configured']


def test_legacy_context_migrates_once_without_changing_account(tmp_path):
    settings = make_settings(tmp_path)
    from app.db import Database
    async def seed_legacy():
        db = Database(settings.database_url)
        async with db.sessions() as session:
            user = await session.scalar(select(User).where(User.login == 'operator'))
            user.context = 'LEGACY_CONTEXT'
            password_hash = user.password_hash
            await session.commit()
        await db.engine.dispose()
        return password_hash
    old_hash = asyncio.run(seed_legacy())
    with TestClient(create_app(settings)) as client:
        login(client)
        data = client.get('/api/dialogs').json()
        assert len(data) == 2 and data[0]['context'] == ''
        assert data[1]['context'] == 'LEGACY_CONTEXT' and data[1]['ended_at'] is not None
        async def inspect():
            async with client.app.state.db.sessions() as session:
                user = await session.scalar(select(User).where(User.login == 'operator'))
                assert user.password_hash == old_hash and user.role == 'admin'
                assert user.context == ''
        asyncio.run(inspect())
    with TestClient(create_app(settings)) as client:
        login(client)
        assert sum(d['context'] == 'LEGACY_CONTEXT' for d in client.get('/api/dialogs').json()) == 1


def test_guest_and_client_html_have_no_key_form_and_settings_validation(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        assert 'id="llm-dialog"' not in client.get('/').text
        client.post('/api/auth/register', json={'login': 'html-client', 'password': 'personal-password'})
        assert 'id="llm-dialog"' not in client.get('/').text
        login(client)
        html = client.get('/').text
        assert 'id="llm-dialog"' in html
        import re
        form = html.split('id="business-form"', 1)[1].split('</form>', 1)[0]
        labels = re.findall(r'<label[^>]*>(.*?)</label>', form)
        assert labels and all('@' in label for label in labels)
        config = client.get('/api/application-config').json()
        for field in ['session_timeout_minutes', 'llm_key_ttl_minutes']:
            assert client.put('/api/application-config', json=dict(config, **{field: 0})).status_code == 422
        assert client.put('/api/application-config', json=dict(config, system_prompt='')).status_code == 422
