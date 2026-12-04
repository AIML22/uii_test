from tests.support import set_shared_key
import asyncio
import json
import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select, func
from app.config import Settings
from app.main import create_app
from app.db import ApplicationConfig, ExactQuestion, KnowledgeChunk, Message
from app.knowledge import DEFAULT_QUESTIONS, render_answer


def settings_for(tmp_path):
    return Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/faq.db')


def admin_login(client):
    response = client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'})
    assert response.status_code == 200


def test_guest_exact_answers_need_no_key_and_nonmatches_require_key(tmp_path, monkeypatch):
    async def forbidden(*args):
        raise AssertionError('Exact answers must not call the LLM')
    monkeypatch.setattr('app.llm.LLM.answer', forbidden)
    app = create_app(settings_for(tmp_path))
    with TestClient(app) as client:
        client.get('/')
        questions = client.get('/api/questions').json()
        assert [q['question'] for q in questions] == [q['question'] for q in DEFAULT_QUESTIONS]
        assert [q['position'] for q in questions] == [0, 1]
        assert not any('answer' in q for q in questions)
        for question in questions:
            response = client.post('/api/chat', json={'message': question['question']})
            assert response.status_code == 200
            assert response.json()['source'] == 'knowledge_base'
            assert '@услуги' not in response.json()['answer'] and '@режим' not in response.json()['answer']
        assert 'Ремонт шляп' in client.get('/').text
        original = questions[0]['question']
        for changed in [original.lower(), original.replace(' ?', '?'), original[:-1], ' ' + original, original + ' ']:
            assert client.post('/api/chat', json={'message': changed}).status_code == 428
        async def inspect():
            async with app.state.db.sessions() as session:
                assert await session.scalar(select(func.count()).select_from(Message)) == 4
                assert await session.scalar(select(func.count()).select_from(ExactQuestion).where(ExactQuestion.language == 'ru')) == 2
                assert await session.scalar(select(func.count()).select_from(KnowledgeChunk).where(KnowledgeChunk.source == 'exact_faq_ru')) == 2
                assert await session.get(ApplicationConfig, 1)
        asyncio.run(inspect())


def test_only_nonmatch_calls_real_api_client(tmp_path, monkeypatch):
    original_client = httpx.AsyncClient
    calls = []
    async def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'message': {'content': 'Ответ LLM'}}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs))
    with TestClient(create_app(settings_for(tmp_path))) as client:
        client.get('/')
        assert set_shared_key(client, {'api_key': 'test-key', 'base_url': 'https://api.openai.com/v1', 'model': 'test'}).status_code == 200
        exact = client.post('/api/chat', json={'message': DEFAULT_QUESTIONS[0]['question']})
        assert exact.status_code == 200 and exact.json()['source'] == 'knowledge_base'
        assert not calls
        other = client.post('/api/chat', json={'message': 'Какие услуги?'})
        assert other.status_code == 200 and {k: v for k, v in other.json().items() if k != 'message_id'} == {'answer': 'Ответ LLM', 'source': 'llm'}
        assert len(calls) == 1 and calls[0]['messages'][-1]['content'] == 'Какие услуги?'


def test_admin_editing_dynamic_variables_order_permissions_and_restart(tmp_path):
    settings = settings_for(tmp_path)
    with TestClient(create_app(settings)) as client:
        client.get('/')
        assert client.get('/api/application-config').status_code == 401
        audit = client.post('/api/auth/register', json={'login': 'audit-user', 'password': 'personal-password'}).json()['user']
        assert client.put('/api/application-config', json={}).status_code == 422
        admin_login(client)
        assert client.patch(f"/api/users/{audit['id']}", json={'role': 'auditor', 'comment': '', 'context': ''}).status_code == 200
        config = client.get('/api/application-config').json()
        config['services'] = [{'name': 'Чистка', 'price': '500 руб.'}]
        config['hours'] = 'Пн–Пт 10:00–19:00'
        config['questions'] = [config['questions'][1], config['questions'][0], {'question': 'Где вы?', 'answer': '@название: @адрес. @контакты'}]
        assert client.put('/api/application-config', json=config).status_code == 200
        client.cookies.clear(); client.get('/')
        public = client.get('/api/questions').json()
        assert [q['question'] for q in public] == [q['question'] for q in config['questions']]
        assert client.post('/api/chat', json={'message': public[0]['question']}).json()['answer'] == config['hours']
        assert client.post('/api/chat', json={'message': public[1]['question']}).json()['answer'] == 'Чистка — 500 руб.'
        client.post('/api/auth/login', json={'login': 'audit-user', 'password': 'personal-password'})
        assert client.get('/api/application-config').json()['questions'][0]['answer'] == '@режим'
        assert client.put('/api/application-config', json=config).status_code == 403
    with TestClient(create_app(settings)) as client:
        client.get('/')
        assert len(client.get('/api/questions').json()) == 3
        assert client.post('/api/chat', json={'message': config['questions'][0]['question']}).json()['answer'] == config['hours']


def test_validation_atomic_save_and_intentionally_empty_list(tmp_path):
    settings = settings_for(tmp_path)
    app = create_app(settings)
    with TestClient(app) as client:
        admin_login(client)
        config = client.get('/api/application-config').json()
        for questions in [
            [{'question': 'Вопрос?', 'answer': '@неизвестно'}],
            [{'question': 'Вопрос?', 'answer': 'Ответ'}, {'question': 'Вопрос?', 'answer': 'Другой'}],
            [{'question': '  ', 'answer': 'Ответ'}],
            [{'question': 'Вопрос?', 'answer': ''}],
        ]:
            assert client.put('/api/application-config', json=dict(config, name='Не должно сохраниться', questions=questions)).status_code == 422
            assert client.get('/api/application-config').json()['name'] == config['name']
        # Older clients that omit the list don't erase it.
        old_payload = dict(config); old_payload.pop('questions')
        assert client.put('/api/application-config', json=old_payload).status_code == 200
        assert len(client.get('/api/questions').json()) == 2
        async def add_unrelated_chunk():
            async with app.state.db.sessions() as session:
                session.add(KnowledgeChunk(source='future-rag-doc', position=0, content='Сохранить'))
                await session.commit()
        asyncio.run(add_unrelated_chunk())
        assert client.put('/api/application-config', json=dict(config, questions=[])).status_code == 200
        assert client.get('/api/questions').json() == []
    with TestClient(create_app(settings)) as client:
        assert client.get('/api/questions').json() == []
        async def inspect():
            async with client.app.state.db.sessions() as session:
                chunks = (await session.scalars(select(KnowledgeChunk))).all()
                assert len(chunks) == 3 and sum(c.source == 'future-rag-doc' for c in chunks) == 1
                assert sum(c.source == 'exact_faq_en' for c in chunks) == 2
        asyncio.run(inspect())


def test_templates_are_literal_and_not_recursive():
    business = {'name': '<script>Название</script>', 'services': [{'name': 'Ремонт', 'price': '100'}],
                'hours': '10–18', 'contacts': 'mail@example.com @режим', 'address': 'Улица 1'}
    assert render_answer('@контакты', business) == 'mail@example.com @режим'
    assert render_answer('Услуги: @услуги. Время: @режим', business) == 'Услуги: Ремонт — 100. Время: 10–18'


def test_contact_address_templates_preserve_multiline_field_values(tmp_path):
    with TestClient(create_app(settings_for(tmp_path))) as client:
        admin_login(client)
        config = client.get('/api/application-config').json()
        config['contacts'] = 'Телефон: +7 000 000-00-00\n    Почта: hello@example.com'
        config['address'] = 'Город, улица 1\n    Вход со двора'
        config['hours'] = 'Пн–Пт: 10–18\n    Обед: 13–14\n\nСб: 11–16'
        config['questions'] = [{'question': 'Как вас найти?', 'answer': '@контакты\n\n@адрес'}]
        assert client.put('/api/application-config', json=config).status_code == 200
        client.cookies.clear()
        page = client.get('/')
        assert config['hours'] in page.text
        response = client.post('/api/chat', json={'message': 'Как вас найти?'})
        assert response.status_code == 200
        assert {k: v for k, v in response.json().items() if k != 'message_id'} == {'answer': config['contacts'] + '\n\n' + config['address'], 'source': 'knowledge_base'}
