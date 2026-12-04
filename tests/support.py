"""Explicit persistent-admin fixtures, independent of emergency login behavior."""
import asyncio
from sqlalchemy import select
from app.db import Database, User
from app.auth import hash_password


def seed_admin(settings, login=None, password=None):
    async def seed():
        db = Database(settings.database_url)
        await db.initialize()
        async with db.sessions() as session:
            name = (login or settings.admin_login).lower()
            if not await session.scalar(select(User.id).where(User.login == name)):
                session.add(User(login=name, role='admin', password_hash=hash_password(password or settings.admin_password)))
                await session.commit()
        await db.engine.dispose()
    asyncio.run(seed())


def set_shared_key(client, config=None):
    """Use a separate admin login without changing the scenario user's session."""
    import httpx
    cookies = httpx.Cookies(client.cookies)
    client.cookies.clear()
    settings = client.app.state.settings
    login = client.post('/api/auth/login', json={'login': settings.admin_login, 'password': settings.admin_password})
    assert login.status_code == 200, login.text
    response = client.post('/api/llm-config', json=config or {
        'api_key': 'test-key', 'base_url': 'https://api.openai.com/v1', 'model': 'test'})
    assert response.status_code == 200, response.text
    client.post('/api/logout')
    client.cookies = cookies
    return response
