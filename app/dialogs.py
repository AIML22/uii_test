"""Session-scoped context and retention; never mix old sessions into a new prompt."""
import time
from uuid import uuid4
from sqlalchemy import select, delete
from .db import User, UserDialog, Conversation, UserConversation, Message, AuthSession, MasterDialog


async def prune_dialogs(session, user_id):
    old = (await session.scalars(select(UserDialog).where(UserDialog.user_id == user_id,
                                       ~select(MasterDialog.conversation_id).where(
                                           MasterDialog.conversation_id == UserDialog.conversation_id).exists())
                                .order_by(UserDialog.id.desc()).offset(10))).all()
    for dialog in old:
        # Retention includes transcript and auth tokens of discarded sessions.
        if dialog.auth_token_hash:
            await session.execute(delete(AuthSession).where(AuthSession.token_hash == dialog.auth_token_hash))
        cid = dialog.conversation_id
        await session.delete(dialog)
        await session.flush()
        await session.execute(delete(Message).where(Message.conversation_id == cid))
        await session.execute(delete(UserConversation).where(UserConversation.conversation_id == cid))
        await session.execute(delete(Conversation).where(Conversation.id == cid))


async def new_dialog(session, user, token_hash=None, context='', ended=False, cid=None):
    now = time.time()
    if cid is None:
        cid = str(uuid4())
        session.add(Conversation(id=cid))
        await session.flush()
        session.add(UserConversation(conversation_id=cid, user_id=user.id))
    dialog = UserDialog(conversation_id=cid, user_id=user.id, auth_token_hash=token_hash,
                        context=context[-6000:], started_at=now, last_activity=now,
                        ended_at=now if ended else None)
    session.add(dialog)
    await session.flush()
    await prune_dialogs(session, user.id)
    return dialog


async def end_dialog(session, token):
    dialog = await session.scalar(select(UserDialog).where(UserDialog.auth_token_hash == token))
    if dialog and dialog.ended_at is None:
        dialog.ended_at = time.time()


async def expire_dialogs(session, timeout_seconds, user_id=None):
    cutoff = time.time() - timeout_seconds
    query = select(UserDialog).where(UserDialog.ended_at.is_(None), UserDialog.last_activity <= cutoff)
    if user_id is not None:
        query = query.where(UserDialog.user_id == user_id)
    for dialog in (await session.scalars(query)).all():
        dialog.ended_at = dialog.last_activity + timeout_seconds
        if dialog.auth_token_hash:
            await session.execute(delete(AuthSession).where(AuthSession.token_hash == dialog.auth_token_hash))


async def dialog_list(session, user_id):
    rows = (await session.scalars(select(UserDialog).where(UserDialog.user_id == user_id,
                                        ~select(MasterDialog.conversation_id).where(
                                            MasterDialog.conversation_id == UserDialog.conversation_id).exists())
                                 .order_by(UserDialog.id.desc()).limit(10))).all()
    return [{'id': d.id, 'conversation_id': d.conversation_id, 'context': d.context,
             'started_at': d.started_at, 'last_activity': d.last_activity, 'ended_at': d.ended_at}
            for d in rows]


async def migrate_legacy_dialogs(db):
    # Additive migration: existing accounts/passwords/roles stay intact.
    # Old undivided history becomes one archived dialog, once per user.
    async with db.sessions() as session:
        users = (await session.scalars(select(User))).all()
        for user in users:
            if await session.scalar(select(UserDialog.id).where(UserDialog.user_id == user.id).limit(1)):
                await prune_dialogs(session, user.id)
                continue
            links = (await session.scalars(select(UserConversation).where(UserConversation.user_id == user.id))).all()
            for index, link in enumerate(links):
                await new_dialog(session, user, context=user.context if index == len(links)-1 else '',
                                 ended=True, cid=link.conversation_id)
            if not links and user.context:
                await new_dialog(session, user, context=user.context, ended=True)
            user.context = ''
        await session.commit()
