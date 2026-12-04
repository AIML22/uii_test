"""Authentication uses salted scrypt hashes; plaintext passwords are never saved."""
import hashlib
import hmac
import secrets
import time
from types import SimpleNamespace
from fastapi import HTTPException
from sqlalchemy import select, delete, func
from .db import User, AuthSession, UserDialog
from .business import load_business
from .dialogs import new_dialog, end_dialog, dialog_list


def hash_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return f'scrypt${salt}${digest}'


def verify_password(password, stored):
    try:
        _, salt, expected = stored.split('$')
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def emergency_admin(settings):
    # This identity is never a row in users: creating a row would immediately
    # violate the condition "no administrator records" that permits fallback.
    return SimpleNamespace(id=0, login=settings.admin_login.lower(), role='admin',
                           comment='Аварийный вход из конфигурации', context='',
                           password_hash='', must_change_password=False, is_bootstrap=True)


async def current_user(request, session, required=False):
    token = request.cookies.get('auth_session', '')
    digest = token_hash(token)
    now = time.time()
    config = await load_business(session)
    timeout = config['session_timeout_minutes'] * 60
    touch = request.method != 'GET' or request.url.path == '/' or request.url.path.startswith('/api/users')
    entry = await session.get(AuthSession, digest) if token else None
    user = None
    if entry:
        dialog = await session.scalar(select(UserDialog).where(UserDialog.auth_token_hash == digest))
        last = dialog.last_activity if dialog else entry.expires - 86400
        if entry.expires > now and now - last < timeout and (not dialog or dialog.ended_at is None):
            user = await session.get(User, entry.user_id)
            if user and dialog is None:
                dialog = await new_dialog(session, user, digest)
                last = dialog.last_activity
            if user and touch:
                dialog.last_activity = now
                entry.expires = int(now + timeout)
                await session.commit()
            elif user and entry.expires != int(last + timeout):
                entry.expires = int(last + timeout)
                await session.commit()
        else:
            await end_dialog(session, digest)
            await session.delete(entry)
            await session.commit()
    bootstrap = request.app.state.bootstrap_sessions
    emergency = bootstrap.get(digest) if token else None
    if not user and emergency:
        admin_count = await session.scalar(select(func.count()).select_from(User).where(User.role == 'admin'))
        if emergency['expires'] > now and now - emergency['last_activity'] < timeout and admin_count == 0:
            user = emergency_admin(request.app.state.settings)
            if touch:
                emergency['last_activity'] = now
            emergency['expires'] = emergency['last_activity'] + timeout
        else:
            bootstrap.pop(digest, None)
    if required and not user:
        raise HTTPException(401, 'Сессия завершена. Войдите в учётную запись')
    return user


async def issue_session(session, user, response, secure, app=None):
    token = secrets.token_urlsafe(32)
    timeout = (await load_business(session))['session_timeout_minutes'] * 60
    if getattr(user, 'is_bootstrap', False):
        app.state.bootstrap_sessions[token_hash(token)] = {'expires': int(time.time()) + timeout, 'last_activity': time.time()}
    else:
        session.add(AuthSession(token_hash=token_hash(token), user_id=user.id, expires=int(time.time()) + timeout))
        dialog = await new_dialog(session, user, token_hash(token))
        response.set_cookie('conversation', dialog.conversation_id, httponly=True, samesite='strict', secure=secure)
    response.set_cookie('auth_session', token, httponly=True, samesite='strict', secure=secure)


async def revoke_sessions(session, user_id):
    dialogs = (await session.scalars(select(UserDialog).where(UserDialog.user_id == user_id, UserDialog.ended_at.is_(None)))).all()
    for dialog in dialogs:
        dialog.ended_at = time.time()
    await session.execute(delete(AuthSession).where(AuthSession.user_id == user_id))


def user_data(user):
    return {'id': user.id, 'login': user.login, 'role': user.role, 'comment': user.comment,
            'context': user.context, 'is_bootstrap': getattr(user, 'is_bootstrap', False), 'password': '********', 'must_change_password': user.must_change_password}


async def user_view(session, user, digest=None):
    data = user_data(user)
    data['dialogs'] = await dialog_list(session, user.id) if user.id else []
    current = await session.scalar(select(UserDialog).where(UserDialog.auth_token_hash == digest, UserDialog.user_id == user.id)) if digest and user.id else None
    data['current_dialog_id'] = current.id if current else None
    data['context'] = current.context if current else (data['dialogs'][0]['context'] if data['dialogs'] else '')
    return data
