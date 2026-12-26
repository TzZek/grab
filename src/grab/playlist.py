"""List the videos behind a playlist, channel or album link, and pick some of them."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass

from grab import log

HINT = "Use --items all, or --items 1-3,7 for only some of them."


@dataclass(frozen=True)
class Entry:
    number: int  # its place in the list, from 1
    url: str
    title: str
    duration: float | None = None


@dataclass(frozen=True)
class Playlist:
    title: str
    entries: tuple[Entry, ...]
    total: int | None  # None if the site does not say


def linked_entries(info: dict) -> list[dict]:
    """The entries of a list whose items have pages of their own, else [].

    A post with several videos in it is a list too, but its items cannot be
    fetched one by one.
    """
    found = [e for e in info.get("entries") or [] if e]
    if found and found[0].get("_type") == "playlist":
        # A channel page: its tabs (videos, live, shorts). The first is the main one.
        found = [e for e in found[0].get("entries") or [] if e]
    return [e for e in found if str(e.get("_type")).startswith("url") and e.get("url")]


def from_info(info: dict) -> Playlist:
    entries = linked_entries(info)
    # The count of a channel page is that of its tabs.
    nested = any((e or {}).get("_type") == "playlist" for e in info.get("entries") or [])
    return Playlist(
        " ".join(str(info.get("title") or "").split()),
        tuple(Entry(i, e["url"], " ".join(str(e.get("title") or e["url"]).split()), e.get("duration"))
              for i, e in enumerate(entries, 1)),
        None if nested else info.get("playlist_count"))


def parse_items(text: str) -> list[range] | None:
    """Parse '1-3,7,10-' into ranges, or None for 'all'."""
    text = str(text).strip().lower()
    if text == "all":
        return None
    ranges = []
    for part in text.split(","):
        m = re.fullmatch(r"\s*(\d+)\s*(-\s*(\d*))?\s*", part)
        first = int(m[1]) if m else 0
        last = (int(m[3]) if m[3] else 10**9) if m and m[2] else first
        if first < 1 or last < first:
            raise ValueError(f"'{text}' does not say which items. {HINT}")
        ranges.append(range(first, last + 1))
    return ranges


def items_text(numbers: list[int]) -> str:
    """[1, 2, 3, 7] -> '1-3,7'."""
    runs: list[list[int]] = []
    for n in sorted(numbers):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def pick(url: str, items: str, cookies_from_browser: str = "") -> Playlist:
    """The chosen videos of a list. Raises if the link is not to a list."""
    from grab.download import cookies_for, impersonate_args
    from grab.util import ytdlp_cmd
    wanted = parse_items(items)
    cmd = [*ytdlp_cmd(), "-J", "--yes-playlist", "--flat-playlist", *impersonate_args(url)]
    if wanted is not None and (last := max(r[-1] for r in wanted)) < 10**9:
        cmd += ["--playlist-items", f"1:{last}"]
    with cookies_for(url, cookies_from_browser) as cookie_args:
        result = subprocess.run([*cmd, *cookie_args, "--", url], capture_output=True, text=True, timeout=300)
    try:
        info = json.loads(result.stdout)
    except json.JSONDecodeError:
        info = None
    if not info:
        raise RuntimeError(f"could not read this playlist:\n{result.stderr.strip()}")
    found = from_info(info)
    if not found.entries:
        raise ValueError("--items works on playlists, channels and albums, and this link is not one")
    if wanted is None:
        return found
    chosen = tuple(e for e in found.entries if any(e.number in r for r in wanted))
    if not chosen:
        raise ValueError(f"the list has {len(found.entries)} videos, so there is nothing at {items}")
    missing = [r.start for r in wanted if r.start > len(found.entries)]
    if missing:
        log(f"warning: the list has {len(found.entries)} videos, so there is nothing at {items_text(missing)}")
    return Playlist(found.title, chosen, found.total)
