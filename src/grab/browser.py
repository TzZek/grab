"""Draw a page we made ourselves with an installed Chromium, without a window.

The page gets no network and no scripts, and the browser gets an empty profile
of its own, so a browser that is already running is not touched.
"""

from __future__ import annotations

import base64
import fcntl
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time

from grab import vlog
from grab.archive import find_chromium


class BrowserError(RuntimeError):
    """Carries a message meant for the user."""


# Chromium reads from 3 and writes to 4. A small program puts the pipes there,
# because doing it in the new process itself is not safe while threads run.
_START = "import os, sys; os.dup2(int(sys.argv[1]), 3); os.dup2(int(sys.argv[2]), 4); os.execv(sys.argv[3], sys.argv[3:])"


class Browser:
    """Speaks to Chromium over a pair of pipes (the DevTools protocol)."""

    TIMEOUT = 60

    def __init__(self) -> None:
        program = find_chromium()
        if not program:
            raise BrowserError("this needs a Chromium-family browser. Install one of: chromium, google-chrome, brave")
        self._profile = tempfile.mkdtemp(prefix="grab_browser_")
        self._number, self._session, self._unread = 0, "", b""
        theirs_in, self._out = os.pipe()
        self._in, theirs_out = os.pipe()
        # Out of the way of 3 and 4, which our own pipes may be.
        ends = [fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 10) for fd in (theirs_in, theirs_out)]
        os.close(theirs_in)
        os.close(theirs_out)
        cmd = [sys.executable, "-I", "-S", "-c", _START, *map(str, ends), program, "--headless=new", "--remote-debugging-pipe", f"--user-data-dir={self._profile}",
               "--disable-gpu", "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
               "--disable-extensions", "--disable-sync", "--disable-background-networking",
               "--disable-component-update", "--disable-dev-shm-usage", "--password-store=basic",
               "--use-mock-keychain", "--force-color-profile=srgb",
               "--host-resolver-rules=MAP * ~NOTFOUND",  # nothing on the page may reach the network
               *(["--no-sandbox"] if os.geteuid() == 0 else []), "about:blank"]
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, pass_fds=ends)
        except OSError as e:
            self._close_pipes()
            shutil.rmtree(self._profile, ignore_errors=True)
            raise BrowserError(f"could not start {program}: {e}") from e
        finally:
            for fd in ends:
                os.close(fd)

    def __enter__(self) -> Browser:
        try:
            target = self._call("Target.createTarget", url="about:blank")["targetId"]
            self._session = self._call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
            self._frame = self._call("Page.getFrameTree")["frameTree"]["frame"]["id"]
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def _close_pipes(self) -> None:
        for fd in (self._in, self._out):
            try:
                os.close(fd)
            except OSError:
                pass

    def close(self) -> None:
        self._close_pipes()  # which makes it quit
        try:
            self._proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait()
        # Its helper processes can still be writing for a moment.
        for _ in range(20):
            shutil.rmtree(self._profile, ignore_errors=True)
            if not os.path.exists(self._profile):
                break
            time.sleep(0.05)

    def _call(self, method: str, **params) -> dict:
        self._number += 1
        message = {"id": self._number, "method": method, "params": params}
        if self._session:
            message["sessionId"] = self._session
        data = memoryview(json.dumps(message).encode() + b"\0")
        try:
            while data:
                data = data[os.write(self._out, data):]
            answer = self._answer(self._number)
        except BrokenPipeError:
            raise BrowserError("the browser stopped unexpectedly") from None
        if "error" in answer:
            raise BrowserError(f"the browser refused {method}: {answer['error'].get('message')}")
        return answer["result"]

    def _answer(self, number: int) -> dict:
        deadline = time.monotonic() + self.TIMEOUT
        chunks = [self._unread]
        while True:
            while b"\0" in chunks[-1]:
                message, _, rest = b"".join(chunks).partition(b"\0")
                chunks = [rest]
                answer = json.loads(message)
                if answer.get("id") == number:
                    self._unread = rest
                    return answer
            if not select.select([self._in], [], [], max(deadline - time.monotonic(), 0))[0]:
                raise BrowserError("the browser took too long to answer")
            chunk = os.read(self._in, 1 << 20)
            if not chunk:
                raise BrowserError("the browser stopped unexpectedly")
            chunks.append(chunk)

    def load(self, page: str, width: int) -> None:
        """Show a page and wait until its pictures and fonts are there."""
        self._resize(width, 800, 1)
        self._call("Page.setDocumentContent", frameId=self._frame, html=page)
        self.run("Promise.all([...document.images].map(i => i.decode().catch(() => 0)))"
                 ".then(() => document.fonts.ready).then(() => 1)")

    def run(self, script: str):
        """The value of a JavaScript expression."""
        answer = self._call("Runtime.evaluate", expression=script, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in answer:
            raise BrowserError(f"the page could not be drawn: {answer['exceptionDetails'].get('text')}")
        return answer["result"].get("value")

    def _resize(self, width: int, height: int, scale: float) -> None:
        self._call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=scale,
                   mobile=False)

    def picture(self, width: int, height: int, scale: float) -> bytes:
        """The page as a PNG of width by height, times scale."""
        self._resize(width, height, scale)
        vlog(f"drawing {width}x{height} at {scale}")
        return base64.b64decode(self._call("Page.captureScreenshot", format="png")["data"])
