import asyncio
import hmac
import json
import re
import secrets
import time
from typing import Literal
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy import update, select, func, delete
from sqlalchemy.exc import IntegrityError
from .i18n import LANGUAGE
from .presentation import DEFAULT_INTERFACE_TEXTS
from .business import load_business, DEFAULT_SYSTEM_PROMPT
from .dialogs import end_dialog, dialog_list, new_dialog, expire_dialogs
from .knowledge import question_list, replace_questions, validate_template
from .db import User, AuthSession, ApplicationConfig, UserConversation, Conversation, Message, BootstrapAccount, UserDialog, MasterDialog, WorkshopMaster
from .auth import (current_user, hash_password, verify_password, user_data,
                   issue_session, revoke_sessions, token_hash, emergency_admin, user_view)


class LoginInput(BaseModel):
    login: str = Field(min_length=3, max_length=64, pattern=r'^[a-zA-Z0-9_.-]+$')
    password: SecretStr = Field(min_length=1, max_length=256)


class PasswordInput(BaseModel):
    current_password: SecretStr = Field(min_length=1, max_length=256)
    new_password: SecretStr | None = Field(default=None, min_length=1, max_length=256)


class UserInput(BaseModel):
    # Login is deliberately absent: identities cannot be renamed.
    role: Literal['client', 'admin', 'auditor', 'master']
    comment: str = Field(max_length=2000)
    context: str | None = Field(default=None, max_length=6000)
    context_dialog_id: int | None = Field(default=None, gt=0)
    model_config = {'extra': 'forbid'}


class ServiceInput(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    price: str = Field(min_length=1, max_length=500)


class QuestionInput(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    answer: str = Field(min_length=1, max_length=6000)

    @field_validator('question')
    @classmethod
    def clean_question(cls, value):
        if not value.strip() or value != value.strip():
            raise ValueError('Уберите внешние пробелы вопроса')
        return value

    @field_validator('answer')
    @classmethod
    def valid_answer(cls, value):
        if not value.strip():
            raise ValueError('Ответ не может быть пустым')
        return validate_template(value)


class InterfaceTextsInput(BaseModel):
    header_eyebrow: str = Field(default=DEFAULT_INTERFACE_TEXTS['header_eyebrow'], max_length=500)
    header_tagline: str = Field(default=DEFAULT_INTERFACE_TEXTS['header_tagline'], max_length=2000)
    sidebar_heading: str = Field(default=DEFAULT_INTERFACE_TEXTS['sidebar_heading'], max_length=500)
    sidebar_intro: str = Field(default=DEFAULT_INTERFACE_TEXTS['sidebar_intro'], max_length=2000)
    sidebar_note: str = Field(default=DEFAULT_INTERFACE_TEXTS['sidebar_note'], max_length=2000)
    footer_tagline: str = Field(default=DEFAULT_INTERFACE_TEXTS['footer_tagline'], max_length=2000)
    welcome_message: str = Field(default=DEFAULT_INTERFACE_TEXTS['welcome_message'], max_length=2000)


class BusinessInput(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    hours: str = Field(max_length=1000)
    contacts: str = Field(max_length=1000)
    address: str = Field(max_length=1000)
    services: list[ServiceInput] = Field(min_length=1, max_length=30)
    session_timeout_minutes: int | None = Field(default=None, ge=1, le=1440)
    llm_key_ttl_minutes: int | None = Field(default=None, ge=1, le=10080)
    system_prompt: str | None = Field(default=None, min_length=1, max_length=12000)
    interface_texts: InterfaceTextsInput | None = None
    questions: list[QuestionInput] | None = Field(default=None, max_length=100)

    @field_validator('questions')
    @classmethod
    def unique_questions(cls, value):
        if value is not None and len({q.question for q in value}) != len(value):
            raise ValueError('Вопросы не должны повторяться')
        return value


def minimum_password_length(settings):
    return 8 if settings.demo_mode else 12


def reset_password_value(settings, role):
    # Both reset endpoints share the same role-based policy.
    if settings.demo_mode and settings.password_reset_mode == 'demo':
        value = settings.admin_password if role == 'admin' else settings.user_password
        if not minimum_password_length(settings) <= len(value) <= 256:
            raise HTTPException(422, 'Недопустимая длина пароля в конфигурации')
        return value
    return secrets.token_urlsafe(16)


async def bootstrap_demo_user(db, settings):
    # Only the demo client is seeded. Administrator defaults are an emergency
    # login evaluated against the live DB, never an automatically inserted user.
    if settings.demo_mode and settings.admin_login and settings.admin_login.lower() == settings.user_login.lower():
        raise RuntimeError('ADMIN_LOGIN and USER_LOGIN must be different')
    accounts = [(settings.user_login, settings.user_password, 'client')] if settings.demo_mode else []
    async with db.sessions() as session:
        for login, password, role in accounts:
            if not re.fullmatch(r'[a-zA-Z0-9_.-]{3,64}', login) or not minimum_password_length(settings) <= len(password) <= 256:
                raise RuntimeError('Invalid bootstrap login or password length')
            login = login.lower()
            if await session.get(BootstrapAccount, login):
                continue
            existing = await session.scalar(select(User).where(User.login == login))
            session.add(BootstrapAccount(login=login))
            # Restart never overwrites an existing password, profile or role.
            if existing:
                continue
            session.add(User(login=login.lower(), role=role, password_hash=hash_password(password)))
        await session.commit()


async def business_config(session, fallback):
    return await load_business(session, fallback)


async def save_localized_config(session, payload, fallback):
    row_id = 1 if LANGUAGE.get() == 'ru' else 2
    item = await session.get(ApplicationConfig, row_id)
    data = payload.model_dump()
    questions = data.pop('questions')
    old_config = await business_config(session, fallback)
    for field in ('interface_texts', 'session_timeout_minutes', 'llm_key_ttl_minutes', 'system_prompt'):
        if data[field] is None:
            data[field] = old_config[field]
    value = json.dumps(data, ensure_ascii=False)
    if item is None:
        session.add(ApplicationConfig(id=row_id, business_json=value))
    else:
        item.business_json = value
    runtime = await session.get(ApplicationConfig, 0)
    runtime.business_json = json.dumps({name: data[name] for name in ('session_timeout_minutes', 'llm_key_ttl_minutes')})
    if questions is not None:
        await replace_questions(session, questions)
    await session.commit()
    return data


def register_management(app, db, settings, credentials, same_origin, fallback):
    edits = asyncio.Lock()
    attempts = {}

    def clear_legacy_key_cookie(request, response):
        # Old per-browser key cookies have no authority over the shared key.
        response.delete_cookie('llm_session', secure=settings.cookie_secure, httponly=True, samesite='strict')

    async def privileged(request, session, write=False):
        user = await current_user(request, session, required=True)
        allowed = {'admin'} if write else {'admin', 'auditor'}
        if user.role not in allowed:
            raise HTTPException(403, 'Необходимо войти под ролью администратора; аудитору доступен только просмотр')
        return user

    @app.get('/api/auth/me')
    async def me(request: Request):
        async with db.sessions() as session:
            user = await current_user(request, session)
            config = await business_config(session, fallback)
            return {'user': await user_view(session, user, token_hash(request.cookies.get('auth_session', ''))) if user else None, 'session_timeout_minutes': config['session_timeout_minutes']}

    @app.post('/api/activity')
    async def activity(request: Request):
        same_origin(request)
        async with db.sessions() as session:
            user = await current_user(request, session, required=True)
            return {'ok': True, 'user_id': user.id}

    @app.get('/api/dialogs')
    async def own_dialogs(request: Request):
        async with db.sessions() as session:
            user = await current_user(request, session, required=True)
            config = await business_config(session, fallback)
            if user.id:
                await expire_dialogs(session, config['session_timeout_minutes'] * 60, user.id)
                await session.commit()
            return await dialog_list(session, user.id) if user.id else []

    @app.get('/api/dialogs/{conversation_id}')
    async def own_transcript(conversation_id: str, request: Request):
        async with db.sessions() as session:
            user = await current_user(request, session, required=True)
            dialog = await session.scalar(select(UserDialog).where(UserDialog.conversation_id == conversation_id, UserDialog.user_id == user.id))
            if not dialog or (user.role == 'master' and await session.get(MasterDialog, conversation_id)):
                raise HTTPException(404, 'Диалог не найден')
            rows = (await session.scalars(select(Message).where(Message.conversation_id == conversation_id).order_by(Message.id))).all()
            return {'context': dialog.context, 'messages': [{'role': m.role, 'content': m.content} for m in rows]}

    @app.post('/api/auth/{action}')
    async def authenticate(action: Literal['login', 'register'], payload: LoginInput, request: Request):
        same_origin(request)
        # Small process-local rate limit for demo login/registration attempts.
        now = time.monotonic()
        for key in list(attempts):
            attempts[key] = [t for t in attempts[key] if now - t < 60]
            if not attempts[key]:
                del attempts[key]
        addr = request.client.host if request.client else 'unknown'
        bucket = attempts.setdefault(addr, [])
        if len(bucket) >= 20:
            raise HTTPException(429, 'Слишком много попыток. Подождите минуту.')
        bucket.append(now)
        login = payload.login.lower()
        password = payload.password.get_secret_value()
        async with db.sessions() as session:
            user = await session.scalar(select(User).where(User.login == login))
            if action == 'register':
                if login == settings.user_login.lower():
                    raise HTTPException(422, 'Для регистрации измените логин по умолчанию')
                if password == settings.user_password:
                    raise HTTPException(422, 'Для регистрации измените пароль по умолчанию')
                if len(password) < minimum_password_length(settings):
                    raise HTTPException(422, f'Пароль должен содержать не менее {minimum_password_length(settings)} символов')
                if user:
                    raise HTTPException(409, 'Этот логин уже занят')
                # Never accept the requested role during public registration.
                user = User(login=login, role='client', password_hash=hash_password(password))
                session.add(user)
                try:
                    await session.flush()
                except IntegrityError:
                    raise HTTPException(409, 'Этот логин уже занят') from None
            else:
                admin_count = await session.scalar(select(func.count()).select_from(User).where(User.role == 'admin'))
                matches_default = (bool(settings.admin_login and settings.admin_password)
                    and login == settings.admin_login.lower()
                    and hmac.compare_digest(password.encode(), settings.admin_password.encode()))
                if admin_count == 0 and matches_default:
                    user = emergency_admin(settings)
                elif not user or not verify_password(password, user.password_hash):
                    raise HTTPException(401, 'Неверный логин или пароль')
            # Expired sessions are ended by the auth check; keep archived dialog metadata.
            old = request.cookies.get('auth_session')
            if old:
                app.state.bootstrap_sessions.pop(token_hash(old), None)
                await end_dialog(session, token_hash(old))
                await session.execute(delete(AuthSession).where(AuthSession.token_hash == token_hash(old)))
            response = JSONResponse({'user': user_data(user)})
            await issue_session(session, user, response, settings.cookie_secure, app=app)
            await session.commit()
        clear_legacy_key_cookie(request, response)
        return response

    @app.post('/api/logout')
    async def logout(request: Request):
        same_origin(request)
        async with db.sessions() as session:
            token = request.cookies.get('auth_session', '')
            app.state.bootstrap_sessions.pop(token_hash(token), None)
            await end_dialog(session, token_hash(token))
            await session.execute(delete(AuthSession).where(AuthSession.token_hash == token_hash(token)))
            await session.commit()
        response = JSONResponse({'ok': True})
        response.delete_cookie('auth_session', secure=settings.cookie_secure)
        response.delete_cookie('conversation', secure=settings.cookie_secure)
        clear_legacy_key_cookie(request, response)
        return response

    @app.post('/api/account/password')
    async def password_change(payload: PasswordInput, request: Request):
        same_origin(request)
        async with db.sessions() as session:
            user = await current_user(request, session, required=True)
            if getattr(user, 'is_bootstrap', False):
                raise HTTPException(403, 'Назначьте зарегистрированного пользователя администратором. Аварийные данные изменяются только в конфигурации.')
            if not verify_password(payload.current_password.get_secret_value(), user.password_hash):
                raise HTTPException(403, 'Неверный текущий пароль')
            temporary = reset_password_value(settings, user.role) if payload.new_password is None else None
            password = temporary or payload.new_password.get_secret_value()
            if len(password) < minimum_password_length(settings):
                raise HTTPException(422, f'Пароль должен содержать не менее {minimum_password_length(settings)} символов')
            user.password_hash = hash_password(password)
            user.must_change_password = temporary is not None
            await revoke_sessions(session, user.id)
            response = JSONResponse({'ok': True, 'temporary_password': temporary})
            await issue_session(session, user, response, settings.cookie_secure, app=app)
            await session.commit()
        clear_legacy_key_cookie(request, response)
        return response

    @app.get('/api/users')
    async def users(request: Request):
        async with db.sessions() as session:
            await privileged(request, session)
            users = (await session.scalars(select(User).order_by(User.login))).all()
            return [{'id': u.id, 'login': u.login, 'comment': u.comment, 'role': u.role} for u in users]

    @app.get('/api/users/{user_id}')
    async def detail(user_id: int, request: Request):
        async with db.sessions() as session:
            viewer = await current_user(request, session, required=True)
            if viewer.id != user_id and viewer.role not in {'admin', 'auditor'}:
                raise HTTPException(403, 'Доступна только своя учётная запись')
            user = await session.get(User, user_id)
            if not user:
                raise HTTPException(404, 'Пользователь не найден')
            return await user_view(session, user)

    @app.patch('/api/users/{user_id}')
    async def edit(user_id: int, payload: UserInput, request: Request):
        same_origin(request)
        async with edits, db.sessions() as session:
            await privileged(request, session, write=True)
            user = await session.get(User, user_id)
            if not user:
                raise HTTPException(404, 'Пользователь не найден')
            if user.role == 'admin' and payload.role != 'admin':
                count = await session.scalar(select(func.count()).select_from(User).where(User.role == 'admin'))
                if count <= 1:
                    raise HTTPException(409, 'Нельзя убрать роль последнего администратора')
            for name, value in payload.model_dump(exclude={'context', 'context_dialog_id'}).items():
                setattr(user, name, value)
            if payload.context is not None:
                query = select(UserDialog).where(UserDialog.user_id == user.id)
                if payload.context_dialog_id:
                    query = query.where(UserDialog.id == payload.context_dialog_id)
                latest = await session.scalar(query.order_by(UserDialog.id.desc()).limit(1))
                if payload.context_dialog_id and not latest:
                    raise HTTPException(404, 'Диалог не найден')
                if latest:
                    latest.context = payload.context
                else:
                    await new_dialog(session, user, context=payload.context, ended=True)
            await session.commit()
            if user.role == 'admin':
                app.state.bootstrap_sessions.clear()
            return await user_view(session, user)

    @app.delete('/api/users/{user_id}')
    async def delete_user(user_id: int, request: Request):
        same_origin(request)
        async with edits, db.sessions() as session:
            viewer = await privileged(request, session, write=True)
            target = await session.get(User, user_id)
            if not target:
                raise HTTPException(404, 'Пользователь не найден')
            if target.role == 'admin':
                count = await session.scalar(select(func.count()).select_from(User).where(User.role == 'admin'))
                if count <= 1:
                    raise HTTPException(409, 'Нельзя удалить последнего администратора')
            if target.id == viewer.id:
                raise HTTPException(409, 'Нельзя удалить свою текущую учётную запись')
            # Child rows are removed in FK order, in one transaction on both DBs.
            cids = (await session.scalars(select(UserConversation.conversation_id).where(UserConversation.user_id == user_id))).all()
            if cids:
                await session.execute(delete(MasterDialog).where(MasterDialog.conversation_id.in_(cids)))
                await session.execute(delete(UserDialog).where(UserDialog.user_id == user_id))
                await session.execute(delete(Message).where(Message.conversation_id.in_(cids)))
                await session.execute(delete(UserConversation).where(UserConversation.user_id == user_id))
                await session.execute(delete(Conversation).where(Conversation.id.in_(cids)))
            await session.execute(update(MasterDialog).where(MasterDialog.account_id == user_id).values(account_id=None))
            await session.execute(update(WorkshopMaster).where(WorkshopMaster.account_id == user_id).values(account_id=None))
            await revoke_sessions(session, user_id)
            await session.delete(target)
            await session.commit()
        return {'ok': True}

    @app.post('/api/users/{user_id}/reset-password')
    async def reset_password(user_id: int, request: Request):
        same_origin(request)
        async with db.sessions() as session:
            viewer = await privileged(request, session, write=True)
            if viewer.id == user_id:
                raise HTTPException(403, 'Для своего пароля используйте смену или сброс с текущим паролем')
            user = await session.get(User, user_id)
            if not user:
                raise HTTPException(404, 'Пользователь не найден')
            temporary = reset_password_value(settings, user.role)
            user.password_hash = hash_password(temporary)
            user.must_change_password = True
            await revoke_sessions(session, user.id)
            await session.commit()
            return {'temporary_password': temporary}

    @app.get('/api/application-config')
    async def get_business(request: Request):
        async with db.sessions() as session:
            await privileged(request, session)
            return {**await business_config(session, fallback), 'questions': await question_list(session, include_answers=True)}

    @app.put('/api/application-config')
    async def save_business(payload: BusinessInput, request: Request):
        same_origin(request)
        async with db.sessions() as session:
            await privileged(request, session, write=True)
            data = await save_localized_config(session, payload, fallback)
            credentials.purge()
            credentials.ttl = data['llm_key_ttl_minutes'] * 60
            credentials.purge()
        return {'ok': True}
