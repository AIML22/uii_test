import asyncio
from fastapi.testclient import TestClient
from sqlalchemy import select, func
from app.config import Settings
from app.main import create_app
from app.db import User
from tests.support import seed_admin


def test_registration_always_client_even_with_role_injection(tmp_path):
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/roles.db')
    with TestClient(create_app(settings)) as client:
        for supplied_role in ('admin', 'auditor', 'client'):
            response = client.post('/api/auth/register', json={
                'login': 'registered-' + supplied_role, 'password': 'personal-password', 'role': supplied_role})
            assert response.status_code == 200
            assert response.json()['user']['role'] == 'client'
        async def inspect():
            async with client.app.state.db.sessions() as session:
                assert await session.scalar(select(func.count()).select_from(User).where(User.role == 'admin')) == 0
        asyncio.run(inspect())


def test_fallback_disables_immediately_when_first_admin_is_assigned(tmp_path):
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/fallback.db')
    app = create_app(settings)
    with TestClient(app) as client:
        registered = client.post('/api/auth/register', json={'login': 'real-owner', 'password': 'personal-password'}).json()['user']
        client.cookies.clear()
        response = client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'})
        assert response.status_code == 200 and response.json()['user']['is_bootstrap']
        assert response.json()['user']['id'] == 0
        assert not any(u['login'] == 'admin' for u in client.get('/api/users').json())
        # Emergency mode can render the application and configure its own LLM key
        # without creating a fake user/foreign key in the persistent DB.
        assert client.get('/').status_code == 200
        assert client.post('/api/llm-config', json={'api_key': 'emergency-key', 'base_url': 'https://api.openai.com/v1', 'model': 'test'}).status_code == 200
        assert client.patch(f"/api/users/{registered['id']}", json={'role': 'admin', 'comment': '', 'context': ''}).status_code == 200
        assert client.get('/api/auth/me').json()['user'] is None
        assert client.get('/api/users').status_code == 401
        assert client.get('/api/llm-config?reveal=true').status_code == 401
        assert client.get('/api/llm-status').json()['configured']
        client.cookies.clear()
        assert client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'}).status_code == 401
        assert client.post('/api/auth/login', json={'login': 'real-owner', 'password': 'personal-password'}).status_code == 200
    with TestClient(create_app(settings)) as client:
        assert client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'}).status_code == 401


def test_existing_admin_records_are_not_changed_or_replaced(tmp_path):
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/existing.db')
    seed_admin(settings, login='personal-admin', password='personal-password')
    with TestClient(create_app(settings)) as client:
        assert client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'}).status_code == 401
        assert client.post('/api/auth/login', json={'login': 'personal-admin', 'password': 'personal-password'}).status_code == 200
        assert not any(u['login'] == 'admin' for u in client.get('/api/users').json())
    # Existing default DB records are kept and authenticated against their hash,
    # per the explicit clarification; this is not emergency authentication.
    seed_admin(settings)
    with TestClient(create_app(settings)) as client:
        response = client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'})
        assert response.status_code == 200 and not response.json()['user']['is_bootstrap']
        original = response.json()['user']['id']
        client.post('/api/auth/login', json={'login': 'personal-admin', 'password': 'personal-password'})
        assert client.delete(f'/api/users/{original}').status_code == 200
    with TestClient(create_app(settings)) as client:
        assert client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'}).status_code == 401


def test_recovery_ignores_old_bootstrap_marker_and_never_elevates_existing_client(tmp_path):
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/recover.db')
    seed_admin(settings)
    app = create_app(settings)
    with TestClient(app) as client:
        # Simulate externally removed admin roles; application guards normally
        # prevent removing the last administrator through the user interface.
        async def remove_role():
            async with app.state.db.sessions() as session:
                user = await session.scalar(select(User).where(User.login == 'admin'))
                old_hash = user.password_hash
                user.role = 'client'
                await session.commit()
                return old_hash
        original = asyncio.run(remove_role())
        response = client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'})
        assert response.status_code == 200 and response.json()['user']['is_bootstrap']
        async def inspect():
            async with app.state.db.sessions() as session:
                user = await session.scalar(select(User).where(User.login == 'admin'))
                assert user.role == 'client' and user.password_hash == original
        asyncio.run(inspect())
