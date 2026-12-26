"""Shared utility functions for grab.

Consolidates helpers that were duplicated across modules:
sanitize_filename, header_filename, format_duration, human_size, parse_srt,
temp_dir.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def sanitize_filename(name: str, max_len: int = 80, fallback: str = "untitled") -> str:
    """Remove filesystem-unsafe characters and truncate."""
    return re.sub(r'[\\/*?:"<>|]', "", name)[:max_len].strip() or fallback


def header_filename(header: str) -> str | None:
    """Return the filename from a Content-Disposition header, or None.

    The value comes from the remote server, so only its last path component
    is kept: a name like "../../.bashrc" or "/etc/x" must never decide which
    directory a download lands in.
    """
    from urllib.parse import unquote
    m = re.search(r"filename\*\s*=\s*[\w-]+'[\w-]*'([^;]+)", header, re.IGNORECASE)
    if m:
        name = unquote(m.group(1).strip().strip('"'))
    else:
        m = re.search(r'filename\s*=\s*(?:"([^"]*)"|([^;]+))', header, re.IGNORECASE)
        if not m:
            return None
        name = unquote((m.group(1) or m.group(2) or "").strip())
    name = re.split(r"[\\/]", name)[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return None if name in ("", ".", "..") else name


def format_duration(seconds: float | str | None) -> str:
    """Format a duration as human-readable 'Xh XXm' or 'Xm XXs'.

    Accepts int/float seconds, a string (returned as-is if it contains ':',
    otherwise parsed as int), or None (returns '').
    """
    if isinstance(seconds, str):
        if ":" in seconds:
            return seconds
        try:
            seconds = int(seconds)
        except ValueError:
            return seconds
    if not seconds:
        return ""
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"


def human_size(n: float) -> str:
    """Format a byte count as a human-readable string (KB/MB/GB)."""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def parse_srt(srt_text: str) -> str:
    """Strip SRT timestamps and sequence numbers, return plain text."""
    lines = []
    for line in srt_text.splitlines():
        line = line.strip()
        if not line or line.isdigit() or re.match(r"\d{2}:\d{2}:\d{2}", line):
            continue
        lines.append(line)
    return " ".join(lines)


def add_folder_paths(data: dict, *path_keys: str) -> dict:
    """Add containing-folder fields for local path entries in a result dict."""
    for key in path_keys:
        value = data.get(key)
        if not value:
            continue

        resolved = Path(value).expanduser().resolve()
        data[key] = str(resolved)

        if key == "path":
            folder_key = "folder_path"
        elif key.endswith("_path"):
            folder_key = f"{key[:-5]}_folder_path"
        else:
            folder_key = f"{key}_folder_path"

        data[folder_key] = str(resolved.parent)

    return data


def ytdlp_cmd() -> list[str]:
    """Resolve how to invoke yt-dlp.

    Prefers `python -m yt_dlp` from grab's own environment so the version grab
    pins (a declared dependency) is used instead of whatever `yt-dlp` happens to
    be on PATH. That PATH binary is often a stale system package, and an
    outdated yt-dlp gets blocked by the Reddit/YouTube edge WAFs ("403 Blocked",
    "your IP address is unable to access the Reddit API"). Falls back to the
    `yt-dlp` binary on PATH when the module isn't importable.
    """
    import importlib.util
    import sys
    if importlib.util.find_spec("yt_dlp") is not None:
        base = [sys.executable, "-m", "yt_dlp"]
    else:
        binary = shutil.which("yt-dlp")
        base = [binary] if binary else ["yt-dlp"]
    # Since late 2026 YouTube's "n challenge" is solved by an external JS
    # challenge-solver script that yt-dlp fetches on demand and runs with a
    # local JS runtime (deno/node/bun). Without it yt-dlp warns that formats
    # may be missing and eventually downloads fail outright. Only opt in when
    # a runtime exists; otherwise the flag just adds noise.
    if any(shutil.which(rt) for rt in ("deno", "node", "bun")):
        base += ["--remote-components", "ejs:github"]
    return base


@contextmanager
def temp_dir(prefix: str = "grab_") -> Iterator[Path]:
    """Create a temporary directory that is cleaned up on exit."""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
