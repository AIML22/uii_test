"""Master directory and private human conversations."""
import time
from typing import Literal

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import aliased

from .auth import current_user, token_hash
from .db import MasterDialog, Message, User, UserDialog, WorkshopMaster
from .dialogs import new_dialog
from .i18n import tr


class MasterInput(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    info: str = Field(default='', max_length=1000)
    account_login: str = Field(default='', max_length=64)


class DialogInput(BaseModel):
    master_id: int | None = Field(default=None, gt=0)


class MessageInput(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


async def seed_masters(db):
    async with db.sessions() as session:
        if not await session.scalar(select(WorkshopMaster.id).limit(1)):
            session.add_all([WorkshopMaster(name='мастер-1'), WorkshopMaster(name='мастер-2')])
            await session.commit()


def master_name(master):
    return tr(master.name)


async def active_masters(session):
    return (await session.scalars(
        select(WorkshopMaster).where(WorkshopMaster.active.is_(True)).order_by(WorkshopMaster.id)
    )).all()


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
            if login and (not account or account.role != 'client'):
                raise HTTPException(422, 'Укажите логин зарегистрированного клиента для учётной записи мастера')
            master = await session.get(WorkshopMaster, master_id, with_for_update=True) if master_id else WorkshopMaster()
            if not master or (master_id and not master.active):
                raise HTTPException(404, 'Мастер не найден')
            master.name, master.info = name, payload.info.strip()
            master.account_id = account.id if account else None
            session.add(master)
            await session.flush()
            if account:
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

    @app.post('/api/workshop-dialogs', status_code=201)
    async def start_dialog(payload: DialogInput, request: Request):
        same_origin(request)
        async with db.sessions() as session:
            user = await current_user(request, session, required=True)
            if not user.id:
                raise HTTPException(403, 'Необходимо войти в постоянную учётную запись')
            # Serialize dialog creation for this account on PostgreSQL.
            await session.get(User, user.id, with_for_update=True)
            if payload.master_id is not None:
                master = await session.get(WorkshopMaster, payload.master_id, with_for_update=True)
                if not master or not master.active:
                    raise HTTPException(404, 'Мастер не найден')
                if master.account_id == user.id:
                    raise HTTPException(422, 'Выберите другого мастера')
                dialog = await new_dialog(session, user, ended=True)
                session.add(MasterDialog(conversation_id=dialog.conversation_id, master_id=master.id,
                                         account_id=master.account_id, was_assigned=master.account_id is not None,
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
            if payload.master_id is None:
                response.set_cookie('conversation', dialog.conversation_id, httponly=True,
                                    samesite='strict', secure=settings.cookie_secure)
            return response

    @app.get('/api/workshop-dialogs')
    async def list_dialogs(request: Request, recipient: str = 'all', offset: int = 0):
        async with db.sessions() as session:
            user = await current_user(request, session, required=True)
            owner = aliased(User)
            query = (select(UserDialog, MasterDialog, WorkshopMaster, owner.login)
                     .join(owner, owner.id == UserDialog.user_id)
                     .outerjoin(MasterDialog, MasterDialog.conversation_id == UserDialog.conversation_id)
                     .outerjoin(WorkshopMaster, WorkshopMaster.id == MasterDialog.master_id))
            if user.role != 'admin':
                query = query.where(MasterDialog.conversation_id.is_not(None),
                                    (UserDialog.user_id == user.id) | (MasterDialog.account_id == user.id))
            if recipient == 'llm':
                query = query.where(MasterDialog.conversation_id.is_(None))
            elif recipient != 'all':
                if not recipient.isascii() or not recipient.isdigit() or len(recipient) > 9:
                    raise HTTPException(422, 'Укажите получателя диалога')
                query = query.where(MasterDialog.master_id == int(recipient))
            rows = (await session.execute(query.order_by(func.coalesce(MasterDialog.updated_at, UserDialog.last_activity).desc(),
                                         UserDialog.id.desc()).offset(max(0, offset)).limit(50))).all()
            return [{'conversation_id': dialog.conversation_id, 'client': login,
                     'master_name': master_name(master) if master else 'LLM',
                     'assigned': bool(link and link.account_id), 'started_at': dialog.started_at,
                     'can_write': bool(link and user.id in (dialog.user_id, link.account_id))}
                    for dialog, link, master, login in rows]

    async def dialog_access(session, request, cid):
        user = await current_user(request, session, required=True)
        dialog, link, master = (await session.execute(
            select(UserDialog, MasterDialog, WorkshopMaster)
            .outerjoin(MasterDialog, MasterDialog.conversation_id == UserDialog.conversation_id)
            .outerjoin(WorkshopMaster, WorkshopMaster.id == MasterDialog.master_id)
            .where(UserDialog.conversation_id == cid)
        )).one_or_none() or (None, None, None)
        participant = bool(link and user.id in (dialog.user_id, link.account_id))
        if not dialog or (not participant and user.role != 'admin'):
            raise HTTPException(404, 'Диалог не найден')
        return user, dialog, link, master, participant

    @app.get('/api/workshop-dialogs/{cid}')
    async def transcript(cid: str, request: Request):
        async with db.sessions() as session:
            user, dialog, link, master, participant = await dialog_access(session, request, cid)
            rows = (await session.scalars(select(Message).where(Message.conversation_id == cid)
                                          .order_by(Message.id))).all()
            return {'master_name': master_name(master) if master else 'LLM', 'assigned': bool(link and link.account_id),
                    'is_master': bool(link), 'can_write': participant, 'messages': [{'role': m.role, 'content': m.content} for m in rows]}

    @app.post('/api/workshop-dialogs/{cid}/messages', status_code=201)
    async def send_message(cid: str, payload: MessageInput, request: Request):
        same_origin(request)
        async with db.sessions() as session:
            user, dialog, link, master, participant = await dialog_access(session, request, cid)
            if not participant:
                raise HTTPException(403, 'Отправлять сообщения могут только участники диалога')
            text = payload.message.strip()
            if not text:
                raise HTTPException(422, 'Введите сообщение')
            role: Literal['user', 'master'] = 'user' if user.id == dialog.user_id else 'master'
            session.add(Message(conversation_id=cid, role=role, content=text))
            link.updated_at = time.time()
            await session.commit()
            return {'role': role, 'content': text}
