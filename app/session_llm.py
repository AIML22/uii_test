"""Shared process-local credentials: never serialized to cookies, files or the database."""
from dataclasses import dataclass, field
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4
from fastapi import HTTPException

@dataclass(repr=False)
class Credentials:
    api_key: str = field(repr=False)
    base_url: str
    model: str
    owner: str = ''
    touched: float = field(default_factory=monotonic)
    options: dict = field(default_factory=dict)

class SessionCredentials:
    def __init__(self, ttl=1800):
        self.entries: dict[str, Credentials] = {}
        self.ttl = ttl

    def purge(self):
        now = monotonic()
        for sid in list(self.entries):
            if now - self.entries[sid].touched >= self.ttl:
                del self.entries[sid]

    def get(self, sid, touch=True):
        self.purge()
        item = self.entries.get(sid)
        if item and touch:
            item.touched = monotonic()
        return item

    def save(self, sid, key, url, model, owner=''):
        self.purge()
        sid = sid if sid in self.entries else str(uuid4())
        self.entries[sid] = Credentials(key, url, model, owner=owner)
        return sid


def validate_base_url(value: str, allowed_hosts: str) -> str:
    try:
        url = urlsplit(value.strip())
        host = url.hostname
        port = url.port
    except ValueError:
        raise HTTPException(422, 'Некорректный адрес API') from None
    allowed = {h.strip().lower() for h in allowed_hosts.split(',') if h.strip()}
    if (url.scheme != 'https' or host not in allowed or port not in (None, 443)
            or url.username or url.password or url.query or url.fragment):
        raise HTTPException(422, 'Нужен HTTPS-адрес разрешённого API без логина, параметров и фрагмента. '
                            'Другой хост должен добавить владелец сайта в LLM_ALLOWED_HOSTS.')
    path = url.path.rstrip('/')
    if path.endswith('/chat/completions'):
        path = path[:-len('/chat/completions')]
    return f'https://{host}{path}'


PROFILE_DEFAULTS = {
    'embedding': {'base_url': 'https://api.openai.com/v1', 'model': 'text-embedding-3-small', 'dimensions': 1536, 'ttl_minutes': 30},
    'voice': {'base_url': 'https://api.openai.com/v1', 'transcription_model': 'gpt-4o-mini-transcribe',
              'tts_model': 'gpt-4o-mini-tts', 'voice': 'alloy', 'ttl_minutes': 30},
}


def format_lifetime(seconds):
    seconds = max(0, int(seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    return f'{days} / {hours:02d} : {minutes:02d} : {seconds:02d}'
