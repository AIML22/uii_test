"""Master directory and private human conversations."""
import time
from typing import Literal

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import aliased

from .auth import current_user, token_hash
from .db import MasterDialog, Message, User, UserDialog, WorkshopMaster
from .dialogs import new_dialog
from .i18n import tr


DEFAULT_MASTERS = {1: 'мастер-1', 2: 'мастер-2'}


class MasterInput(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    info: str = Field(default='', max_length=1000)
    account_login: str = Field(default='', max_length=64)


class DialogInput(BaseModel):
    master_id: int | None = Field(default=None, gt=0)
    master_user_id: int | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def one_recipient(self):
        if self.master_id is not None and self.master_user_id is not None:
            raise ValueError('Choose one recipient')
        return self


class MessageInput(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


async def seed_masters(db):
    async with db.sessions() as session:
        if not await session.scalar(select(WorkshopMaster.id).limit(1)):
            session.add_all([WorkshopMaster(name=name) for name in DEFAULT_MASTERS.values()])
            await session.commit()


def master_name(master):
    return tr(master.name)


async def active_masters(session):
    return (await session.scalars(
        select(WorkshopMaster).where(WorkshopMaster.active.is_(True)).order_by(WorkshopMaster.id)
    )).all()


def master_choices(accounts):
    return [{'value': f'user-{account.id}', 'name': account.login} for account in accounts]


def default_choices():
    return [{'value': str(id_), 'name': tr(name)} for id_, name in DEFAULT_MASTERS.items()]


def visible_dialogs(query, viewer):
    if viewer.role == 'admin':
        return query
    if viewer.role == 'master':
        return query.where(or_(
            and_(UserDialog.user_id == viewer.id, MasterDialog.conversation_id.is_(None)),
            and_(MasterDialog.account_id == viewer.id, User.role == 'client',
                 MasterDialog.master_id.not_in(DEFAULT_MASTERS)),
        ))
    return query.where(UserDialog.user_id == viewer.id)


def dialog_name(link, master, account_login):
    if not link:
        return 'LLM'
    if link.master_id in DEFAULT_MASTERS:
        return tr(DEFAULT_MASTERS[link.master_id])
    return account_login or master_name(master)


def can_reply(viewer, dialog, link):
    if not link:
        return False
    if link.master_id in DEFAULT_MASTERS:
        return viewer.role == 'admin' or viewer.id == dialog.user_id
    return viewer.id == dialog.user_id or (viewer.role == 'master' and viewer.id == link.account_id)


def master_variables(masters):
    return {f'@master-{m.id}': ' — '.join(filter(None, (master_name(m), m.info))) for m in masters}


def register_masters(app, db, settings, same_origin):
    async def admin(request, session):
        user = await current_user(request, session, required=True)
        if user.role != 'admin':
            raise HTTPException(403, 'Доступно только администратору')

    @app.get('/api/masters')
    async def list_masters(request: Request):
        async with db.sessions() as session:
            viewer = await current_user(request, session, required=True)
            query = select(WorkshopMaster, User.login).outerjoin(
                User, WorkshopMaster.account_id == User.id).order_by(WorkshopMaster.id)
            if viewer.role != 'admin':
                query = query.where(WorkshopMaster.active.is_(True))
            rows = (await session.execute(query)).all()
            return [{'id': master.id, 'name': master_name(master), 'tag': f'@master-{master.id}',
                     'info': master.info, 'active': master.active,
                     **({'stored_name': master.name, 'account_login': login or ''} if viewer.role == 'admin' else {})}
                    for master, login in rows]

    @app.post('/api/masters', status_code=201)
    @app.put('/api/masters/{master_id}')
    async def save_master(payload: MasterInput, request: Request, master_id: int | None = None):
        same_origin(request)
        async with db.sessions() as session:
            await admin(request, session)
            name = payload.name.strip()
            if not name:
                raise HTTPException(422, 'Укажите имя мастера')
            login = payload.account_login.strip().lower()
            account = await session.scalar(select(User).where(User.login == login)) if login else None
            if login and (not account or account.role != 'master'):
                raise HTTPException(422, 'Укажите логин пользователя с ролью мастера')
            master = await session.get(WorkshopMaster, master_id, with_for_update=True) if master_id else WorkshopMaster()
            if not master or (master_id and not master.active):
                raise HTTPException(404, 'Мастер не найден')
            master.name, master.info = name, payload.info.strip()
            master.account_id = account.id if account else None
            session.add(master)
            await session.flush()
            if account and master.id not in DEFAULT_MASTERS:
                # Assign waiting conversations once. Existing assignments stay with their original recipient.
                await session.execute(update(MasterDialog).where(
                    MasterDialog.master_id == master.id, MasterDialog.was_assigned.is_(False)
                ).values(account_id=account.id, was_assigned=True))
            await session.commit()
            return {'id': master.id}

    @app.delete('/api/masters/{master_id}')
    async def delete_master(master_id: int, request: Request):
        same_origin(request)
        async with db.sessions() as session:
            await admin(request, session)
            master = await session.get(WorkshopMaster, master_id, with_for_update=True)
            if not master or not master.active:
                raise HTTPException(404, 'Мастер не найден')
            master.active = False
            await session.commit()
            return {'ok': True}

    @app.get('/api/workshop-recipients')
    async def recipients(request: Request):
        async with db.sessions() as session:
            viewer = await current_user(request, session, required=True)
            if viewer.role == 'master':
                rows = (await session.execute(
                    select(User.id, User.login).join(UserDialog, User.id == UserDialog.user_id)
                    .join(MasterDialog, MasterDialog.conversation_id == UserDialog.conversation_id)
                    .where(User.role == 'client', MasterDialog.account_id == viewer.id,
                           MasterDialog.master_id.not_in(DEFAULT_MASTERS))
                    .distinct().order_by(User.login)
                )).all()
                choices = [{'value': f'client-{id_}', 'name': login} for id_, login in rows]
                return {'start': [], 'filter': choices}

            accounts = (await session.scalars(select(User).where(User.role == 'master').order_by(User.login))).all()
            choices = master_choices(accounts)
            if viewer.role == 'admin':
                return {'start': [], 'filter': choices + default_choices()}
            choices = (choices or default_choices()) if viewer.role == 'client' else []
            return {'start': choices, 'filter': choices}

    @app.post('/api/workshop-dialogs', status_code=201)
    async def start_dialog(payload: DialogInput, request: Request):
        same_origin(request)
        async with db.sessions() as session:
            user = await current_user(request, session, required=True)
            if not user.id:
                raise HTTPException(403, 'Необходимо войти в постоянную учётную запись')
            # Serialize dialog creation for this account on PostgreSQL.
            await session.get(User, user.id, with_for_update=True)
            human = payload.master_id is not None or payload.master_user_id is not None
            if human:
                if user.role != 'client':
                    raise HTTPException(403, 'Новый диалог с мастером может начать клиент')
                if payload.master_user_id is not None:
                    account = await session.get(User, payload.master_user_id, with_for_update=True)
                    if not account or account.role != 'master':
                        raise HTTPException(404, 'Мастер не найден')
                    master = await session.scalar(select(WorkshopMaster).where(
                        WorkshopMaster.account_id == account.id, WorkshopMaster.active.is_(True),
                        WorkshopMaster.id.not_in(DEFAULT_MASTERS)
                    ).order_by(WorkshopMaster.id).limit(1))
                    if master is None:
                        master = WorkshopMaster(name=account.login, account_id=account.id)
                        session.add(master)
                        await session.flush()
                    account_id = account.id
                else:
                    if (payload.master_id not in DEFAULT_MASTERS
                            or await session.scalar(select(User.id).where(User.role == 'master').limit(1))):
                        raise HTTPException(404, 'Мастер не найден')
                    master = await session.get(WorkshopMaster, payload.master_id)
                    account_id = None
                dialog = await new_dialog(session, user, ended=True)
                session.add(MasterDialog(conversation_id=dialog.conversation_id, master_id=master.id,
                                         account_id=account_id, was_assigned=account_id is not None,
                                         updated_at=time.time()))
            else:
                digest = token_hash(request.cookies['auth_session'])
                previous = await session.scalar(select(UserDialog).where(UserDialog.auth_token_hash == digest))
                if previous:
                    previous.ended_at = time.time()
                    previous.auth_token_hash = None
                    await session.flush()
                dialog = await new_dialog(session, user, token_hash=digest)
            await session.commit()
            response = JSONResponse({'conversation_id': dialog.conversation_id}, status_code=201)
            if not human:
                response.set_cookie('conversation', dialog.conversation_id, httponly=True,
                                    samesite='strict', secure=settings.cookie_secure)
            return response

    assigned_account = aliased(User)
    dialog_query = (select(UserDialog, MasterDialog, WorkshopMaster, User.login, assigned_account.login)
                    .join(User, User.id == UserDialog.user_id)
                    .outerjoin(MasterDialog, MasterDialog.conversation_id == UserDialog.conversation_id)
                    .outerjoin(WorkshopMaster, WorkshopMaster.id == MasterDialog.master_id)
                    .outerjoin(assigned_account, assigned_account.id == MasterDialog.account_id))

    @app.get('/api/workshop-dialogs')
    async def list_dialogs(request: Request, recipient: str = 'all', offset: int = 0):
        async with db.sessions() as session:
            viewer = await current_user(request, session, required=True)
            query = visible_dialogs(dialog_query, viewer)
            if recipient == 'llm':
                query = query.where(MasterDialog.conversation_id.is_(None))
            elif recipient != 'all':
                kind, separator, number = recipient.partition('-')
                number = number if separator else kind
                if not number.isascii() or not number.isdigit() or len(number) > 9:
                    raise HTTPException(422, 'Укажите получателя диалога')
                id_ = int(number)
                if separator and kind == 'client' and viewer.role == 'master':
                    query = query.where(UserDialog.user_id == id_, MasterDialog.conversation_id.is_not(None))
                elif separator and kind == 'user' and viewer.role != 'master':
                    query = query.where(MasterDialog.account_id == id_, MasterDialog.master_id.not_in(DEFAULT_MASTERS))
                elif not separator and viewer.role != 'master':
                    query = query.where(MasterDialog.master_id == id_)
                else:
                    raise HTTPException(422, 'Укажите получателя диалога')
            rows = (await session.execute(query.order_by(
                func.coalesce(MasterDialog.updated_at, UserDialog.last_activity).desc(), UserDialog.id.desc()
            ).offset(max(0, offset)).limit(50))).all()
            return [{'conversation_id': dialog.conversation_id, 'client': login,
                     'master_name': dialog_name(link, master, account_login),
                     'started_at': dialog.started_at}
                    for dialog, link, master, login, account_login in rows]

    async def dialog_access(session, request, cid):
        viewer = await current_user(request, session, required=True)
        row = (await session.execute(visible_dialogs(dialog_query, viewer)
                                     .where(UserDialog.conversation_id == cid))).one_or_none()
        if row is None:
            raise HTTPException(404, 'Диалог не найден')
        return viewer, row

    @app.get('/api/workshop-dialogs/{cid}')
    async def transcript(cid: str, request: Request):
        async with db.sessions() as session:
            viewer, (dialog, link, master, login, account_login) = await dialog_access(session, request, cid)
            rows = (await session.scalars(select(Message).where(Message.conversation_id == cid)
                                          .order_by(Message.id))).all()
            return {'master_name': dialog_name(link, master, account_login), 'client': login,
                    'can_write': can_reply(viewer, dialog, link),
                    'messages': [{'role': m.role, 'content': m.content} for m in rows]}

    @app.post('/api/workshop-dialogs/{cid}/messages', status_code=201)
    async def send_message(cid: str, payload: MessageInput, request: Request):
        same_origin(request)
        async with db.sessions() as session:
            viewer, (dialog, link, master, login, account_login) = await dialog_access(session, request, cid)
            if not can_reply(viewer, dialog, link):
                raise HTTPException(403, 'Отправлять сообщения могут только участники диалога')
            text = payload.message.strip()
            if not text:
                raise HTTPException(422, 'Введите сообщение')
            role: Literal['user', 'master'] = 'user' if viewer.id == dialog.user_id else 'master'
            session.add(Message(conversation_id=cid, role=role, content=text))
            link.updated_at = time.time()
            await session.commit()
            return {'role': role, 'content': text}
