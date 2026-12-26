"""Run downloads and external programs while showing how far along they are.

In a terminal the progress is one line that keeps being redrawn. The UI sets
GRAB_PROGRESS=1 and gets a line per update, starting with MARK. Anywhere else
(pipes, cron) nothing is written.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

from grab import dim

MARK = "\x1e"


def for_ui() -> bool:
    return os.environ.get("GRAB_PROGRESS") == "1"


def show(text: str) -> None:
    if for_ui():
        print(MARK + text, file=sys.stderr, flush=True)
    elif sys.stderr.isatty():
        width = os.get_terminal_size(sys.stderr.fileno()).columns
        sys.stderr.write(f"\r\033[K{dim('  ' + text[:max(width - 3, 10)])}")
        sys.stderr.flush()


def clear() -> None:
    if for_ui():
        print(MARK, file=sys.stderr, flush=True)
    elif sys.stderr.isatty():
        sys.stderr.write("\r\033[K")
        sys.stderr.flush()


class Progress:
    """Progress of one step. Give bytes with size=True, any other unit without."""

    INTERVAL = 0.25

    def __init__(self, label: str, total: float | None = None, size: bool = False) -> None:
        self.label, self.total, self.size = label, total, size
        self._start = time.monotonic()
        self._shown = self._start  # the first moments say nothing about the speed

    def __enter__(self) -> Progress:
        return self

    def __exit__(self, *_) -> None:
        clear()

    def update(self, done: float, speed: float | None = None, left: float | None = None) -> None:
        now = time.monotonic()
        if now - self._shown < self.INTERVAL:
            return
        self._shown = now
        show(self.describe(done, speed, left, now - self._start))

    def describe(self, done: float, speed: float | None, left: float | None, elapsed: float) -> str:
        from grab.clip import clock
        from grab.util import human_size
        if speed is None and elapsed > 1:
            speed = done / elapsed
        if left is None and self.total and speed:
            left = (self.total - done) / speed
        parts = [self.label]
        if self.total:
            parts.append(f"{min(done / self.total, 1):.0%}")
        if self.size:
            parts.append(human_size(done) + (f" of {human_size(self.total)}" if self.total else ""))
            if speed:
                parts.append(f"{human_size(speed)}/s")
        if left is not None and self.total:
            parts.append(f"{clock(max(int(left), 0))} left")
        return "  ".join(parts)


def track(chunks: Iterable[bytes], label: str, total: str | int | None) -> Iterator[bytes]:
    """Pass a download through, showing progress. total may be a Content-Length header."""
    size = int(total) if str(total or "").isdigit() else None
    with Progress(label, size, size=True) as progress:
        done = 0
        for chunk in chunks:
            done += len(chunk)
            progress.update(done)
            yield chunk


def run_lines(cmd: list[str], on_line, stream: str = "stdout",
              cwd: Path | None = None) -> subprocess.CompletedProcess:
    """Like subprocess.run(capture_output=True, text=True), but calls on_line
    for each line of the given stream as it arrives. Lines for which it returns
    True are left out of the result."""
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", cwd=cwd)
    followed, other = (proc.stdout, proc.stderr) if stream == "stdout" else (proc.stderr, proc.stdout)
    rest: list[str] = []
    reader = threading.Thread(target=lambda: rest.extend(other), daemon=True)
    reader.start()
    try:
        kept = [line for line in followed if not on_line(line)]
        proc.wait()
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    finally:
        reader.join(timeout=5)
        proc.stdout.close()
        proc.stderr.close()
    out, err = ("".join(kept), "".join(rest)) if stream == "stdout" else ("".join(rest), "".join(kept))
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


_YTDLP_FIELDS = ("progress.downloaded_bytes", "progress.total_bytes", "progress.total_bytes_estimate",
                 "progress.speed", "progress.eta", "info.vcodec", "info.acodec")


def run_ytdlp(cmd: list[str]) -> subprocess.CompletedProcess:
    """Run a yt-dlp download and show its progress."""
    template = "download:" + MARK + "|".join(f"%({field})s" for field in _YTDLP_FIELDS)
    with Progress("", size=True) as progress:
        def on_line(line: str) -> bool:
            if not line.startswith(MARK):
                return False
            *numbers, video, audio = line[1:].strip().split("|")
            done, total, estimate, speed, left = (_number(n) for n in numbers)
            progress.label = "video" if audio == "none" else "sound" if video == "none" else "downloading"
            progress.total = total or estimate
            progress.update(done or 0, speed, left)
            return True
        return run_lines([*cmd, "--newline", "--progress", "--progress-template", template], on_line)


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def run_ffmpeg(args: list[str], label: str = "", seconds: float | None = None, cwd: Path | None = None) -> None:
    """Run ffmpeg, raising RuntimeError if it fails. seconds is the length of the result."""
    with Progress(label, seconds) as progress:
        def on_line(line: str) -> bool:
            key, _, value = line.strip().partition("=")
            if key == "out_time_us" and seconds and (done := _number(value)):
                progress.update(done / 1_000_000)
            return True
        result = run_lines(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostats",
                            "-progress", "pipe:1", *args], on_line, cwd=cwd)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{result.stderr}")
