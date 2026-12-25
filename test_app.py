import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import settings
import app
import analysis_pipeline as pipeline


def clip(folder, ext="mp4", source="sine=frequency=500"):
    path = folder / ("test." + ext)
    args = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=size=64x64"]
    if source:
        args += ["-f", "lavfi", "-i", source]
    subprocess.run(args + ["-t", "1", str(path)], check=True)
    return path.read_bytes()


class Meetings(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.object(app, "DATA", self.root / "data"))
        self.enterContext(patch.object(settings, "CONFIG", self.root / "config.json"))
        self.enterContext(patch.object(settings, "settings", settings.DEFAULTS.copy()))
        self.client = app.app.test_client()

    def post(self, content, name="video.mp4"):
        return self.client.post("/meetings", headers={"X-Meeting": "1"},
                                data={"video": (io.BytesIO(content), name)})

    def rows(self):
        return self.client.get("/meetings").json["rows"]

    def test_media_errors(self):
        for data, name, expected in [
            (b"x", "x.txt", "формате"), (b"bad", "x.mp4", "прочитать"),
            (clip(self.root, source=None), "x.mp4", "дорожки"),
            (clip(self.root, source="anullsrc"), "x.mp4", "речь"),
            (clip(self.root, "webm"), "x.mp4", "формате"),
        ]:
            self.post(data, name)
            self.assertIn(expected, self.rows()[0]["error"])
            self.assertFalse(app.gate.locked())

    def test_history_and_lock(self):
        notes = dict(overview="Обсуждали погоду.", decisions=[], tasks=[], questions=[])
        def recognize(path):
            self.assertTrue(path.exists())
            self.assertEqual(self.rows()[0]["status"], "processing")
            self.assertEqual(self.post(b"next").status_code, 409)
            return "Погода"
        with patch("app.transcribe", side_effect=recognize) as speech, patch(
            "app.summarize", side_effect=[notes, notes, pipeline.Problem("Сбой")]) as model:
            self.post(clip(self.root))
            self.post(clip(self.root))
            self.post(clip(self.root, "webm"), "other.webm")
            self.assertFalse(speech.call_args.args[0].exists())
            model.assert_called_with("Погода", settings.DEFAULTS, "")
        rows = self.rows()
        self.assertEqual([r["status"] for r in rows], ["error", "ready", "ready"])
        self.assertNotIn("notes", rows[0])
        self.assertEqual(rows[1]["name"], rows[2]["name"])
        self.assertNotEqual(rows[1]["id"], rows[2]["id"])
        self.assertEqual(rows[2]["notes"], notes)
        self.assertEqual(rows[1]["transcript"], "Погода")

    def test_disk_error(self):
        with patch("app.save", side_effect=OSError):
            self.assertEqual(self.post(b"x").status_code, 507)
        self.assertFalse(app.gate.locked())

    def test_models(self):
        with patch("analysis_pipeline.recognizer") as model:
            model.return_value.transcribe.return_value = ([], None)
            self.assertRaises(pipeline.Problem, pipeline.transcribe, "audio")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "ignored"}):
            self.assertRaisesRegex(pipeline.Problem, "ключ", pipeline.summarize, "текст", settings.DEFAULTS)
        with patch(
            "analysis_pipeline.requests.post") as post:
            post.return_value.is_redirect = False
            for reason, body in [("length", {}), ("stop", {}), ("stop", dict(
                    overview=" ", decisions=[], tasks=[], questions=[]))]:
                post.return_value.json.return_value = {"choices": [
                    {"finish_reason": reason, "message": {"content": json.dumps(body)}}]}
                self.assertRaises(pipeline.Problem, pipeline.summarize, "текст", settings.DEFAULTS, "test")
            self.assertRaisesRegex(pipeline.Problem, "байт", pipeline.summarize, "я"*60000, settings.DEFAULTS, "test")

    def test_settings(self):
        sid = "a"*32
        self.addCleanup(settings.forget, sid)
        headers = {"X-Tab": sid}
        prefs = {"api_url": "https://example.org/v1", "model": "custom"}
        key = "secret-test-928"
        self.assertEqual(settings.load(), settings.DEFAULTS)
        for url in ("https://host/?key=x", "https://user:pass@host", "http://example.org"):
            self.assertEqual(self.client.post("/settings", headers=headers,
                json=dict(prefs, api_url=url, key=key)).status_code, 400)
        result = self.client.post("/settings", headers=headers, json=dict(prefs, key=key))
        self.assertTrue(result.json["configured"])
        self.assertNotIn(key, result.text)
        self.assertEqual(json.loads(settings.CONFIG.read_text()), prefs)
        self.assertEqual(settings.load(), prefs)
        self.assertEqual(settings.credentials("b"*32), (prefs, ""))
        self.assertEqual(settings.credentials(sid), (prefs, key))
        with patch("analysis_pipeline.requests.post") as post:
            post.return_value.is_redirect = False
            post.return_value.json.return_value = {}
            self.assertRaises(pipeline.Problem, pipeline.summarize, "text", prefs, key)
            self.assertEqual(post.call_args.args[0], prefs["api_url"] + "/chat/completions")
            self.assertEqual(post.call_args.kwargs["json"]["model"], "custom")
            self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer "+key)
        self.client.delete("/settings", headers=headers)
        self.assertEqual(settings.credentials(sid), (prefs, ""))

    def test_trace(self):
        with patch("analysis_pipeline.recognizer", side_effect=RuntimeError("VAD failed")):
            self.post(clip(self.root))
        details = self.rows()[0]["details"]
        self.assertIn("RuntimeError: VAD failed", details)
        self.assertIn("Traceback", details)
        self.assertNotIn("sensitive", app.diagnostic(ValueError("sensitive"), "sensitive"))

    def test_whisper_decoder(self):
        from faster_whisper.audio import decode_audio

        for ext in ("mp4", "webm"):
            with self.subTest(ext=ext):
                folder = self.root / ext
                folder.mkdir()
                clip(folder, ext)
                audio = pipeline.extract(folder / ("test." + ext))
                samples = decode_audio(str(audio), sampling_rate=16000)
                self.assertGreater(len(samples), 0)
                self.assertTrue(samples.any())
