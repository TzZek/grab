"""Shared pieces for the test suite. Everything runs offline."""

import http.server
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path


def ffmpeg(*args) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)], check=True)


def magick(*args) -> None:
    subprocess.run(["magick", *map(str, args)], check=True)


class TempDirCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class ServerCase(TempDirCase):
    """Serves self.routes: path -> (status, headers, body)."""

    def setUp(self):
        super().setUp()
        self.routes = routes = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                status, headers, body = routes.get(self.path, (404, {"content-type": "text/html"}, b"<html>nope"))
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
