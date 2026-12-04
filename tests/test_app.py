import asyncio
import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select, func
from app.config import Settings
from app.db import Message
from app.main import create_app
from app.llm import LLM, system_prompt

class FakeLLM:
    def __init__(self):
        self.history = []
    async def answer(self, history):
        self.history = history
        return 'Расскажите о материале шляпы.'

def test_chat_persistence_and_isolation(tmp_path):
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/test.db')
    llm = FakeLLM()
    app = create_app(settings, llm)
    with TestClient(app) as client:
        assert client.post('/api/chat', json={'message': 'Ремонт'}).status_code == 401
        assert client.get('/').status_code == 200
        cookie = client.cookies.get('conversation')
        assert client.post('/api/chat', json={'message': '  '}).status_code == 422
        assert client.post('/api/chat', json={'message': 'x' * 4001}).status_code == 422
        result = client.post('/api/chat', json={'message': '<script>Ремонт</script>'})
        assert result.status_code == 200
        assert result.json()['answer'] == 'Расскажите о материале шляпы.'
        assert '&lt;script&gt;Ремонт&lt;/script&gt;' in client.get('/').text
        assert client.post('/api/chat', json={'message': 'Фетр'}).status_code == 200
        assert [m['role'] for m in llm.history] == ['user', 'assistant', 'user']
    with TestClient(create_app(settings, llm)) as client:
        client.cookies.set('conversation', cookie)
        assert 'Фетр' in client.get('/').text
        client.cookies.clear()
        assert 'Фетр' not in client.get('/').text

def test_provider_failure_does_not_persist_partial_turn(tmp_path):
    class Broken:
        async def answer(self, history):
            raise httpx.ConnectError('secret provider details')
    app = create_app(Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/test.db'), Broken())
    with TestClient(app) as client:
        client.get('/')
        response = client.post('/api/chat', json={'message': 'Ремонт'})
        assert response.status_code == 502
        assert 'secret' not in response.text
        async def count():
            async with app.state.db.sessions() as session:
                return await session.scalar(select(func.count()).select_from(Message))
        assert asyncio.run(count()) == 0

def test_api_request_and_prompt(monkeypatch):
    captured = {}
    async def handler(request):
        import json
        captured.update(json.loads(request.content))
        assert request.headers['authorization'] == 'Bearer test-key'
        return httpx.Response(200, json={'choices': [{'message': {'content': 'Здравствуйте'}}]})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    business = {'services': [], 'hours': 'Не указаны', 'contacts': 'Не указаны'}
    provider = LLM(Settings(llm_mode='api', llm_api_key='test-key'), business)
    assert asyncio.run(provider.answer([{'role': 'user', 'content': 'Здравствуйте'}])) == 'Здравствуйте'
    assert captured['messages'][0]['content'] == system_prompt(business)
    assert captured['messages'][-1]['role'] == 'user'


def test_neon_url_and_driver():
    from app.db import database_url, Database
    url = database_url('postgresql://demo:password@example.neon.tech/neondb?sslmode=require&channel_binding=require')
    assert url.drivername == 'postgresql+psycopg'
    assert url.query['sslmode'] == 'verify-full'
    import certifi
    assert url.query['sslrootcert'] == certifi.where()
    assert url.query['channel_binding'] == 'require'
    db = Database(url.render_as_string(hide_password=False))
    assert db.engine.dialect.is_async
    asyncio.run(db.engine.dispose())
    assert database_url('sqlite+aiosqlite:///./test.db').drivername == 'sqlite+aiosqlite'


def test_render_health_and_secure_cookie(tmp_path):
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/render.db', cookie_secure=True)
    app = create_app(settings, FakeLLM())
    with TestClient(app, base_url='https://testserver') as client:
        assert client.get('/healthz').json() == {'status': 'ok', 'mode': 'session'}
        page = client.get('/')
        assert 'Secure' in page.headers['set-cookie']
        assert client.post('/api/chat', json={'message': 'Ремонт'}).status_code == 200
        from sqlalchemy.exc import OperationalError
        from unittest.mock import patch
        with patch('sqlalchemy.ext.asyncio.AsyncSession.execute', side_effect=OperationalError('SELECT 1', {}, Exception('private details'))):
            response = client.get('/healthz')
            assert response.status_code == 503
            assert 'private' not in response.text


def test_shared_credentials_lifecycle_and_redaction(tmp_path, monkeypatch):
    from tests.support import set_shared_key
    import json
    original = httpx.AsyncClient
    calls = []
    async def handler(request):
        calls.append(request)
        return httpx.Response(200, json={'choices': [{'message': {'content': 'Ответ fake-secret-123'}}]})
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/sessions.db')
    config = {'api_key': 'fake-secret-123', 'base_url': 'https://api.openai.com/v1', 'model': 'test-model'}
    with TestClient(create_app(settings)) as client:
        client.get('/')
        assert client.post('/api/llm-config', json=config).status_code == 401
        set_shared_key(client, config)
        assert config['api_key'] not in str(client.cookies)
        assert client.get('/api/llm-config?reveal=true').status_code == 401
        response = client.post('/api/chat', json={'message': 'Привет ' + config['api_key']})
        assert response.status_code == 200 and response.json()['answer'] == 'Ответ [ключ скрыт]'
        assert calls[-1].headers['authorization'] == 'Bearer fake-secret-123'
        assert config['api_key'] not in calls[-1].content.decode()
        assert config['api_key'] not in client.get('/').text
        client.cookies.clear(); client.get('/')
        assert client.get('/api/llm-status').json()['configured']
        assert client.post('/api/chat', json={'message': 'Привет'}).status_code == 200
        assert client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'}).status_code == 200
        revealed = client.get('/api/llm-config?reveal=true')
        assert revealed.json()['api_key'] == config['api_key']
        assert revealed.headers['cache-control'] == 'no-store'
        for bad in ['http://api.openai.com/v1', 'https://127.0.0.1/v1', 'https://evil.example/v1', 'https://api.openai.com@evil.example/v1']:
            assert client.post('/api/llm-config', json=dict(config, base_url=bad)).status_code == 422
        invalid = client.post('/api/llm-config', json=dict(config, api_key='fake-secret-123' * 400))
        assert invalid.status_code == 422 and 'fake-secret-123' not in invalid.text
        assert client.get('/api/llm-config?reveal=true', headers={'Origin': 'https://evil.example'}).status_code == 403
    with TestClient(create_app(settings)) as client:
        client.get('/')
        assert not client.get('/api/llm-status').json()['configured']
        assert client.post('/api/chat', json={'message': 'Привет'}).status_code == 428
    assert b'fake-secret-123' not in (tmp_path / 'sessions.db').read_bytes()


def test_assets_work_behind_https_reverse_proxy(tmp_path):
    import re
    from hashlib import sha256
    from app.config import ROOT
    app = create_app(Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/proxy.db'))
    # The TLS-terminating proxy can forward HTTP to uvicorn. Resource links must
    # not inherit that internal scheme or rely on trusted forwarded headers.
    with TestClient(app, base_url='http://hat-workshop-demo.onrender.com') as client:
        html = client.get('/').text
        assets = re.findall(r'(?:src|href)="([^"]+)"', html)
        assert len(assets) == 5
        for name in ['style.css', 'locale.js', 'chat.js', 'account.js', 'voice.js']:
            digest = sha256((ROOT / 'app/static' / name).read_bytes()).hexdigest()[:12]
            path = f'/static/{name}?v={digest}'
            assert path in assets
            assert client.get(path).status_code == 200
        assert not any(url.startswith('http:') for url in assets)


def test_postgres_explicit_ca_bundle_and_custom_override():
    import certifi
    import ssl
    from app.db import database_url
    for suffix in ['', '?sslrootcert=system', '?sslmode=require&sslrootcert=system&channel_binding=require']:
        url = database_url('postgresql://demo:password@example.neon.tech/neondb' + suffix)
        assert url.query['sslrootcert'] == certifi.where()
        assert url.query['sslmode'] == 'verify-full'
    # Administrators can still select a private CA for other PostgreSQL servers.
    custom = database_url('postgresql://demo:password@db.example/db?sslrootcert=/custom/ca.pem')
    assert custom.query['sslrootcert'] == '/custom/ca.pem'
    assert custom.query['sslmode'] == 'verify-full'
    context = ssl.create_default_context(cafile=certifi.where())
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert context.cert_store_stats()['x509_ca'] > 0
