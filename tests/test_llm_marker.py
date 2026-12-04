from tests.support import set_shared_key
import json
import httpx
import pytest
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app
from app.knowledge import render_answer, validate_template, LLM_ACCESS_NOTICE

QUESTION = 'Расскажите о мастерской'
TEMPLATE = '@LLM\n@название. Услуги: @услуги. Работаем: @режим. Контакты: @контакты. Адрес: @адрес'


def setup_chunk(client, template=TEMPLATE, *, fallback=False):
    assert client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'}).status_code == 200
    config = client.get('/api/application-config').json()
    config.update(name='Мастерская', hours='10–18', contacts='mail@example.com', address='Улица 1',
                  services=[{'name': 'Ремонт', 'price': '500 руб.'}],
                  questions=[{'question': QUESTION, 'answer': template}])
    assert client.put('/api/application-config', json=config).status_code == 200
    client.cookies.clear()
    client.get('/')
    return render_answer(template, config, llm_fallback=fallback)


def set_key(client):
    assert set_shared_key(client, {'api_key': 'marker-test-key', 'base_url': 'https://api.openai.com/v1', 'model': 'test'}).status_code == 200


def mock_api(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))


def test_marker_without_key_uses_rendered_chunk_without_api_call(tmp_path, monkeypatch):
    async def forbidden(*args): raise AssertionError('No key: never call LLM')
    monkeypatch.setattr('app.llm.LLM.answer', forbidden)
    with TestClient(create_app(Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/no-key.db'))) as client:
        expected = setup_chunk(client, fallback=True)
        response = client.post('/api/chat', json={'message': QUESTION})
        assert response.status_code == 200
        assert {k: v for k, v in response.json().items() if k != 'message_id'} == {'answer': expected, 'source': 'knowledge_base'}
        for value in ['Мастерская', 'Ремонт — 500 руб.', '10–18', 'mail@example.com', 'Улица 1']:
            assert value in expected
        assert '@LLM' not in expected and '@услуги' not in expected
        assert expected in client.get('/').text


def test_marker_valid_access_sends_expanded_context_once(tmp_path, monkeypatch):
    calls = []
    async def handler(request):
        calls.append(json.loads(request.content))
        assert request.headers['authorization'] == 'Bearer marker-test-key'
        return httpx.Response(200, json={'choices': [{'message': {'content': 'Ответ по контексту'}}]})
    mock_api(monkeypatch, handler)
    with TestClient(create_app(Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/success.db'))) as client:
        expected = setup_chunk(client)
        set_key(client)
        response = client.post('/api/chat', json={'message': QUESTION})
        assert {k: v for k, v in response.json().items() if k != 'message_id'} == {'answer': 'Ответ по контексту', 'source': 'llm'}
        assert len(calls) == 1  # Completion itself checks access, no models probe.
        messages = calls[0]['messages']
        assert messages[-1] == {'role': 'user', 'content': QUESTION}
        assert messages[-2]['content'].endswith(expected)
        assert '@LLM' not in json.dumps(messages, ensure_ascii=False)
        assert LLM_ACCESS_NOTICE not in json.dumps(messages, ensure_ascii=False)
        assert '@режим' not in messages[-2]['content']


@pytest.mark.parametrize('failure', [401, 403, 404, 429, 500, 'timeout', 'connection', 'json', 'empty', 'shape'])
def test_marker_api_failure_falls_back_without_502(tmp_path, monkeypatch, failure):
    calls = []
    async def handler(request):
        calls.append(request)
        if failure == 'timeout': raise httpx.ReadTimeout('private provider details', request=request)
        if failure == 'connection': raise httpx.ConnectError('private provider details', request=request)
        if failure == 'json': return httpx.Response(200, text='invalid json')
        if failure == 'empty': return httpx.Response(200, json={'choices': [{'message': {'content': '  '}}]})
        if failure == 'shape': return httpx.Response(200, json={'choices': []})
        return httpx.Response(failure, json={'error': 'private provider details'})
    mock_api(monkeypatch, handler)
    with TestClient(create_app(Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/failure.db'))) as client:
        expected = setup_chunk(client, fallback=True)
        set_key(client)
        response = client.post('/api/chat', json={'message': QUESTION})
        assert response.status_code == 200
        assert {k: v for k, v in response.json().items() if k != 'message_id'} == {'answer': expected, 'source': 'knowledge_base'}
        assert 'private' not in response.text and 'marker-test-key' not in response.text
        assert len(calls) == 1
        # Ordinary unmatched questions still fail clearly, not with an invented answer.
        assert client.post('/api/chat', json={'message': 'Другой вопрос'}).status_code == 502


def test_multiple_variables_repeated_marker_and_literal_replacement():
    business = {'name': 'Мастерская', 'hours': '10–18', 'services': [{'name': 'Ремонт', 'price': '500'}],
                'contacts': 'mail@example.com', 'address': 'Улица 1'}
    template = '@LLM @услуги; @режим; @услуги; @название @LLM'
    assert validate_template(template) == template
    assert render_answer(template, business) == 'Ремонт — 500; 10–18; Ремонт — 500; Мастерская'
    assert validate_template('@LLM') == '@LLM'
    assert render_answer('@LLM', business, llm_fallback=True) == LLM_ACCESS_NOTICE
    with pytest.raises(ValueError): validate_template('@llm текст')


def test_notice_from_previous_fallback_is_not_sent_to_working_llm(tmp_path, monkeypatch):
    calls = []
    async def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'message': {'content': 'Подробный ответ'}}]})
    mock_api(monkeypatch, handler)
    with TestClient(create_app(Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/history.db'))) as client:
        setup_chunk(client)
        # Registered user context and chat history both contain the earlier notice.
        assert client.post('/api/auth/register', json={'login': 'context-user', 'password': 'personal-password'}).status_code == 200
        client.get('/')
        first = client.post('/api/chat', json={'message': QUESTION})
        assert LLM_ACCESS_NOTICE in first.json()['answer']
        assert LLM_ACCESS_NOTICE in client.get('/api/auth/me').json()['user']['context']
        set_key(client)
        assert client.post('/api/chat', json={'message': QUESTION}).json()['source'] == 'llm'
        assert len(calls) == 1
        assert LLM_ACCESS_NOTICE not in json.dumps(calls[0]['messages'], ensure_ascii=False)
