import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from flask import Flask, render_template, request
from werkzeug.exceptions import RequestEntityTooLarge

from analysis_pipeline import FORMAT, Problem, extract, summarize, transcribe

app = Flask(__name__)
LIMIT = 1024**3
app.config.update(MAX_CONTENT_LENGTH=LIMIT + 65536, TRUSTED_HOSTS=["localhost", "127.0.0.1"])
DATA = Path(__file__).resolve().parent / "data"
DISK = "Не удалось сохранить результат. Проверьте свободное место и права на каталог данных."
SIZE = "Файл больше 1 ГиБ. Выберите меньшую запись."
gate = threading.Lock()
current = None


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
    warning = ""
    try:
        for path in DATA.glob("*.json"):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
                rows[item["id"]] = item
            except (OSError, ValueError, KeyError, TypeError):
                warning = "Часть истории недоступна. Проверьте файлы в каталоге data."
    except OSError:
        warning = DISK
    if running:
        rows.setdefault(running["id"], running)
    return {"rows": sorted(rows.values(), key=lambda r: r["date"], reverse=True),
            "busy": gate.locked(), "warning": warning}, 200, {"Cache-Control": "no-store"}


@app.post("/meetings")
def upload():
    global current
    if request.headers.get("X-Meeting") != "1":
        return {"error": "Откройте приложение локально."}, 403
    if not gate.acquire(blocking=False):
        return {"error": "Дождитесь окончания текущего анализа."}, 409
    try:
        row = {"id": uuid4().hex, "name": "Запись", "date": datetime.now(timezone.utc).isoformat(),
               "status": "processing"}
        try:
            files = [f for _, f in request.files.items(multi=True)]
            if len(files) != 1:
                raise Problem("Выберите один файл.")
            file = files[0]
            row["name"] = (file.filename or "Запись").replace("\\", "/").split("/")[-1]
            current = row.copy()
            ext = Path(row["name"]).suffix.lower()
            if ext not in (".mp4", ".webm"):
                raise Problem(FORMAT)
            with TemporaryDirectory(prefix="meeting-") as directory:
                video = Path(directory) / ("input" + ext)
                file.save(video)
                file.close()
                if video.stat().st_size > LIMIT:
                    raise Problem(SIZE)
                text = transcribe(extract(video))
            notes = summarize(text)
            row.update(status="ready", transcript=text, notes=notes)
        except Problem as exc:
            row.update(status="error", error=str(exc))
        except RequestEntityTooLarge:
            row.update(status="error", error=SIZE)
        except OSError:
            row.update(status="error", error=DISK)
        except Exception:
            row.update(status="error", error="Обработка прервана. Проверьте запись и повторите загрузку.")
        try:
            save(row)
        except OSError:
            return {"error": DISK}, 507
        return {"id": row["id"]}
    finally:
        current = None
        gate.release()


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5050, threaded=True, use_reloader=False)
