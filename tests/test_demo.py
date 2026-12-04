from fastapi.testclient import TestClient
from tests.support import seed_admin
from app.config import Settings
from app.main import create_app


def demo_settings(tmp_path, **kwargs):
    return Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/demo.db', **kwargs)


def sign_in(client, login, password):
    client.cookies.clear()
    response = client.post('/api/auth/login', json={'login': login, 'password': password})
    assert response.status_code == 200, response.text
    return response.json()['user']


def test_default_accounts_inline_login_and_password_policy(tmp_path):
    settings = demo_settings(tmp_path)
    assert settings.demo_mode and settings.password_reset_mode == 'demo'
    seed_admin(settings)
    with TestClient(create_app(settings)) as client:
        page = client.get('/').text
        assert 'id="inline-auth-form"' in page
        assert 'value="user0"' in page and 'value="user0123"' in page
        assert 'admin12345' not in page
        user0 = sign_in(client, 'user0', 'user0123')
        assert user0['role'] == 'client'
        # Own reset uses the user password, not a generated password.
        response = client.post('/api/account/password', json={'current_password': 'user0123'})
        assert response.status_code == 200
        assert response.json()['temporary_password'] == 'user0123'
        ids = {}
        for name in ['demo-client', 'demo-auditor', 'demo-admin']:
            client.cookies.clear()
            response = client.post('/api/auth/register', json={'login': name, 'password': 'demopass'})
            assert response.status_code == 200
            ids[name] = response.json()['user']['id']
        sign_in(client, 'admin', 'admin12345')
        for name, role in [('demo-auditor', 'auditor'), ('demo-admin', 'admin')]:
            assert client.patch(f'/api/users/{ids[name]}', json={'role': role, 'comment': '', 'context': ''}).status_code == 200
        for name, expected in [('demo-client', 'user0123'), ('demo-auditor', 'user0123'), ('demo-admin', 'admin12345')]:
            response = client.post(f'/api/users/{ids[name]}/reset-password')
            assert response.status_code == 200
            assert response.json()['temporary_password'] == expected
        # Administrator's own reset follows the same policy.
        response = client.post('/api/account/password', json={'current_password': 'admin12345'})
        assert response.json()['temporary_password'] == 'admin12345'
        sign_in(client, 'demo-auditor', 'user0123')
        assert client.post('/api/account/password', json={'current_password': 'user0123'}).json()['temporary_password'] == 'user0123'
    raw = (tmp_path / 'demo.db').read_bytes()
    assert b'admin12345' not in raw and b'user0123' not in raw


def test_configurable_demo_defaults_and_random_reset(tmp_path):
    settings = demo_settings(tmp_path, admin_login='demoowner', admin_password='other-admin-pass',
                             user_login='demouser', user_password='other-user-pass', password_reset_mode='random')
    with TestClient(create_app(settings)) as client:
        page = client.get('/').text
        assert 'value="demouser"' in page and 'value="other-user-pass"' in page
        user = sign_in(client, 'demouser', 'other-user-pass')
        sign_in(client, 'demoowner', 'other-admin-pass')
        response = client.post(f"/api/users/{user['id']}/reset-password")
        generated = response.json()['temporary_password']
        assert generated != settings.user_password and len(generated) >= 20


def test_demo_restart_preserves_changed_password_and_normal_mode_has_no_prefill(tmp_path):
    settings = demo_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        sign_in(client, 'user0', 'user0123')
        assert client.post('/api/account/password', json={'current_password': 'user0123', 'new_password': 'changed-demo-pass'}).status_code == 200
    with TestClient(create_app(settings)) as client:
        sign_in(client, 'user0', 'changed-demo-pass')
    normal = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/normal.db', demo_mode=False,
                      password_reset_mode='random', admin_login='', admin_password='')
    with TestClient(create_app(normal)) as client:
        page = client.get('/').text
        assert 'value="user0123"' not in page
        assert client.post('/api/auth/login', json={'login': 'user0', 'password': 'user0123'}).status_code == 401
        assert client.post('/api/auth/register', json={'login': 'normal', 'password': 'eight123'}).status_code == 422
