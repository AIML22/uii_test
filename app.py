import json
import re
import traceback
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from flask import Flask, render_template, request
from werkzeug.exceptions import RequestEntityTooLarge

import settings
from cloud import download, LIMIT, SIZE
from analysis_pipeline import FORMAT, Problem, extract, summarize, transcribe

app = Flask(__name__)
app.config.update(MAX_CONTENT_LENGTH=LIMIT + 65536, TRUSTED_HOSTS=["localhost", "127.0.0.1"])
DATA = Path(__file__).resolve().parent / "data"
DISK = "Не удалось сохранить результат. Проверьте свободное место и права на каталог данных."

gate = threading.Lock()
current = None


def diagnostic(exc, key="", stage=""):
    chain = "".join(traceback.format_exception(exc))
    cause = exc
    seen = set()
    while id(cause) not in seen and (cause.__cause__ or cause.__context__):
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    stderr = getattr(cause, "stderr", None)
    if stderr:
        chain += stderr.decode(errors="replace") if isinstance(stderr, bytes) else str(stderr)
    info = f"{stage} · Python {sys.version.split()[0]} · Whisper small / CPU / int8 / VAD\n{chain}"
    if key:
        info = info.replace(key, "[скрыто]")
    return re.sub(r"(?i)(bearer +|api[_-]?key[=: ]+|hf_|sk-|[?&][^=\s]+=)[^\s&]+",
                  r"\1[скрыто]", info)


@app.route("/settings", methods=["GET", "POST", "DELETE", "PATCH"])
def api_settings():
    sid = request.headers.get("X-Tab", "")
    if not re.fullmatch(r"[a-f0-9]{32}", sid):
        return {"error": "Обновите страницу."}, 403
    if request.method == "DELETE":
        settings.forget(sid)
        return "", 204
    if request.method == "PATCH":
        return {"configured": settings.touch(sid)}
    if request.method == "POST":
        if not request.is_json or (request.content_length or 0) > 8192:
            return {"error": "Проверьте формат настроек."}, 400
        try:
            settings.configure(sid, request.get_json(silent=True))
        except ValueError as exc:
            return {"error": str(exc)}, 400
        except OSError as exc:
            return {"error": "Не удалось записать config.json.", "details": diagnostic(exc)}, 507
    prefs, key = settings.credentials(sid)
    return {**prefs, "configured": bool(key)}, 200, {"Cache-Control": "no-store"}


def save(row):
    DATA.mkdir(exist_ok=True)
    target = DATA / (row["id"] + ".json")
    temp = target.with_suffix(".tmp")
    try:
        temp.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/meetings")
def meetings():
    running = current
    rows = {}
    warning = details = ""
    try:
        for path in DATA.glob("*.json"):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
                rows[item["id"]] = item
            except (OSError, ValueError, KeyError, TypeError) as exc:
                details = diagnostic(exc, stage="Чтение истории")
                warning = "Часть истории недоступна. Проверьте файлы в каталоге data."
    except OSError as exc:
        details = diagnostic(exc, stage="Чтение истории")
        warning = DISK
    if running:
        rows.setdefault(running["id"], running)
    return {"rows": sorted(rows.values(), key=lambda r: r["date"], reverse=True),
            "busy": gate.locked(), "warning": warning, "details": details}, 200, {"Cache-Control": "no-store"}


@app.post("/meetings")
def upload():
    global current
    if request.headers.get("X-Meeting") != "1":
        return {"error": "Откройте приложение локально."}, 403
    if not gate.acquire(blocking=False):
        return {"error": "Дождитесь окончания текущего анализа."}, 409
    try:
        sid = request.headers.get("X-Tab", "")
        key = ""
        stage = "Загрузка"
        row = {"id": uuid4().hex, "name": "Запись", "date": datetime.now(timezone.utc).isoformat(),
               "status": "processing"}
        try:
            with TemporaryDirectory(prefix="meeting-") as directory:
                if request.is_json:
                    stage = "Загрузка из облака"
                    row.update(source="cloud", name="Запись из облака")
                    current = row.copy()
                    request.max_content_length = 32768
                    payload = request.get_json(silent=True)
                    url = payload.get("url") if isinstance(payload, dict) else None
                    video, row["name"] = download(url, Path(directory))
                    current = row.copy()
                else:
                    files = [f for _, f in request.files.items(multi=True)]
                    if len(files) != 1:
                        raise Problem("Выберите один файл.")
                    file = files[0]
                    row["name"] = (file.filename or "Запись").replace("\\", "/").split("/")[-1]
                    current = row.copy()
                    ext = Path(row["name"]).suffix.lower()
                    if ext not in (".mp4", ".webm"):
                        raise Problem(FORMAT)
                    video = Path(directory) / ("input" + ext)
                    file.save(video)
                    file.close()
                    if video.stat().st_size > LIMIT:
                        raise Problem(SIZE)
                stage = "Извлечение аудио"
                audio = extract(video)
                stage = "Распознавание речи"
                text = transcribe(audio)
            stage = "Конспект"
            prefs, key = settings.credentials(sid)
            notes = summarize(text, prefs, key)
            row.update(status="ready", transcript=text, notes=notes)
        except Exception as exc:
            error = "Обработка прервана. Проверьте запись и повторите загрузку."
            if isinstance(exc, Problem):
                error = str(exc)
            elif isinstance(exc, RequestEntityTooLarge):
                error = SIZE
            elif isinstance(exc, OSError):
                error = DISK
            info = (f"{stage} · {type(exc).__name__} · {error}"
                    if stage == "Загрузка из облака" else diagnostic(exc, key, stage))
            row.update(status="error", error=error, details=info)
        try:
            save(row)
        except OSError as exc:
            return {"error": DISK, "details": diagnostic(exc, key, "Сохранение")}, 507
        return {"id": row["id"]}
    finally:
        current = None
        gate.release()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5050, threaded=True, use_reloader=False)
