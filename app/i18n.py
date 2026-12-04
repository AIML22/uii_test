"""RU/EN resources and request-local language; never translate user chat in-place."""
import json
import re
from contextvars import ContextVar
from pathlib import Path

LANGUAGE = ContextVar('language', default='ru')
CATALOGS = {code: json.loads((Path(__file__).parent / 'locales' / f'{code}.json').read_text(encoding='utf-8')) for code in ('ru', 'en')}


def language(request=None):
    if request is None:
        return LANGUAGE.get()
    selected = request.query_params.get('lang', request.cookies.get('language', 'ru'))
    return selected if selected in CATALOGS else 'ru'


def tr(text, code=None):
    if not isinstance(text, str):
        return text
    code = code or LANGUAGE.get()
    if code == 'ru':
        return text
    mapping = CATALOGS[code]['messages']
    if text in mapping:
        return mapping[text]
    for source, target in mapping.items():
        names = re.findall(r'\$\{([^}]+)\}', source)
        if not names:
            continue
        pattern = '^' + re.sub(r'\\\$\\\{.*?\\\}', '(.*?)', re.escape(source)) + '$'
        match = re.match(pattern, text, re.S)
        if match:
            for name, value in zip(names, match.groups()):
                target = target.replace('${' + name + '}', value)
            return target
    return text
