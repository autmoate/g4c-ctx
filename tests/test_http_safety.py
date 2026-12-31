import json
import os
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import patch

from modules.duckling import DucklingClient, DucklingError
from modules.stt import SttManager

NOW = datetime.now(timezone.utc)
ZONE = ZoneInfo("Europe/Berlin")


class LocalHandler(BaseHTTPRequestHandler):
    requests = 0
    mode = "ok"

    def do_POST(self):
        type(self).requests += 1
        if type(self).mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/other")
            self.end_headers()
            return
        if self.path == "/parse":
            payload = b"[]"
        elif self.path == "/transcribe":
            payload = json.dumps({"text": "ok"}).encode()
        else:
            payload = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        type(self).requests += 1
        if type(self).mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/other")
            self.end_headers()
            return
        payload = b'{"status": "ok"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        return


def server(mode="ok"):
    LocalHandler.requests = 0
    LocalHandler.mode = mode
    instance = HTTPServer(("127.0.0.1", 0), LocalHandler)
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    return instance


class LocalHttpSafetyTests(unittest.TestCase):
    def test_duckling_ignores_proxy_environment(self):
        instance = server()
        try:
            env = {
                "HTTP_PROXY": "http://203.0.113.1:9",
                "HTTPS_PROXY": "http://203.0.113.1:9",
                "NO_PROXY": "",
            }
            with patch.dict(os.environ, env, clear=False):
                client = DucklingClient(port=instance.server_port)
                self.assertEqual(client.parse("Hallo", "time", NOW, ZONE), [])
            self.assertEqual(LocalHandler.requests, 1)
        finally:
            instance.shutdown()
            instance.server_close()

    def test_duckling_does_not_follow_redirects(self):
        instance = server("redirect")
        try:
            client = DucklingClient(port=instance.server_port)
            with self.assertRaises(DucklingError):
                client.parse("Hallo", "time", NOW, ZONE)
            self.assertEqual(LocalHandler.requests, 1)
        finally:
            instance.shutdown()
            instance.server_close()

    def test_stt_health_and_transcription_ignore_proxy(self):
        instance = server()
        tmp = Path(self.id().replace(".", "_"))
        try:
            stt = SttManager(
                python=Path("/nonexistent"),
                worker=Path("/nonexistent"),
                model=Path("/nonexistent"),
                cache=Path("/tmp") / tmp,
                port=instance.server_port,
            )
            stt.ensure_started = lambda: None
            env = {
                "HTTP_PROXY": "http://203.0.113.1:9",
                "HTTPS_PROXY": "http://203.0.113.1:9",
                "NO_PROXY": "",
            }
            with patch.dict(os.environ, env, clear=False):
                self.assertTrue(stt._health())
                self.assertEqual(stt.transcribe(b"wav"), "ok")
            self.assertEqual(LocalHandler.requests, 2)
        finally:
            instance.shutdown()
            instance.server_close()

    def test_stt_does_not_follow_redirects(self):
        instance = server("redirect")
        try:
            stt = SttManager(
                python=Path("/nonexistent"),
                worker=Path("/nonexistent"),
                model=Path("/nonexistent"),
                cache=Path("/tmp") / "g4c-http-test",
                port=instance.server_port,
            )
            self.assertFalse(stt._health())
            self.assertEqual(LocalHandler.requests, 1)
        finally:
            instance.shutdown()
            instance.server_close()


if __name__ == "__main__":
    unittest.main()
