import ast
import asyncio
import json
import re
from pathlib import Path
import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select, func
from app.config import Settings, ROOT
from app.main import create_app
from app.db import ApplicationConfig, ExactQuestion, LegacyExactQuestion, KnowledgeChunk, KnowledgeSeed, Database
from app.i18n import CATALOGS, tr
from tests.support import set_shared_key


def settings_for(tmp_path):
    return Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/languages.db')


def choose(client, code):
    response = client.get('/?lang=' + code)
    assert response.status_code == 200
    return response


def admin(client):
    assert client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'}).status_code == 200


def test_locale_files_cover_literal_ui_and_english_page(tmp_path):
    mapping = CATALOGS['en']['messages']
    for relative in ['templates/index.html', 'static/chat.js', 'static/account.js', 'static/voice.js', 'static/masters.js']:
        source = (ROOT / 'app' / relative).read_text()
        for match in re.finditer(r'''(?:tr|t)\(("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')\)''', source):
            value = ast.literal_eval(match[1])
            if re.search('[А-Яа-яЁё]', value):
                assert value in mapping, value
    assert tr('Пароль должен содержать не менее 12 символов', 'en') == 'The password must contain at least 12 characters'
    with TestClient(create_app(settings_for(tmp_path))) as client:
        page = choose(client, 'en')
        assert '<html lang="en">' in page.text
        for text in ['Hat Workshop', 'Application settings', 'Your message', 'Record voice', 'Every hat has a story. Let us help yours continue.']:
            assert text in page.text
        assert page.headers['content-language'] == 'en'
        assert client.cookies.get('language') == 'en'
        questions = client.get('/api/questions').json()
        assert questions[0]['question'] == CATALOGS['en']['questions'][0]['question']
        result = client.post('/api/chat', json={'message': questions[0]['question']})
        assert result.status_code == 200 and 'Hat repair' in result.json()['answer']
        error = client.post('/api/chat', json={'message': 'Other question'})
        assert error.status_code == 428 and 'Contact an administrator' in error.json()['detail']
        assert 'Шляпная мастерская' in choose(client, 'ru').text
        assert '<html lang="ru">' in choose(client, 'invalid').text


def test_editing_each_language_isolated_and_survives_restart(tmp_path):
    settings = settings_for(tmp_path)
    with TestClient(create_app(settings)) as client:
        admin(client)
        choose(client, 'ru')
        original_ru = client.get('/api/application-config').json()
        choose(client, 'en')
        english = client.get('/api/application-config').json()
        assert english['interface_texts']['header_tagline'] == CATALOGS['en']['business']['interface_texts']['header_tagline']
        english['name'] = 'English-only name'
        english['hours'] = 'Monday\n  Closed on Sunday'
        english['interface_texts']['header_tagline'] = 'English-only slogan'
        english['questions'] = [{'question': 'English-only question?', 'answer': '@название: @режим @LLM'}]
        assert client.put('/api/application-config', json=english).status_code == 200
        assert 'English-only slogan' in client.get('/').text
        assert client.get('/api/questions').json()[0]['question'] == 'English-only question?'
        fallback = client.post('/api/chat', json={'message': 'English-only question?'})
        assert 'A more detailed answer requires LLM access' in fallback.json()['answer']
        choose(client, 'ru')
        assert client.get('/api/application-config').json() == original_ru
        original_ru['name'] = 'Русское название отдельно'
        original_ru['questions'] = [{'question': 'Русский вопрос?', 'answer': '@название'}]
        assert client.put('/api/application-config', json=original_ru).status_code == 200
        choose(client, 'en')
        assert client.get('/api/application-config').json()['name'] == 'English-only name'
        assert client.get('/api/questions').json()[0]['question'] == 'English-only question?'
    with TestClient(create_app(settings)) as client:
        assert 'English-only slogan' in choose(client, 'en').text
        assert 'Русское название отдельно' in choose(client, 'ru').text


def test_legacy_russian_faq_migration_preserves_custom_data(tmp_path):
    settings = settings_for(tmp_path)
    async def seed():
        db = Database(settings.database_url); await db.initialize()
        async with db.sessions() as session:
            data = dict(CATALOGS['ru']['business'], name='Старые настройки')
            session.add(ApplicationConfig(id=1, business_json=json.dumps(data, ensure_ascii=False)))
            chunk = KnowledgeChunk(source='old_faq', position=0, content='Старый ответ')
            session.add(chunk); await session.flush()
            session.add(LegacyExactQuestion(question='Старый вопрос?', chunk_id=chunk.id, position=0))
            session.add(KnowledgeSeed(id=1)); await session.commit()
        await db.engine.dispose()
    asyncio.run(seed())
    with TestClient(create_app(settings)) as client:
        assert 'Старые настройки' in client.get('/').text
        assert client.post('/api/chat', json={'message': 'Старый вопрос?'}).json()['answer'] == 'Старый ответ'
        assert len(client.get('/api/questions').json()) == 1
        choose(client, 'en'); assert len(client.get('/api/questions').json()) == 2
        async def inspect():
            async with client.app.state.db.sessions() as session:
                assert await session.scalar(select(func.count()).select_from(LegacyExactQuestion)) == 0
                assert await session.scalar(select(func.count()).select_from(ExactQuestion).where(ExactQuestion.language == 'ru')) == 1
        asyncio.run(inspect())


def test_admin_translation_saves_target_only_and_rejects_changed_variables(tmp_path, monkeypatch):
    original_client = httpx.AsyncClient
    invalid = False
    sent = []
    async def handler(request):
        sent.append(json.loads(request.content))
        source = json.loads(sent[-1]['messages'][-1]['content'])
        translated = dict(CATALOGS['en']['business'])
        translated['name'] = 'Translated custom workshop'
        translated['questions'] = [{'question': 'Custom translated question?', 'answer': '@название' if not invalid else '@неизвестная'}]
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(translated, ensure_ascii=False)}}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original_client(transport=httpx.MockTransport(handler), **kw))
    with TestClient(create_app(settings_for(tmp_path))) as client:
        admin(client)
        config = client.get('/api/application-config').json()
        config.update(name='Собственная мастерская', questions=[{'question': 'Собственный вопрос?', 'answer': '@название'}])
        assert client.put('/api/application-config', json=config).status_code == 200
        choose(client, 'en')
        assert client.post('/api/application-config/translate').status_code == 428
        set_shared_key(client)
        assert client.post('/api/application-config/translate').status_code == 200
        assert client.get('/api/application-config').json()['name'] == 'Translated custom workshop'
        assert 'Собственная мастерская' in sent[-1]['messages'][-1]['content']
        saved = client.get('/api/application-config').json()
        invalid = True
        assert client.post('/api/application-config/translate').status_code == 502
        assert client.get('/api/application-config').json() == saved
        choose(client, 'ru')
        assert client.get('/api/application-config').json()['name'] == 'Собственная мастерская'


def test_english_model_receives_english_business_and_prompt(tmp_path, monkeypatch):
    original = httpx.AsyncClient; messages = []
    async def handler(request):
        messages.extend(json.loads(request.content)['messages'])
        return httpx.Response(200, json={'choices': [{'message': {'content': 'An English reply'}}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    with TestClient(create_app(settings_for(tmp_path))) as client:
        choose(client, 'en'); set_shared_key(client)
        response = client.post('/api/chat', json={'message': 'Please help me choose a hat'})
        assert response.status_code == 200 and response.json()['answer'] == 'An English reply'
        assert CATALOGS['en']['business']['system_prompt'] in messages[0]['content']
        assert 'Hat repair' in messages[0]['content']
        assert CATALOGS['ru']['business']['system_prompt'] not in messages[0]['content']
