"""grab - download and compress media for target platforms."""

import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from grab.util import add_folder_paths, human_size

__version__ = "0.1.0"


@dataclass
class MediaInfo:
    path: str
    size_bytes: int
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    codec: str | None = None
    audio_codec: str | None = None
    format: str | None = None
    media_type: str | None = None  # "video", "image", "gif" (animated image), or "audio"
    uploader: str | None = None

    def to_dict(self) -> dict:
        data = {k: v for k, v in asdict(self).items() if v is not None}
        return add_folder_paths(data, "path")

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)


_verbose: bool = False


def set_verbose(v: bool) -> None:
    global _verbose
    _verbose = v


# ---------------------------------------------------------------------------
# Color output
#
# Hand-rolled ANSI, zero deps. Honors NO_COLOR (https://no-color.org) and
# FORCE_COLOR; otherwise enables colors only when stderr is a TTY. On Windows
# 10+ ANSI is supported in modern terminals; we attempt to enable virtual
# terminal processing on stderr so cmd.exe also works.
#
# Coloring is applied automatically inside log() based on a small set of
# message prefixes, so call sites stay clean. dim()/bold() are exposed for
# spans that need explicit styling (e.g. streaming progress lines).
# ---------------------------------------------------------------------------

def _detect_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    if not sys.stderr.isatty():
        return False
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-12)  # STD_ERROR_HANDLE
            if handle and handle != -1:
                kernel32.SetConsoleMode(handle, 7)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
            return True
        except Exception:
            return False
    return True


_COLOR: bool = _detect_color()


def disable_color() -> None:
    """Force-disable colored output (used by --no-color)."""
    global _COLOR
    _COLOR = False


def color_enabled() -> bool:
    return _COLOR


def _wrap(code: str, text: str) -> str:
    if not _COLOR or not text:
        return text
    return f"\033[{code}m{text}\033[0m"


def dim(text: str) -> str:
    return _wrap("2", text)


def bold(text: str) -> str:
    return _wrap("1", text)


def links_enabled() -> bool:
    """Whether to write clickable links (OSC 8). The UI asks for them with
    GRAB_LINKS=1. Over SSH a file link would point at the wrong machine."""
    if "GRAB_LINKS" in os.environ:
        return os.environ["GRAB_LINKS"] == "1"
    return (sys.stderr.isatty() and os.environ.get("TERM") != "dumb"
            and not os.environ.get("SSH_CONNECTION"))


def link(label: str, uri: str) -> str:
    """The label as a terminal link, or as it is where links do not work."""
    return f"\033]8;;{uri}\033\\{label}\033]8;;\033\\" if links_enabled() else label


def log_file(label: str, path: str | Path) -> None:
    """Report a finished file, e.g. 'saved: /videos/a.mp4 (3.1 MB)'."""
    path = Path(path)
    uri = path.resolve().as_uri()
    log(f"{label}: {link(str(path), uri)} ({human_size(path.stat().st_size)})")


# Prefix → ANSI code. Matched case-insensitively against the part of the
# message before the first ':'. Action lines (ending in '...') get cyan.
_PREFIX_COLORS = {
    "error": "31",         # red
    "warning": "33",       # yellow
    "warn": "33",
    "saved": "32",         # green
    "saved pdf": "32",
    "downloaded": "32",
    "archived": "32",
    "extracted": "32",
    "summary": "32",
    "transcript": "32",
    "detected": "36",      # cyan, treat detection as informational
    "streamed": "2",       # dim, post-stream stat line
}


def _style(msg: str) -> str:
    if not _COLOR or not msg:
        return msg
    # Action lines end in '...'
    if re.search(r"\.\.\.\s*$", msg):
        return _wrap("36", msg)  # cyan
    # Prefix before ':' (e.g. "saved: file.txt") or first word ("extracted N chars")
    head = msg.split(":", 1)[0].strip().lower() if ":" in msg else msg.split(maxsplit=1)[0].lower()
    code = _PREFIX_COLORS.get(head)
    if code:
        return _wrap(code, msg)
    return msg


def vlog(msg: str) -> None:
    if _verbose:
        print(dim(f"  [{msg}]"), file=sys.stderr)


def log(msg: str) -> None:
    """Log to stderr so stdout stays clean for structured output.

    Auto-styles based on message prefix or trailing '...' (action). Pass
    pre-styled strings via dim()/bold() if you need explicit control over
    a span (the auto-styler will pass them through unchanged).
    """
    print(_style(msg), file=sys.stderr)
