"""Shared utility functions for grab.

Consolidates helpers that were duplicated across modules:
sanitize_filename, header_filename, format_duration, human_size, parse_srt,
temp_dir.
"""

from __future__ import annotations

import html
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def sanitize_filename(name: str, max_len: int = 80, fallback: str = "untitled") -> str:
    """Remove filesystem-unsafe characters and truncate."""
    return fit_bytes(re.sub(r'[\\/*?:"<>|]', "", name)[:max_len], 200).strip() or fallback


def fit_bytes(text: str, limit: int) -> str:
    """Cut text to a number of bytes. File names may have 255, and a character
    outside the Latin alphabet takes two to four."""
    return text.encode()[:limit].decode(errors="ignore")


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


_CUE_TIME = r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})"
_CUE_RE = re.compile(rf"\s*{_CUE_TIME}\s*-->\s*{_CUE_TIME}")
_CUE_MARKUP_RE = re.compile(r"</?[a-zA-Z0-9][^>]*>|\{\\[^}]*\}")


def parse_subtitles(text: str) -> list[dict]:
    """The cues of an SRT or WebVTT file as {"start", "end", "text"}."""
    cues: list[dict] = []
    lines: list[str] | None = None  # of the cue being read, None between cues
    for line in text.lstrip("\ufeff").splitlines():
        if (m := _CUE_RE.match(line)):
            if lines and lines[-1].isdigit():
                lines.pop()  # the number of this cue, with no blank line before it
            h, m1, s, ms, h2, m2, s2, ms2 = (int(g or 0) for g in m.groups())
            lines = []
            cues.append({"start": h * 3600 + m1 * 60 + s + ms / 1000,
                         "end": h2 * 3600 + m2 * 60 + s2 + ms2 / 1000, "text": lines})
        elif not line.strip():
            lines = None
        elif lines is not None:
            lines.append(html.unescape(_CUE_MARKUP_RE.sub("", line)).strip())
    for cue in cues:
        cue["text"] = " ".join(filter(None, cue["text"]))
    return [cue for cue in cues if cue["text"]]


def parse_srt(srt_text: str) -> str:
    """The words of a subtitle file, without times, numbers and markup."""
    return " ".join(cue["text"] for cue in parse_subtitles(srt_text))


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
def partial(target: Path) -> Iterator[Path]:
    """A path to write to that becomes target only once everything went well.

    Without it, a cancelled job leaves half a file that looks finished.
    """
    part = target.with_name(f".{fit_bytes(target.stem, 200)}.part{target.suffix}")
    try:
        yield part
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)


def copy_file(source: Path, target: Path) -> None:
    with partial(target) as part:
        shutil.copy2(source, part)


@contextmanager
def temp_dir(prefix: str = "grab_") -> Iterator[Path]:
    """Create a temporary directory that is cleaned up on exit."""
    path = Path(tempfile.mkdtemp(prefix=prefix))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
