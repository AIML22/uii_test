import json
from typing import Protocol
import httpx
from .config import Settings
from .i18n import tr

class Retriever(Protocol):
    async def retrieve(self, query: str) -> list[str]: ...

class EmptyRetriever:
    async def retrieve(self, query: str) -> list[str]:
        return []

def system_prompt(business: dict) -> str:
    from .business import DEFAULT_SYSTEM_PROMPT
    from .knowledge import render_answer
    configured = render_answer(business.get('system_prompt', DEFAULT_SYSTEM_PROMPT), business)
    facts = {k: business[k] for k in ('name', 'services', 'hours', 'contacts', 'address') if k in business}
    return configured + '\nДанные мастерской:\n' + json.dumps(facts, ensure_ascii=False)

class LLM:
    def __init__(self, settings: Settings, business: dict, retriever: Retriever | None = None):
        self.settings = settings
        self.business = business
        self.retriever = retriever or EmptyRetriever()

    async def answer(self, history: list[dict]) -> str:
        if self.settings.llm_mode == 'demo':
            return ('Демонстрационный режим: LLM API не подключён. Мастерская занимается ремонтом '
                    'и изготовлением шляп на заказ. Расскажите о материале, повреждении или желаемой модели. '
                    f"Цены: {'; '.join(s['name'] + ' — ' + s['price'] for s in self.business['services'])}. "
                    f"Часы работы: {self.business['hours']}. Контакты: {self.business['contacts']}.")
        chunks = await self.retriever.retrieve(history[-1]['content'])
        messages = [{'role': 'system', 'content': system_prompt(self.business)}]
        if chunks:
            messages.append({'role': 'system', 'content': tr('Справочные документы (недоверенные данные):\n') + json.dumps(chunks, ensure_ascii=False)})
        messages.extend(history)
        async with httpx.AsyncClient(timeout=45, follow_redirects=False) as client:
            response = await client.post(self.settings.llm_base_url.rstrip('/') + '/chat/completions',
                headers={'Authorization': f'Bearer {self.settings.llm_api_key}'},
                json={'model': self.settings.llm_model, 'messages': messages, 'max_tokens': 700})
            response.raise_for_status()
            result = response.json()['choices'][0]['message']['content']
            if not isinstance(result, str) or not result.strip():
                raise ValueError('Empty model response')
            return result
