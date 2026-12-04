"""Exact question routing; future semantic matchers can implement AnswerMatcher."""
import json
import re
from dataclasses import dataclass
from typing import Protocol
from sqlalchemy import select, delete
from .i18n import LANGUAGE, CATALOGS, tr
from .db import LegacyExactQuestion, ExactQuestion, KnowledgeChunk, KnowledgeSeed, ApplicationConfig

DEFAULT_QUESTIONS = [
    {'question': 'Какие услуги оказывает ваша мастерская ?', 'answer': '@услуги'},
    {'question': 'Какой режим работы вашей мастерской ?', 'answer': '@режим'},
]
VARIABLES = {'@услуги', '@режим', '@контакты', '@адрес', '@название', '@LLM', '@сессия_минут', '@ключ_минут', '@system_prompt', '@вопросы',
             '@шапка_надпись', '@шапка_фраза', '@слева_заголовок', '@слева_описание',
             '@слева_примечание', '@низ_страницы', '@приветствие'}
LLM_ACCESS_NOTICE = 'Для более подробного ответа требуется доступ к LLM через API-ключ.'
MASTER_TOKEN = re.compile(r'(?<![\w@])@master-[1-9][0-9]*(?![\w-])')
TOKEN = re.compile(r'(?<![\w@])(?:@master-[1-9][0-9]*(?![\w-])|@[\w]+)')


def validate_template(template):
    unknown = {token for token in TOKEN.findall(template) if token not in VARIABLES
               and not MASTER_TOKEN.fullmatch(token)
               and not re.fullmatch(r'@(вопрос|ответ)_([1-9][0-9]?|100)', token)}
    if unknown:
        raise ValueError('Неизвестные переменные: ' + ', '.join(sorted(unknown)))
    return template


def render_answer(template, business, *, llm_fallback=False):
    # Only explicitly mapped values; no eval, template execution or recursive expansion.
    values = {
        '@услуги': '\n'.join(f"{s['name']} — {s['price']}" for s in business.get('services', [])),
        '@режим': business.get('hours', ''), '@контакты': business.get('contacts', ''),
        '@адрес': business.get('address', ''), '@название': business.get('name', ''), '@LLM': tr(LLM_ACCESS_NOTICE, business.get('_language')) if llm_fallback else '',
    }
    from .business import settings_defaults
    current = settings_defaults(business)
    values.update({'@сессия_минут': str(current['session_timeout_minutes']),
                   '@ключ_минут': str(current['llm_key_ttl_minutes']), '@system_prompt': current['system_prompt']})
    aliases = {'@шапка_надпись': 'header_eyebrow', '@шапка_фраза': 'header_tagline',
               '@слева_заголовок': 'sidebar_heading', '@слева_описание': 'sidebar_intro',
               '@слева_примечание': 'sidebar_note', '@низ_страницы': 'footer_tagline', '@приветствие': 'welcome_message'}
    values.update({alias: current['interface_texts'][field] for alias, field in aliases.items()})
    questions = business.get('questions', [])
    values['@вопросы'] = '\n'.join(q['question'] for q in questions)
    for i, q in enumerate(questions, 1):
        values[f'@вопрос_{i}'] = q['question']
        values[f'@ответ_{i}'] = q['answer']
    values.update(business.get('master_variables', {}))
    rendered = TOKEN.sub(lambda match: values.get(match.group(), match.group()), template)
    return rendered.strip() if '@LLM' in TOKEN.findall(template) else rendered


async def question_list(session, include_answers=False):
    rows = (await session.execute(select(ExactQuestion, KnowledgeChunk).join(
        KnowledgeChunk, ExactQuestion.chunk_id == KnowledgeChunk.id
    ).where(ExactQuestion.language == LANGUAGE.get()).order_by(ExactQuestion.position, ExactQuestion.id))).all()
    return [dict(question=q.question, position=q.position, **({'answer': chunk.content} if include_answers else {}))
            for q, chunk in rows]


async def replace_questions(session, questions):
    chunk_ids = (await session.scalars(select(ExactQuestion.chunk_id).where(ExactQuestion.language == LANGUAGE.get()))).all()
    await session.execute(delete(ExactQuestion).where(ExactQuestion.language == LANGUAGE.get()))
    if chunk_ids:
        await session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.id.in_(chunk_ids)))
    for position, item in enumerate(questions):
        chunk = KnowledgeChunk(source='exact_faq_' + LANGUAGE.get(), position=position, content=item['answer'])
        session.add(chunk)
        await session.flush()
        session.add(ExactQuestion(language=LANGUAGE.get(), question=item['question'], chunk_id=chunk.id, position=position))
    await session.flush()


async def seed_knowledge(db, fallback):
    from .business import settings_defaults
    async with db.sessions() as session:
        # Existing Russian content is preserved. Move old FAQ links before removing
        # their legacy rows so future edits can delete chunks with FK checks enabled.
        legacy = (await session.scalars(select(LegacyExactQuestion))).all()
        for old in legacy:
            if not await session.scalar(select(ExactQuestion.id).where(ExactQuestion.language == 'ru', ExactQuestion.question == old.question)):
                session.add(ExactQuestion(language='ru', question=old.question, chunk_id=old.chunk_id, position=old.position))
        await session.flush()
        await session.execute(delete(LegacyExactQuestion))
        original = await session.get(ApplicationConfig, 1)
        if not await session.get(ApplicationConfig, 0):
            previous = json.loads(original.business_json) if original else {}
            session.add(ApplicationConfig(id=0, business_json=json.dumps({
                'session_timeout_minutes': previous.get('session_timeout_minutes', 10),
                'llm_key_ttl_minutes': previous.get('llm_key_ttl_minutes', 30)})))
        for lang, row_id in [('ru', 1), ('en', 2)]:
            item = await session.get(ApplicationConfig, row_id)
            if item is None:
                data = fallback if lang == 'ru' else CATALOGS[lang]['business']
                session.add(ApplicationConfig(id=row_id, business_json=json.dumps(settings_defaults(data), ensure_ascii=False)))
            else:
                item.business_json = json.dumps(settings_defaults(json.loads(item.business_json)), ensure_ascii=False)
            if not await session.get(KnowledgeSeed, row_id):
                if not await session.scalar(select(ExactQuestion.id).where(ExactQuestion.language == lang).limit(1)):
                    token = LANGUAGE.set(lang)
                    try:
                        await replace_questions(session, CATALOGS[lang]['questions'])
                    finally:
                        LANGUAGE.reset(token)
                session.add(KnowledgeSeed(id=row_id))
        await session.commit()


@dataclass(frozen=True)
class MatchedAnswer:
    text: str
    chunk_id: int
    source: str = 'exact'
    use_llm: bool = False
    fallback_text: str | None = None


class AnswerMatcher(Protocol):
    async def match(self, session, question: str, business: dict) -> MatchedAnswer | None: ...


class ExactAnswerMatcher:
    async def match(self, session, question, business):
        row = (await session.execute(select(ExactQuestion, KnowledgeChunk).join(
            KnowledgeChunk, ExactQuestion.chunk_id == KnowledgeChunk.id
        ).where(ExactQuestion.language == LANGUAGE.get(), ExactQuestion.question == question))).first()
        if row is None:
            return None
        _, chunk = row
        return MatchedAnswer(render_answer(chunk.content, business), chunk.id,
                             use_llm='@LLM' in TOKEN.findall(chunk.content),
                             fallback_text=render_answer(chunk.content, business, llm_fallback=True))
