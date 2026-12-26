"""Remembers what was downloaded, so the same thing is not fetched twice.

One JSON object per line in ~/.local/share/grab/history.jsonl. A download only
counts as the same if the link and every option that shapes the file match,
and the file is still there and has not been changed.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse

# Added to links by share buttons; they do not say what the link is to.
_SHARE_PARAMS = {"si", "feature", "igsh", "igshid", "fbclid", "gclid", "pp", "ab_channel", "utm_source",
                 "utm_medium", "utm_campaign", "utm_content", "utm_term"}


def history_file() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "grab" / "history.jsonl"


def link_key(url: str) -> str:
    """The same text for different ways to write a link to the same thing."""
    parts = urlparse(url)
    host = parts.netloc.lower().removeprefix("www.").removeprefix("m.")
    path = parts.path.rstrip("/")
    if host == "youtu.be":
        return f"youtube.com/{path.strip('/')}"
    if host == "youtube.com":
        first, _, rest = path.strip("/").partition("/")
        video = parse_qs(parts.query).get("v", [""])[0] if first == "watch" else rest if first == "shorts" else ""
        if video:
            return f"youtube.com/{video}"
    if host in ("x.com", "twitter.com"):
        return f"x.com{path}"
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query) if k not in _SHARE_PARAMS))
    return f"{host}{path}" + (f"?{query}" if query else "")


def find(url: str, options: dict) -> list[Path]:
    """The files an earlier identical download saved, or [] if there are none."""
    try:
        lines = history_file().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    wanted = (link_key(url), json.loads(json.dumps(options)))
    for line in reversed(lines):
        try:
            entry = json.loads(line)
            if (entry["link"], entry["options"]) != wanted:
                continue
            files = [(Path(path), size) for path, size in entry["files"]]
        except (ValueError, KeyError, TypeError):
            continue  # a line cut short by a crash
        if files and all(path.is_file() and path.stat().st_size == size for path, size in files):
            return [path for path, _ in files]
    return []


def add(url: str, options: dict, files: list[Path]) -> None:
    entry = {"time": round(time.time()), "link": link_key(url), "url": url, "options": options,
             "files": [[str(path.resolve()), path.stat().st_size] for path in files]}
    target = history_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as e:
        from grab import log
        log(f"warning: could not remember this download: {e}")
