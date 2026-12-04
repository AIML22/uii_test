from fastapi.testclient import TestClient
from tests.support import seed_admin, set_shared_key
from app.config import Settings
from app.main import create_app
from app.session_llm import SessionCredentials

PASSWORD = 'testing-password-123'


def settings_for(tmp_path):
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/accounts.db',
                    admin_login='owner', admin_password=PASSWORD, demo_mode=False, password_reset_mode='random')
    seed_admin(settings)
    return settings


def login(client, name, password=PASSWORD):
    client.cookies.clear()
    result = client.post('/api/auth/login', json={'login': name, 'password': password})
    assert result.status_code == 200, result.text
    client.get('/')
    return result.json()['user']


def register(client, name):
    client.cookies.clear()
    result = client.post('/api/auth/register', json={'login': name, 'password': PASSWORD})
    assert result.status_code == 200, result.text
    client.get('/')
    return result.json()['user']


def test_roles_passwords_config_and_restart(tmp_path):
    settings = settings_for(tmp_path)
    app = create_app(settings)
    new_password = 'changed-password-456'
    with TestClient(app) as client:
        alice = register(client, 'alice')
        assert alice['role'] == 'client' and alice['password'] == '********'
        assert client.get('/api/users').status_code == 403
        assert client.get('/api/application-config').status_code == 403
        assert client.patch(f"/api/users/{alice['id']}", json={'role': 'admin', 'comment': '', 'context': ''}).status_code == 403
        assert client.post('/api/auth/register', json={'login': 'ALICE', 'password': PASSWORD}).status_code == 409
        audit = register(client, 'audit')
        owner = login(client, 'owner')
        assert owner['role'] == 'admin'
        assert len(client.get('/api/users').json()) == 3
        assert client.patch(f"/api/users/{audit['id']}", json={'role': 'auditor', 'comment': 'Проверяющий', 'context': ''}).status_code == 200
        # Login cannot be changed, even by an admin through a crafted request.
        assert client.patch(f"/api/users/{alice['id']}", json={'login': 'other', 'role': 'client', 'comment': '', 'context': ''}).status_code == 422
        assert client.patch(f"/api/users/{owner['id']}", json={'role': 'client', 'comment': '', 'context': ''}).status_code == 409
        edited = {'role': 'client', 'comment': 'Постоянный клиент', 'context': 'Шляпа из фетра'}
        assert client.patch(f"/api/users/{alice['id']}", json=edited).status_code == 200
        assert client.patch(f"/api/users/{alice['id']}", json=dict(edited, context='x' * 6001)).status_code == 422
        business = client.get('/api/application-config').json()
        business['name'] = 'Новая мастерская'
        assert client.put('/api/application-config', json=business).status_code == 200
        assert 'Новая мастерская' in client.get('/').text
        login(client, 'audit')
        assert client.get('/api/users').status_code == 200
        assert client.get('/api/application-config').status_code == 200
        assert client.get(f"/api/users/{alice['id']}").json()['password'] == '********'
        assert client.patch(f"/api/users/{alice['id']}", json=edited).status_code == 403
        assert client.put('/api/application-config', json=business).status_code == 403
        assert client.post(f"/api/users/{alice['id']}/reset-password").status_code == 403
        # An auditor can change only their own password, with proof of the old one.
        assert client.post('/api/account/password', json={'current_password': 'wrong', 'new_password': new_password}).status_code == 403
        assert client.post('/api/account/password', json={'current_password': PASSWORD, 'new_password': new_password}).status_code == 200
        client.cookies.clear()
        assert client.post('/api/auth/login', json={'login': 'audit', 'password': PASSWORD}).status_code == 401
        login(client, 'audit', new_password)
        login(client, 'owner')
        temporary = client.post(f"/api/users/{alice['id']}/reset-password").json()['temporary_password']
        assert len(temporary) >= 12 and temporary != PASSWORD
        login(client, 'alice', temporary)
        assert client.get('/api/auth/me').json()['user']['must_change_password']
        assert client.get(f"/api/users/{owner['id']}").status_code == 403
        assert client.post('/api/account/password', json={'current_password': temporary, 'new_password': new_password}).status_code == 200
    # Database survives an application restart, including roles, comments and hashes.
    with TestClient(create_app(settings)) as client:
        login(client, 'alice', new_password)
        assert client.get('/api/auth/me').json()['user']['comment'] == 'Постоянный клиент'
        login(client, 'owner')
        assert client.get('/api/application-config').json()['name'] == 'Новая мастерская'
    raw = (tmp_path / 'accounts.db').read_bytes()
    assert PASSWORD.encode() not in raw and new_password.encode() not in raw and temporary.encode() not in raw


def test_chat_ownership_and_context(tmp_path):
    class Fake:
        def __init__(self): self.history = []
        async def answer(self, history):
            self.history = history
            return 'x' * 7000 if history[-1]['content'] == 'длинный' else 'Уточните размер'
    fake = Fake()
    settings = settings_for(tmp_path)
    app = create_app(settings, fake)
    with TestClient(app) as client:
        alice = register(client, 'alice')
        assert client.post('/api/chat', json={'message': 'Нужна шляпа'}).status_code == 200
        own = client.get('/api/auth/me').json()['user']
        assert 'Нужна шляпа' in own['context']
        assert client.post('/api/chat', json={'message': 'Размер 58'}).status_code == 200
        assert fake.history[0]['role'] == 'system' and 'Нужна шляпа' in fake.history[0]['content']
        assert client.post('/api/chat', json={'message': 'длинный'}).status_code == 200
        assert len(client.get('/api/auth/me').json()['user']['context']) == 6000
        cid = client.cookies.get('conversation')
        register(client, 'bob')
        # A stolen conversation identifier alone cannot expose another account's chat.
        client.cookies.set('conversation', cid, domain='testserver.local', path='/')
        assert client.post('/api/chat', json={'message': 'Чужой чат'}).status_code == 403
        assert 'Нужна шляпа' not in client.get('/').text
        client.post('/api/logout')
        client.cookies.set('conversation', cid, domain='testserver.local', path='/')
        assert 'Нужна шляпа' not in client.get('/').text


def test_shared_llm_thirty_minutes_survives_identity_switch(tmp_path):
    settings = settings_for(tmp_path)
    app = create_app(settings)
    config = {'api_key': 'temporary-llm-key', 'base_url': 'https://api.openai.com/v1', 'model': 'test'}
    with TestClient(app) as client:
        client.get('/')
        assert set_shared_key(client, config).status_code == 200
        register(client, 'alice')
        assert client.get('/api/llm-status').json()['configured']
        assert set_shared_key(client, config).status_code == 200
        client.post('/api/logout')
        assert client.get('/api/llm-status').json()['configured']
    store = SessionCredentials()
    assert store.ttl == 1800
    sid = store.save(None, 'temporary', 'https://api.openai.com/v1', 'test')
    original = store.entries[sid].touched
    store.get(sid, touch=False)
    assert store.entries[sid].touched == original
    store.entries[sid].touched -= 1801
    assert store.get(sid) is None
    assert b'temporary-llm-key' not in (tmp_path / 'accounts.db').read_bytes()


def test_additive_upgrade_preserves_legacy_history(tmp_path):
    import sqlite3
    path = tmp_path / 'accounts.db'
    cid = '00000000-0000-4000-8000-000000000000'
    with sqlite3.connect(path) as conn:
        conn.executescript('''
        CREATE TABLE conversations (id VARCHAR(36) PRIMARY KEY);
        CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id VARCHAR(36), role VARCHAR(16), content TEXT, created_at DATETIME);
        ''')
        conn.execute('INSERT INTO conversations VALUES (?)', (cid,))
        conn.execute("INSERT INTO messages VALUES (1, ?, 'user', 'Старая история', '2026-11-01 12:00:00')", (cid,))
    with TestClient(create_app(settings_for(tmp_path))) as client:
        client.cookies.set('conversation', cid)
        assert 'Старая история' in client.get('/').text
        assert client.get('/api/auth/me').json()['user'] is None
        login(client, 'owner')
        assert client.get('/api/users').status_code == 200


def test_password_revokes_other_sessions_and_bootstrap_does_not_reset(tmp_path):
    settings = settings_for(tmp_path)
    replacement = 'new-owner-password-789'
    with TestClient(create_app(settings)) as client:
        login(client, 'owner')
        first = client.cookies.get('auth_session')
        login(client, 'owner')
        second = client.cookies.get('auth_session')
        assert client.post('/api/account/password', json={'current_password': PASSWORD, 'new_password': replacement}).status_code == 200
        current = client.cookies.get('auth_session')
        assert current not in (first, second)
        for old in (first, second):
            client.cookies.clear()
            client.cookies.set('auth_session', old)
            assert client.get('/api/auth/me').json()['user'] is None
        client.cookies.clear()
        client.cookies.set('auth_session', current)
        assert client.get('/api/auth/me').json()['user']['role'] == 'admin'
    with TestClient(create_app(settings)) as client:
        client.cookies.set('auth_session', current)
        # Auth sessions persist as hashed tokens, but LLM credentials do not.
        assert client.get('/api/auth/me').json()['user']['role'] == 'admin'
        assert not client.get('/api/llm-status').json()['configured']
        client.cookies.clear()
        assert client.post('/api/auth/login', json={'login': 'owner', 'password': PASSWORD}).status_code == 401
        login(client, 'owner', replacement)
    raw = (tmp_path / 'accounts.db').read_bytes()
    assert current.encode() not in raw and replacement.encode() not in raw
