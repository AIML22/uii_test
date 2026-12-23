import json
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

CONFIG = Path(__file__).with_name("config.json")
DEFAULTS = {"api_url": "https://api.openai.com/v1", "model": "gpt-4.1-mini"}
LOCK = threading.RLock()
SESSIONS = {}


def validate(data):
    if not isinstance(data, dict) or any(not isinstance(data.get(k), str) for k in DEFAULTS):
        raise ValueError("Проверьте адрес и модель.")
    url = data["api_url"].strip().rstrip("/")
    model = data["model"].strip()
    parsed = urlsplit(url)
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
    if (not parsed.hostname or parsed.username is not None or parsed.port == 0
            or re.search(r"[?#\\\s]", url)
            or not (parsed.scheme == "https" or (local and parsed.scheme == "http"))):
        raise ValueError("Укажите базовый HTTPS URL без логина и параметров. HTTP доступен локально.")
    if not model or len(model) > 200:
        raise ValueError("Укажите имя модели до 200 символов.")
    return {"api_url": url, "model": model}


def load():
    try:
        return validate(json.loads(CONFIG.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return DEFAULTS.copy()
    except (ValueError, OSError):
        return DEFAULTS.copy()


settings = load()


def forget(sid):
    with LOCK:
        record = SESSIONS.pop(sid, None)
        if record:
            record[2].cancel()


def touch(sid, key=None):
    # Only the random tab identifier travels with subsequent requests.
    with LOCK:
        if key is None:
            if sid not in SESSIONS:
                return False
            prefs, key, _ = SESSIONS[sid]
        else:
            prefs = settings.copy()
        forget(sid)
        timer = threading.Timer(300, forget, args=(sid,))
        timer.daemon = True
        SESSIONS[sid] = (prefs, key, timer)
        timer.start()
        return True


def credentials(sid):
    with LOCK:
        prefs, key, _ = SESSIONS.get(sid, (settings, "", None))
        return prefs.copy(), key


def configure(sid, data):
    prefs = validate(data)
    key = data.get("key", "")
    if not isinstance(key, str) or not re.fullmatch(r"[!-~]*", key):
        raise ValueError("Проверьте символы API-KEY.")
    if key and any(key in v for v in prefs.values()):
        raise ValueError("Не включайте ключ в адрес или имя модели.")
    with LOCK:
        temp = CONFIG.with_suffix(".json.tmp")
        temp.write_text(json.dumps(prefs, indent=2), encoding="utf-8")
        temp.replace(CONFIG)
        settings.update(prefs)
        forget(sid)
        if key:
            touch(sid, key)
