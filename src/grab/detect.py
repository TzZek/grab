"""Smart URL type detection for routing.

Classifies URLs into: pdf, image, article, podcast, media.
Uses fast pattern matching first, then looks at the page itself.

Run directly: grab detect <url>
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

import httpx

from grab import vlog


class DetectionError(Exception):
    pass

# Content types for routing
PDF = "pdf"
IMAGE = "image"
ARTICLE = "article"
PODCAST = "podcast"
MEDIA = "media"

# Direct image URLs (single file, not a media platform post). .gif is included
# so direct gif links route through the image pipeline, which detects animation
# and keeps animated files as gifs (media_type "gif"). GIFs inside social posts
# still come through cobalt/yt-dlp as MEDIA.
STATIC_IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif",
    ".heic", ".avif", ".bmp", ".tiff", ".svg",
}

MEDIA_DOMAINS = {
    "youtube.com", "youtu.be",
    "instagram.com", "twitter.com", "x.com",
    "tiktok.com", "facebook.com", "fb.watch", "vimeo.com",
    "twitch.tv", "kick.com", "dailymotion.com",
    "reddit.com", "redd.it",
    "pinterest.com", "snapchat.com",
    "tumblr.com", "bsky.app",
    "bilibili.com", "streamable.com", "rumble.com",
    "loom.com", "vk.com", "ok.ru", "rutube.ru",
    "newgrounds.com", "xiaohongshu.com",
    "soundcloud.com", "bandcamp.com",
}

PODCAST_DOMAINS = {
    "podcasts.apple.com",
    "podcasts.google.com",
    "podbean.com",
    "anchor.fm",
}

MEDIA_EXTENSIONS = {
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".wmv", ".flv",
    ".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus",
}

_FEED_PATTERN = re.compile(r"(/feed|/rss|/atom|\.rss|\.atom)(/|$)", re.IGNORECASE)


def _strip_www(domain: str) -> str:
    return domain.removeprefix("www.")


def detect_from_url(url: str) -> str | None:
    """Classify URL by pattern matching alone. Returns None if ambiguous."""
    try:
        parsed = urlparse(url)
    except Exception:
        return None

    path = parsed.path.lower()
    domain = _strip_www(parsed.netloc.lower())
    result = None

    # PDF
    if path.endswith(".pdf"):
        result = PDF

    # Podcast platforms
    elif domain == "podcasts.apple.com" or domain == "open.spotify.com" and path.startswith("/episode") or domain in PODCAST_DOMAINS:
        result = PODCAST

    # Media platforms
    elif any(domain == d or domain.endswith("." + d) for d in MEDIA_DOMAINS):
        result = MEDIA

    else:
        # Direct media files
        ext = "." + path.rsplit(".", 1)[-1] if "." in path.split("/")[-1] else ""
        if ext in MEDIA_EXTENSIONS:
            result = MEDIA

        # Direct static image files
        elif ext in STATIC_IMAGE_EXTENSIONS:
            result = IMAGE

        # RSS/Atom feed patterns
        elif _FEED_PATTERN.search(path):
            result = PODCAST

    if result:
        vlog(f"pattern match: {result} for {domain}")
    return result


def knows_video(url: str) -> bool:
    """Whether yt-dlp was made to handle this address. Asks no website."""
    try:
        from yt_dlp.extractor import gen_extractor_classes
    except ImportError:
        return False
    return any(site.suitable(url) for site in gen_extractor_classes() if site.IE_NAME != "generic")


# What gallery-dl calls the pages that hold one work, unlike those of a user or
# a search, which can lead to thousands of files. "Gallery" can mean either.
_PHOTO_PAGES = {"image", "album", "artwork", "work", "deviation"}
_GALLERY_SITES = {"imgur", "behance", "flickr", "imgbox", "imagechest"}
_TEXT_SITES = {"ao3"}


def knows_photos(url: str) -> bool:
    """Whether gallery-dl was made to handle this address, and it is one work. Asks no website."""
    try:
        from gallery_dl import extractor
    except ImportError:
        return False
    found = extractor.find(url)
    if not found or found.category in _TEXT_SITES:
        return False
    return found.subcategory in _PHOTO_PAGES or (found.subcategory == "gallery" and found.category in _GALLERY_SITES)


_HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
_OG_TYPE_RE = re.compile(r"""<meta\b(?=[^>]*\bproperty=["']?og:type\b)[^>]*\bcontent=["']?([\w.]+)""", re.IGNORECASE)
# How news sites and blogs write the address of a story.
_STORY_RE = re.compile(r"^(?!.*/videos?/).*(?:/(?:19|20)\d\d/\d\d?/|/articles?/|/story/)", re.IGNORECASE)


def _kind_of_page(url: str, html: str) -> str:
    """Whether a web page is there to be read, or for its video or photos.

    Many news sites are known to yt-dlp for the videos in their stories, so
    being known is not enough.
    """
    m = _OG_TYPE_RE.search(html)
    says = m[1].lower() if m else ""
    if says.startswith("video"):
        return MEDIA
    if says == "article" or _STORY_RE.search(urlparse(url).path):
        return ARTICLE
    return MEDIA if knows_video(url) or knows_photos(url) else ARTICLE


def detect_from_page(url: str) -> str | None:
    """Classify a URL by what the server sends, reading no more of it than needed."""
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=10, headers=_HEADERS) as resp:
            ct = resp.headers.get("content-type", "").lower()
            head = b""
            if "html" in ct or "xml" in ct or not ct:
                for chunk in resp.iter_bytes():
                    head += chunk
                    if b"</head>" in head or len(head) > 500_000:
                        break
    except httpx.TimeoutException:
        vlog("the page did not answer in time")
        return None
    except Exception as e:  # noqa: BLE001 - any failure means "cannot tell"
        vlog(f"could not look at the page: {e}")
        return None

    vlog(f"content-type: {ct}")
    if "application/pdf" in ct:
        return PDF
    if ct.startswith("image/"):
        return IMAGE
    if ct.startswith(("audio/", "video/")):
        return MEDIA
    text = head.decode("utf-8", errors="ignore")
    if "rss+xml" in ct or "atom+xml" in ct:
        return PODCAST
    if "xml" in ct and "html" not in ct and re.search(r"<(rss|feed)\b", text[:2000], re.IGNORECASE):
        return PODCAST
    return _kind_of_page(url, text)


def detect(url: str) -> str:
    """Detect content type for a URL. Returns: pdf, image, article, podcast, or media."""
    result = detect_from_url(url) or detect_from_page(url)
    if result:
        return result
    # Network failed and no pattern match, so there is no way to tell.
    raise DetectionError(f"Could not determine content type for {url}")


def main() -> None:
    import sys
    if len(sys.argv) < 2:
        print("usage: grab detect <url>", file=sys.stderr)
        sys.exit(1)
    url = sys.argv[1]
    try:
        content_type = detect(url)
    except DetectionError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
    print(f"{content_type}: {url}")


if __name__ == "__main__":
    main()
