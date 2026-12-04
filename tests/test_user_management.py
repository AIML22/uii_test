from tests.support import set_shared_key
import asyncio
import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select, func, event
from tests.support import seed_admin
from app.config import Settings
from app.main import create_app
from app.db import User, Message, Conversation, UserConversation, AuthSession


def settings_for(tmp_path):
    return Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/users.db')


def sign_in(client, login, password):
    client.cookies.clear()
    response = client.post('/api/auth/login', json={'login': login, 'password': password})
    assert response.status_code == 200, response.text
    return response.json()['user']


def test_registration_must_replace_both_configured_defaults(tmp_path):
    settings = settings_for(tmp_path).model_copy(update={'user_login': 'prefill', 'user_password': 'prefill-pass'})
    with TestClient(create_app(settings)) as client:
        for login, password, expected in [
            ('PREFILL', 'different-pass', 'логин'),
            ('fresh-login', 'prefill-pass', 'пароль'),
            ('prefill', 'prefill-pass', 'логин'),
        ]:
            response = client.post('/api/auth/register', json={'login': login, 'password': password})
            assert response.status_code == 422
            assert expected in response.json()['detail']
        response = client.post('/api/auth/register', json={'login': 'fresh-login', 'password': 'different-pass'})
        assert response.status_code == 200
        assert response.json()['user']['role'] == 'client'
        # Existing demo accounts can still sign in with the defaults.
        assert sign_in(client, 'prefill', 'prefill-pass')['role'] == 'client'
        html = client.get('/').text
        assert 'id="inline-auth-form"' in html and 'name="action" value="register"' in html


def test_other_admin_role_edit_and_user_deletion_are_enforced(tmp_path):
    class Fake:
        async def answer(self, history): return 'Тестовый ответ'
    settings = settings_for(tmp_path)
    seed_admin(settings)
    app = create_app(settings, Fake())
    # Verify the deletion order against actual FK enforcement, not SQLite defaults.
    @event.listens_for(app.state.db.engine.sync_engine, 'connect')
    def enable_fk(connection, record):
        cursor = connection.cursor(); cursor.execute('PRAGMA foreign_keys=ON'); cursor.close()
    with TestClient(app) as client:
        response = client.post('/api/auth/register', json={'login': 'second-admin', 'password': 'personal-pass'})
        target = response.json()['user']
        client.get('/')
        cid = client.cookies.get('conversation')
        assert set_shared_key(client, {'api_key': 'transient-test-key', 'base_url': 'https://api.openai.com/v1', 'model': 'test'}).status_code == 200
        assert client.post('/api/chat', json={'message': 'Мой разговор'}).status_code == 200
        target_cookies = httpx.Cookies(client.cookies)
        assert client.delete('/api/users/1').status_code == 403  # client cannot delete
        admin = sign_in(client, 'admin', 'admin12345')
        admin_cookies = httpx.Cookies(client.cookies)
        url = f"/api/users/{target['id']}"
        payload = {'role': 'admin', 'comment': '', 'context': 'контекст'}
        assert client.patch(url, json=payload).status_code == 200
        # Demoting another administrator is allowed while one admin remains.
        assert client.patch(url, json=dict(payload, role='auditor')).status_code == 200
        client.cookies = httpx.Cookies(target_cookies)
        assert client.delete(f"/api/users/{admin['id']}").status_code == 403
        client.cookies = httpx.Cookies(admin_cookies)
        assert client.patch(url, json=payload).status_code == 200
        assert client.delete(f"/api/users/{admin['id']}").status_code == 409
        assert client.delete(url).status_code == 200
        assert all(u['id'] != target['id'] for u in client.get('/api/users').json())
        assert client.get(url).status_code == 404
        client.cookies = httpx.Cookies(target_cookies)
        assert client.get('/api/auth/me').json()['user'] is None
        assert client.get('/api/llm-status').json()['configured']
        assert 'Мой разговор' not in client.get('/').text
        async def inspect():
            async with app.state.db.sessions() as session:
                assert await session.get(User, target['id']) is None
                assert await session.get(Conversation, cid) is None
                assert await session.get(UserConversation, cid) is None
                assert await session.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == cid)) == 0
                assert await session.scalar(select(func.count()).select_from(AuthSession).where(AuthSession.user_id == target['id'])) == 0
        asyncio.run(inspect())


def test_deleted_seed_and_demoted_admin_stay_changed_on_restart(tmp_path):
    settings = settings_for(tmp_path)
    seed_admin(settings)
    with TestClient(create_app(settings)) as client:
        admin = sign_in(client, 'admin', 'admin12345')
        users = client.get('/api/users').json()
        user0 = next(u for u in users if u['login'] == 'user0')
        assert client.delete(f"/api/users/{user0['id']}").status_code == 200
        response = client.post('/api/auth/register', json={'login': 'new-owner', 'password': 'different-pass'})
        owner = response.json()['user']
        sign_in(client, 'admin', 'admin12345')
        payload = {'role': 'admin', 'comment': '', 'context': ''}
        assert client.patch(f"/api/users/{owner['id']}", json=payload).status_code == 200
        sign_in(client, 'new-owner', 'different-pass')
        assert client.patch(f"/api/users/{admin['id']}", json=dict(payload, role='client')).status_code == 200
    with TestClient(create_app(settings)) as client:
        sign_in(client, 'new-owner', 'different-pass')
        users = client.get('/api/users').json()
        assert not any(u['login'] == 'user0' for u in users)
        assert next(u for u in users if u['login'] == 'admin')['role'] == 'client'
        assert client.delete(f"/api/users/{owner['id']}").status_code == 409
