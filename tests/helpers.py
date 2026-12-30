"""Shared pieces for the test suite. Everything runs offline."""

import atexit
import contextlib
import http.server
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from grab import history

# Keeps the tests out of the user's own download history.
os.environ["XDG_DATA_HOME"] = _data = tempfile.mkdtemp(prefix="grab_test_")
atexit.register(shutil.rmtree, _data, ignore_errors=True)
# The same on every computer, also where the program for speaker names is installed.
os.environ["NEMO_SPEECH_BIN"] = "/none"


def ffmpeg(*args) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *map(str, args)], check=True)


def magick(*args) -> None:
    subprocess.run(["magick", *map(str, args)], check=True)


async def until(pilot, condition, seconds=20) -> None:
    """Wait for something to be true in the UI."""
    for _ in range(int(seconds / 0.05)):
        await pilot.pause(0.05)
        if condition():
            return
    raise AssertionError("did not happen in time")


class TempDirCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        history.history_file().unlink(missing_ok=True)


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
                with contextlib.suppress(ConnectionError):  # grab stops reading when it knows enough
                    self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"
