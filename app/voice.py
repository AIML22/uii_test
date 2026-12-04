"""Audio is transient. Only recognized text and existing replies enter chat history."""
import httpx
from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from .auth import current_user, token_hash
from .db import Conversation, UserConversation, UserDialog, Message
from .i18n import LANGUAGE, tr

MAX_RECORDING = 8 * 1024 * 1024
MIME_EXTENSIONS = {'audio/webm': 'webm', 'audio/ogg': 'ogg', 'audio/mp4': 'm4a',
                   'audio/wav': 'wav', 'audio/x-wav': 'wav', 'audio/mpeg': 'mp3'}


class SpeechInput(BaseModel):
    message_id: int = Field(gt=0)
    offset: int = Field(default=0, ge=0)


def register_voice(app, db, stores, same_origin, chat_handler, chat_input):
    async def authorize(request):
        cid = request.cookies.get('conversation')
        async with db.sessions() as session:
            user = await current_user(request, session)
            if request.cookies.get('auth_session') and not user:
                raise HTTPException(401, 'Сессия завершена. Войдите заново.')
            if not cid or not await session.get(Conversation, cid):
                raise HTTPException(401, 'Откройте страницу чата заново')
            link = await session.get(UserConversation, cid)
            if (user and user.id and (not link or link.user_id != user.id)) or (not (user and user.id) and link):
                raise HTTPException(403, 'Этот разговор принадлежит другому пользователю')
            if user and user.id:
                dialog = await session.scalar(select(UserDialog).where(UserDialog.auth_token_hash == token_hash(request.cookies.get('auth_session', ''))))
                if not dialog or dialog.conversation_id != cid:
                    raise HTTPException(403, 'Этот диалог относится к другой сессии')
        item = stores['voice'].get('shared', touch=False)
        if not item:
            raise HTTPException(428, 'Голосовой API не настроен. Обратитесь к администратору.')
        return cid, item

    @app.post('/api/voice/transcribe')
    async def transcribe(request: Request):
        same_origin(request)
        cid, item = await authorize(request)
        mime = request.headers.get('content-type', '').split(';')[0].lower()
        if mime not in MIME_EXTENSIONS:
            raise HTTPException(415, 'Недопустимый формат аудио.')
        recording = bytearray()
        async for part in request.stream():
            recording.extend(part)
            if len(recording) > MAX_RECORDING:
                raise HTTPException(413, 'Запись слишком большая (максимум 8 МБ).')
        if not recording:
            raise HTTPException(422, 'Пустая запись.')
        try:
            async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
                response = await client.post(item.base_url.rstrip('/') + '/audio/transcriptions',
                    headers={'Authorization': f'Bearer {item.api_key}'},
                    files={'file': ('recording.' + MIME_EXTENSIONS[mime], bytes(recording), mime)},
                    data={'model': item.options['transcription_model'], 'language': LANGUAGE.get()})
                response.raise_for_status()
                text = response.json()['text']
                if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                    raise ValueError('Invalid transcript')
                text = text.strip().replace(item.api_key, '[ключ скрыт]')
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise HTTPException(502, 'Не удалось распознать текст.') from None
        try:
            result = await chat_handler(chat_input(message=text), request)
            return {'transcript': text, **result}
        except HTTPException as exc:
            if exc.status_code not in (428, 502):
                raise
            # Preserve a successful transcription even when the reply API is absent.
            await authorize(request)
            async with db.sessions() as session:
                session.add(Message(conversation_id=cid, role='user', content=text))
                dialog = await session.scalar(select(UserDialog).where(UserDialog.conversation_id == cid))
                if dialog:
                    dialog.context = (dialog.context + tr('\nПользователь: ') + text)[-6000:]
                await session.commit()
            return {'transcript': text, 'answer': None, 'detail': tr(exc.detail)}

    @app.post('/api/voice/synthesize')
    async def synthesize(payload: SpeechInput, request: Request):
        same_origin(request)
        cid, item = await authorize(request)
        async with db.sessions() as session:
            message = await session.get(Message, payload.message_id)
            if not message or message.conversation_id != cid or message.role != 'assistant':
                raise HTTPException(404, 'Сообщение не найдено.')
            # Read exactly the text already stored in this session, not arbitrary input.
            text = message.content[payload.offset:payload.offset + 3500]
        if not text:
            raise HTTPException(422, 'Сообщение не найдено.')
        try:
            async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
                async with client.stream('POST', item.base_url.rstrip('/') + '/audio/speech',
                    headers={'Authorization': f'Bearer {item.api_key}'},
                    json={'model': item.options['tts_model'], 'voice': item.options['voice'],
                          'input': text, 'response_format': 'mp3'}) as response:
                    response.raise_for_status()
                    audio = bytearray()
                    async for part in response.aiter_bytes():
                        audio.extend(part)
                        if len(audio) > 20 * 1024 * 1024:
                            raise ValueError('Audio too large')
                    if not audio or not response.headers.get('content-type', '').startswith(('audio/', 'application/octet-stream')):
                        raise ValueError('Invalid audio response')
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise HTTPException(502, 'Не удалось обработать аудио. Повторите попытку.') from None
        next_offset = payload.offset + len(text)
        return Response(bytes(audio), media_type='audio/mpeg', headers={
            'Cache-Control': 'no-store', 'X-Next-Offset': str(next_offset if next_offset < len(message.content) else -1)})
