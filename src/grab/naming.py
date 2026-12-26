"""Clean filename generation from URLs and metadata.

Run directly: python -m grab.naming "https://instagram.com/reel/abc123"
Outputs the generated filename stem (no extension).
"""

from __future__ import annotations

import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from grab.util import fit_bytes

SOURCE_PATTERNS = {
    "youtube": (r"(youtube\.com|youtu\.be)", "yt"),
    "instagram": (r"instagram\.com", "ig"),
    "twitter": (r"(twitter\.com|x\.com)", "x"),
    "tiktok": (r"tiktok\.com", "tt"),
    "reddit": (r"(reddit\.com|redd\.it)", "reddit"),
    "twitch": (r"twitch\.tv", "twitch"),
    "kick": (r"kick\.com", "kick"),
    "vimeo": (r"vimeo\.com", "vimeo"),
    "facebook": (r"(facebook\.com|fb\.watch)", "fb"),
    "pinterest": (r"pinterest\.com", "pin"),
    "tumblr": (r"tumblr\.com", "tumblr"),
    "bluesky": (r"bsky\.app", "bsky"),
    "snapchat": (r"snapchat\.com", "snap"),
    "soundcloud": (r"soundcloud\.com", "sc"),
    "bandcamp": (r"bandcamp\.com", "bc"),
    "bilibili": (r"bilibili\.com", "bili"),
    "dailymotion": (r"dailymotion\.com", "dm"),
    "rumble": (r"rumble\.com", "rumble"),
    "streamable": (r"streamable\.com", "streamable"),
    "loom": (r"loom\.com", "loom"),
    "vk": (r"vk\.com", "vk"),
    "ok": (r"ok\.ru", "ok"),
    "rutube": (r"rutube\.ru", "rutube"),
    "newgrounds": (r"newgrounds\.com", "ng"),
    "xiaohongshu": (r"xiaohongshu\.com", "xhs"),
}


def detect_source(url: str) -> str:
    """Detect the source platform from a URL."""
    host = urlparse(url).netloc.lower()
    for name, (pattern, short) in SOURCE_PATTERNS.items():
        if re.search(pattern, host):
            return short
    return "web"


# URL path segments that are route keywords, not usernames
_PATH_KEYWORDS = {
    "p", "reel", "reels", "tv", "stories", "live",  # instagram
    "status", "i",  # twitter/x
    "watch", "shorts", "channel", "c", "user", "playlist",  # youtube
    "video", "t",  # tiktok
    "comments", "r", "u",  # reddit
    "videos",  # facebook
    "profile", "post",  # bluesky
    "share",  # loom
    "track", "album",  # bandcamp
    "portal",  # newgrounds
    "explore",  # xiaohongshu
    "spotlight",  # snapchat
}


def extract_username(url: str) -> str:
    """Try to extract a username/uploader from a URL path.

    Works for URLs like:
      instagram.com/username/reel/ABC123
      instagram.com/reel/ABC123  (no username available)
      twitter.com/username/status/123
      tiktok.com/@username/video/123
    """
    parts = [p for p in urlparse(url).path.strip("/").split("/") if p]
    if not parts:
        return ""

    source = detect_source(url)

    if source == "ig":
        # instagram.com/username/reel/ID or instagram.com/username/p/ID
        # But instagram.com/reel/ID has no username
        if len(parts) >= 3 and parts[1] in ("reel", "reels", "p", "tv"):
            return parts[0].lstrip("@")
        # instagram.com/stories/{username}/ or /stories/{username}/{story_id}/
        # /stories/highlights/{id}/ has no username in the URL itself.
        if len(parts) >= 2 and parts[0] == "stories" and parts[1] != "highlights":
            return parts[1].lstrip("@")
        return ""

    if source == "x":
        # twitter.com/username/status/ID
        if len(parts) >= 1 and parts[0] not in _PATH_KEYWORDS:
            return parts[0].lstrip("@")
        return ""

    if source == "tt":
        # tiktok.com/@username/video/ID
        if len(parts) >= 1 and parts[0].startswith("@"):
            return parts[0].lstrip("@")
        return ""

    if source == "yt":
        # youtube.com/@channel/... or youtube.com/c/channel/...
        if len(parts) >= 1 and parts[0].startswith("@"):
            return parts[0].lstrip("@")
        if len(parts) >= 2 and parts[0] in ("c", "channel", "user"):
            return parts[1]
        return ""

    if source == "bsky":
        # bsky.app/profile/{handle}/post/{id}
        if len(parts) >= 2 and parts[0] == "profile":
            return parts[1].lstrip("@")
        return ""

    if source == "tumblr":
        # {username}.tumblr.com/post/... or tumblr.com/{username}/{post_id}
        host = urlparse(url).netloc.lower()
        if host.endswith(".tumblr.com"):
            sub = host.rsplit(".tumblr.com", 1)[0]
            if sub and sub != "www":
                return sub
        if len(parts) >= 2 and parts[0] not in _PATH_KEYWORDS:
            return parts[0].lstrip("@")
        return ""

    # Generic: first path segment if it looks like a username
    if len(parts) >= 2 and parts[0] not in _PATH_KEYWORDS:
        return parts[0].lstrip("@")
    return ""


def slugify(text: str, max_length: int = 60) -> str:
    """Convert text to a clean filename-safe slug."""
    # Letters of any script stay. Accents go from Latin letters only: in other
    # scripts the marks are part of the spelling.
    kept, base = [], ""
    for char in unicodedata.normalize("NFD", unicodedata.normalize("NFKC", text).lower()):
        if unicodedata.category(char).startswith("M"):
            if base and not base.isascii():
                kept.append(char)
        elif char.isalnum():
            base = char
            kept.append(char)
        else:
            base = ""
            kept.append("-")
    text = unicodedata.normalize("NFC", "".join(kept))
    text = re.sub(r"-+", "-", text).strip("-")
    # Truncate
    if len(text) > max_length:
        text = text[:max_length].rstrip("-")
    # Two of these, a date, and an ending have to fit in a file name.
    text = fit_bytes(text, 90).rstrip("-")
    return text or "untitled"


def generate_filename(
    url: str,
    title: str | None = None,
    template: str = "{source}_{username}_{title}_{date}",
    ext: str = ".mp4",
    username: str | None = None,
) -> str:
    """Generate a clean filename from URL and metadata.

    Template variables: {source}, {username}, {title}, {date}, {timestamp}
    """
    source = detect_source(url)
    # Prefer explicit username, fall back to URL extraction
    raw_username = username or extract_username(url)
    username_slug = slugify(raw_username) if raw_username else ""
    date_str = datetime.now().strftime("%Y%m%d")
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    if title:
        title_slug = slugify(title)
    else:
        # Extract something useful from the URL path
        path = urlparse(url).path.strip("/")
        last_segment = path.split("/")[-1] if path else "download"
        # Remove common prefixes like "reel", "watch", "video"
        if last_segment in ("watch", "video", "reel", "status", "p"):
            parts = path.split("/")
            last_segment = parts[-1] if len(parts) > 1 else "download"
        title_slug = slugify(last_segment)

    name = template.format(
        source=source,
        username=username_slug,
        title=title_slug,
        date=date_str,
        timestamp=timestamp,
    )
    # Clean up double underscores from empty variables (e.g. no username)
    name = re.sub(r"_+", "_", name).strip("_")

    return name + ext


def deduplicate(path: Path) -> Path:
    """If path exists, append _1, _2, etc."""
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    i = 1
    while True:
        candidate = parent / f"{stem}_{i}{suffix}"
        if not candidate.exists():
            return candidate
        i += 1


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: python -m grab.naming <url> [title]", file=sys.stderr)
        sys.exit(1)
    url = sys.argv[1]
    title = sys.argv[2] if len(sys.argv) > 2 else None
    print(generate_filename(url, title=title))


if __name__ == "__main__":
    main()
