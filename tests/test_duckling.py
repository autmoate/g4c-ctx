import threading
import time
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from zoneinfo import ZoneInfo

from modules.duckling import DucklingClient, DucklingError

ZONE = ZoneInfo("Europe/Berlin")
BASE = datetime(2026, 12, 28, 14, 17, tzinfo=ZONE)


class SlowHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        time.sleep(0.4)
        self.send_response(200)
        self.end_headers()
        try:
            self.wfile.write(b"[]")
        except BrokenPipeError:
            pass

    def log_message(self, *args):
        return


class ClientFailureTests(unittest.TestCase):
    def test_unreachable_parser_is_reported(self):
        with self.assertRaises(DucklingError):
            DucklingClient(port=1, timeout=0.2).parse("Hallo", "time", BASE, ZONE)

    def test_parser_timeout_is_reported(self):
        server = HTTPServer(("127.0.0.1", 0), SlowHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with self.assertRaises(DucklingError):
                DucklingClient(port=server.server_port, timeout=0.05).parse(
                    "Hallo", "time", BASE, ZONE
                )
        finally:
            server.shutdown()
            server.server_close()

    def test_analyze_returns_error_result_without_inventing_time(self):
        result = DucklingClient(port=1, timeout=0.2).analyze("Hallo", BASE, ZONE)
        self.assertEqual(result.result.status, "error")
        self.assertIsNone(result.result.local)
        self.assertEqual(result.error, "URLError")


if __name__ == "__main__":
    unittest.main()
