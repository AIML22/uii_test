import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from urllib3 import HTTPResponse

import app
import cloud
from test_app import clip


def reply(body=b"", status=200, **headers):
    return HTTPResponse(body=io.BytesIO(body), status=status, headers=headers, preload_content=False)


class CloudTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.object(app, "DATA", self.root / "history"))
        self.dns = self.enterContext(patch("cloud.socket.getaddrinfo",
                                            return_value=[(0, 0, 0, "", ("8.8.8.8", 443))]))
        self.get = self.enterContext(patch("cloud.urllib3.HTTPSConnectionPool.urlopen"))
        self.client = app.app.test_client()

    def submit(self, url):
        response = self.client.post("/meetings", headers={"X-Meeting": "1"}, json={"url": url})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(app.gate.locked())
        return self.client.get("/meetings").json["rows"][0]

    def test_google_pipeline(self):
        self.get.return_value = reply(clip(self.root), **{
            "Content-Disposition": 'attachment; filename="zoom.mp4"'})
        with patch("app.transcribe", return_value="Текст встречи") as speech, patch(
            "app.summarize", return_value=dict(overview="Итог", decisions=[], tasks=[], questions=[])) as notes:
            row = self.submit("https://drive.google.com/file/d/example/view?resourcekey=secret")
        self.assertEqual(row["name"], "zoom.mp4")
        self.assertEqual(row["status"], "ready")
        self.assertEqual(notes.call_args.args[0], "Текст встречи")
        self.assertFalse(speech.call_args.args[0].exists())
        self.assertIn("id=example", self.get.call_args.args[1])
        self.assertNotIn("secret", json.dumps(row))

    def test_yandex(self):
        self.get.side_effect = [reply(b'{"href":"https://cdn.example/test.webm"}'),
                                reply(clip(self.root, "webm"))]
        path, name = cloud.download("https://disk.yandex.ru/i/example", self.root)
        self.assertEqual(name, "test.webm")
        self.assertTrue(path.exists())
        self.assertIn("public_key=", self.get.call_args_list[0].args[1])

    def test_restricted_redirect(self):
        self.dns.side_effect = [[(0, 0, 0, "", (ip, 443))] for ip in ["8.8.8.8", "127.0.0.1"]]
        self.get.return_value = reply(status=302, Location="https://localhost/secret")
        row = self.submit("https://cdn.example/a.mp4?token=secret")
        self.assertEqual(row["status"], "error")
        self.assertNotIn("secret", json.dumps(row))
        self.get.assert_called_once()

    def test_invalid(self):
        for url in ("file:///tmp/example", "https://user:password@example.org", "http://example.org",
                    "https://drive.google.com/drive/folders/id"):
            self.assertEqual(self.submit(url)["status"], "error")
        self.get.assert_not_called()

    def test_direct(self):
        self.get.side_effect = [reply(status=302, Location="/next"), reply(clip(self.root))]
        path, name = cloud.download("https://cdn.example/share", self.root)
        self.assertEqual(path.suffix, ".mp4")
        self.assertEqual(name, "Запись из облака.mp4")

    def test_limits_and_access(self):
        self.get.side_effect = [reply(status=403), reply(**{"Content-Type": "text/html"}),
                                reply(**{"Content-Length": str(2**31)}), reply(b"x"*20)]
        with patch.object(cloud, "LIMIT", 10):
            for expected in [cloud.ACCESS, cloud.ACCESS, cloud.SIZE, cloud.SIZE]:
                self.assertEqual(self.submit("https://cdn.example/video.mp4")["error"], expected)
