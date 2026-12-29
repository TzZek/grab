"""Download media from URLs using cobalt API or yt-dlp.

Run directly: python -m grab.download <url> [--cobalt <api_url>] [--quality 720] [--audio-only]
Outputs JSON to stdout with the downloaded file path and metadata.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path

import httpx

from grab import MediaInfo, log, vlog
from grab.clip import ClipRange, cut, write_sidecar
from grab.cobalt import needs_cobalt
from grab.detect import knows_photos, knows_video
from grab.image import IMAGE_EXTENSIONS
from grab.playlist import HINT, linked_entries
from grab.probe import probe
from grab.progress import run_ytdlp, track
from grab.util import header_filename, human_size, sanitize_filename, ytdlp_cmd

# Instagram stories and highlights. yt-dlp handles these but needs a logged-in
# session; cobalt has no reliable support, so we bypass it for these URLs.
# Examples:
#   /stories/{username}/                 - all active stories from a user
#   /stories/{username}/{story_id}/      - a single story
#   /stories/highlights/{highlight_id}/  - all items in a saved highlight
_INSTAGRAM_STORY_RE = re.compile(
    r"^https?://(?:www\.)?instagram\.com/stories/[^/?#]+",
    re.IGNORECASE,
)


class NotOneVideo(RuntimeError):
    """The link does lead to video, but to a list, or to a stream that is still going."""


def is_instagram_story(url: str) -> bool:
    """Match Instagram story or highlight URLs."""
    return bool(_INSTAGRAM_STORY_RE.match(url))


_INSTAGRAM_REEL_RE = re.compile(
    r"^https?://(?:[\w-]+\.)*instagram\.com/(?:[\w.]+/)?reels?/[\w-]+(?:[/?#]|$)",
    re.IGNORECASE,
)


def is_instagram_reel(url: str) -> bool:
    return bool(_INSTAGRAM_REEL_RE.match(url))


# Kick sits behind Cloudflare bot protection that rejects yt-dlp's default
# TLS fingerprint with HTTP 403. yt-dlp's --impersonate (backed by curl_cffi,
# installed via the yt-dlp[curl-cffi] extra) presents a real browser
# fingerprint, which is enough to get through.
_IMPERSONATE_DOMAINS = {"kick.com"}


def impersonate_args(url: str) -> list[str]:
    """Return --impersonate args for domains behind TLS-fingerprint checks."""
    from urllib.parse import urlparse
    host = urlparse(url).netloc.lower()
    host = host.removeprefix("www.")
    if not any(host == d or host.endswith("." + d) for d in _IMPERSONATE_DOMAINS):
        return []
    import importlib.util
    if importlib.util.find_spec("curl_cffi") is None:
        log("warning: this site blocks yt-dlp without browser impersonation. "
            "Install with: uv pip install 'yt-dlp[curl-cffi]'")
        return []
    return ["--impersonate", "chrome"]


# Bare channel URLs on these hosts are live streams: yt-dlp either fails
# ("channel is not currently live") or starts recording with no end. VODs
# live under other paths (twitch.tv/videos/<id>, kick.com/<ch>/videos/<uuid>),
# so a single-segment path means live. Clips on subdomains (clips.twitch.tv)
# or behind ?clip= query params don't match.
_LIVE_CHANNEL_HOSTS = {"twitch.tv", "kick.com"}


def is_live_channel_url(url: str) -> bool:
    """Match twitch.tv/<channel> and kick.com/<channel> live-stream URLs."""
    from urllib.parse import parse_qs, urlparse
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    host = host.removeprefix("www.")
    if host not in _LIVE_CHANNEL_HOSTS:
        return False
    if "clip" in parse_qs(parsed.query):
        return False
    parts = [p for p in parsed.path.split("/") if p]
    return len(parts) == 1


def fetch_metadata(url: str, cookies_from_browser: str = "") -> dict | None:
    """Look a link up via yt-dlp without downloading. None if that did not work.

    The result describes one video ('uploader', 'title', 'is_live', ...), or a
    list, in which case it has 'entries' (two at most, enough to tell).
    """
    cmd = [*ytdlp_cmd(), "-J", "--no-playlist", "--flat-playlist", "--playlist-items", "1:2", *impersonate_args(url)]
    try:
        with cookies_for(url, cookies_from_browser) as cookie_args:
            result = subprocess.run([*cmd, *cookie_args, url], capture_output=True, text=True, timeout=30)
        if expired_cookies(result.stderr or ""):
            _say_login_expired(cookies_from_browser)
        info = json.loads(result.stdout) if result.returncode == 0 else None
    except (subprocess.TimeoutExpired, json.JSONDecodeError):
        return None
    if not isinstance(info, dict):
        return None
    entries = [e for e in info.get("entries") or [] if e]
    if len(entries) == 1 and entries[0].get("_type", "video") == "video":
        return entries[0]  # a post with one video
    return info


# Links on the sites cobalt is for that always lead to one video, never to a
# post that may have photos as well.
_ONE_VIDEO_RE = re.compile(
    r"^https?://(?:[\w-]+\.)*(?:tiktok\.com/@[^/]*/video/|instagram\.com/(?:[\w.]+/)?reels?/"
    r"|facebook\.com/(?:watch|reel|[^/]+/videos)\b|fb\.watch/)", re.IGNORECASE)


def _is_found(meta: dict | None) -> bool:
    """Whether a lookup already has the addresses of the files of one video."""
    if not meta or meta.get("entries"):
        return False
    return any(isinstance(f, dict) and f.get("url") and f.get("vcodec") != "none" for f in meta.get("formats") or [meta])


def _is_only_video(url: str, meta: dict | None) -> bool:
    return any(_ONE_VIDEO_RE.match(link) for link in (url, str((meta or {}).get("webpage_url") or "")))


def _uploader(meta: dict | None) -> str:
    meta = meta or {}
    first = next((e for e in meta.get("entries") or [] if e), {})
    return next((str(d[k]) for d in (meta, first) for k in ("uploader", "channel") if d.get(k)), "")


def normalize_quality(quality: str | int) -> str:
    """Normalize a quality setting to 'max' or a bare number of lines.

    Accepts 1080, "1080", "1080p", and "max". Config files and profiles are
    hand-written TOML, so integers are expected here too.
    """
    q = str(quality).strip().lower()
    if q == "max":
        return q
    q = q.removesuffix("p")
    if not q.isdigit() or int(q) == 0:
        raise ValueError(f"Unknown quality '{quality}'. Use max or a height like 1080, 720, 480.")
    return q


_UNNAMED = "cobalt_download"


def _fetch_cobalt_file(dl_url: str, output_dir: Path, default_stem: str, default_ext: str,
                       stem_suffix: str = "", reject_images: bool = False) -> Path | None:
    """Stream one file cobalt pointed us at. Returns None when it is unusable.

    An error status, a dropped connection, or an empty body all mean "no
    file", so the caller can fall back instead of saving an error page as
    if it were the video.
    """
    out_path = None
    try:
        with httpx.stream("GET", dl_url, follow_redirects=True, timeout=300) as stream:
            if stream.status_code >= 400:
                log(f"cobalt download failed: HTTP {stream.status_code}")
                return None
            # Try to get extension from content-type or URL
            ct = stream.headers.get("content-type", "")
            ext = _ext_from_content_type(ct) or _ext_from_url(dl_url) or default_ext
            if reject_images and (ct.lower().startswith("image/") or ext.lower() in IMAGE_EXTENSIONS):
                log("cobalt returned a Reel cover instead of video")
                return None
            # Use Content-Disposition filename if available (often has username/title)
            stem = _stem_from_header(stream.headers.get("content-disposition", "")) or default_stem
            # For a post on X that is only twitter_<number>.
            if re.match(r"twitter_\d+", stem) and default_stem != _UNNAMED:
                stem = default_stem
            # Not with_suffix(): titles contain dots ("Dr. Smith v1.5 interview").
            out_path = output_dir / f"{stem}{stem_suffix}{ext}"
            with open(out_path, "wb") as f:
                f.writelines(track(stream.iter_bytes(chunk_size=65536), "downloading",
                                   stream.headers.get("content-length")))
    except httpx.HTTPError as e:
        log(f"cobalt download failed: {e}")
        if out_path:
            out_path.unlink(missing_ok=True)
        return None
    if out_path.stat().st_size == 0:
        log("cobalt download failed: empty file")
        out_path.unlink()
        return None
    return out_path


def download_cobalt(
    url: str,
    api_url: str,
    output_dir: Path,
    quality: str = "1080",
    audio_only: bool = False,
    title: str = "",
) -> Path | list[Path] | None:
    """Try downloading via cobalt API. title names files that come without a name. Returns file path, list of paths for galleries, or None on failure."""
    body = {
        "url": url,
        "downloadMode": "audio" if audio_only else "auto",
        "videoQuality": normalize_quality(quality),
        "filenameStyle": "basic",
    }

    try:
        resp = httpx.post(
            api_url,
            json=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            timeout=30,
        )
        data = resp.json()
    except (httpx.HTTPError, json.JSONDecodeError) as e:
        log(f"cobalt request failed: {e}")
        return None

    status = data.get("status")
    stem = sanitize_filename(title, fallback=_UNNAMED)

    if status in ("redirect", "tunnel"):
        dl_url = data["url"]
    elif status == "picker":
        if not is_instagram_reel(url):
            return _download_cobalt_picker(data["picker"], output_dir, stem)
        dl_url = next((item["url"] for item in data["picker"]
                       if item.get("type") == "video" and item.get("url")), None)
        if not dl_url:
            return None
    elif status == "error":
        code = data.get("error", {}).get("code", "unknown")
        log(f"cobalt error: {code}")
        return None
    else:
        log(f"cobalt unexpected response: {data}")
        return None

    log("downloading via cobalt...")
    # Instagram sometimes serves only the Reel cover to cobalt.
    return _fetch_cobalt_file(dl_url, output_dir, stem, ".mp4",
                              reject_images=is_instagram_reel(url))


def _download_cobalt_picker(picker: list[dict], output_dir: Path, stem: str) -> list[Path] | None:
    """Download all items from a cobalt picker response (gallery/carousel).

    Returns None when nothing could be fetched, so the caller falls back."""
    paths = []
    log(f"downloading {len(picker)} items via cobalt...")
    for i, item in enumerate(picker):
        dl_url = item.get("url")
        if not dl_url:
            continue
        # cobalt picker item types: "photo", "video", "gif"
        item_type = item.get("type", "")
        default_ext = {"photo": ".jpg", "gif": ".gif"}.get(item_type, ".mp4")
        out_path = _fetch_cobalt_file(dl_url, output_dir, stem, default_ext, stem_suffix=f"_{i}")
        if out_path is None:
            log(f"warning: item {i+1}/{len(picker)} could not be downloaded, skipping it")
            continue
        paths.append(out_path)
        log(f"  [{i+1}/{len(picker)}] {out_path.name}")
    return paths or None


def _service_for_url(url: str) -> str | None:
    """Map a URL to a cookies.json service key (reddit/instagram/twitter/youtube)."""
    from urllib.parse import urlparse
    host = urlparse(url).netloc.lower()
    host = host.removeprefix("www.")
    if "reddit.com" in host or host.endswith("redd.it"):
        return "reddit"
    if "instagram.com" in host:
        return "instagram"
    if "x.com" in host or "twitter.com" in host:
        return "twitter"
    if "youtube.com" in host or "youtu.be" in host:
        return "youtube"
    if "twitch.tv" in host:
        return "twitch"
    if "kick.com" in host:
        return "kick"
    return None


# Cookie domains that don't follow the .{service}.com convention
# build_netscape_cookies defaults to.
# Twitter's API lives on api.x.com; .twitter.com cookies are never sent there.
_SERVICE_COOKIE_DOMAINS = {"twitch": ".twitch.tv", "twitter": ".x.com"}


def _ytdlp_cookie_args(url: str, cookies_from_browser: str) -> tuple[list[str], str | None]:
    """Resolve yt-dlp cookie arguments for a URL.

    yt-dlp's --cookies-from-browser relies on the system keyring to decrypt
    Chromium cookies and frequently can't ("cannot decrypt v11 cookies: no key
    found"), leaving the request unauthenticated. cobalt's cookies.json already
    holds decrypted cookies, so when it has an entry for this URL's platform we
    re-emit them in Netscape format and hand yt-dlp a --cookies file instead.
    Falls back to --cookies-from-browser when there is no matching entry.

    Returns (extra_args, temp_cookie_file); the caller must unlink the temp file.
    """
    from grab.cobalt import build_netscape_cookies
    service = _service_for_url(url)
    if service:
        nc = build_netscape_cookies(service, _SERVICE_COOKIE_DOMAINS.get(service))
        if nc:
            fd, path = tempfile.mkstemp(prefix="grab-cookies-", suffix=".txt")
            os.write(fd, nc.encode())
            os.close(fd)
            os.chmod(path, 0o600)
            vlog(f"using ~/.config/grab/cookies.json ({service}) for yt-dlp")
            return ["--cookies", path], path
    if cookies_from_browser:
        return ["--cookies-from-browser", cookies_from_browser], None
    return [], None


@contextmanager
def cookies_for(url: str, cookies_from_browser: str) -> Iterator[list[str]]:
    """The yt-dlp cookie arguments for a URL. Removes the file they may refer to."""
    args, path = _ytdlp_cookie_args(url, cookies_from_browser)
    try:
        yield args
    finally:
        if path:
            Path(path).unlink(missing_ok=True)


def expired_cookies(stderr: str) -> bool:
    """Whether yt-dlp said that the site no longer accepts the saved login."""
    return "cookies are no longer valid" in stderr


@cache
def _say_login_expired(browser: str) -> None:
    """Only once, although looking a video up and downloading it can both notice."""
    log("warning: the site no longer accepts your saved login, so only public videos will work. "
        f"To refresh it, log in with {browser or 'your browser'}, "
        f"then run: grab cobalt cookies {browser or '<browser>'}")


def download_ytdlp_playlist(
    url: str,
    output_dir: Path,
    cookies_from_browser: str = "",
) -> list[Path]:
    """Download every item from a yt-dlp playlist URL (e.g. Instagram stories/highlights).

    Order is preserved by prefixing filenames with the playlist index. Instagram
    requires a logged-in session for these endpoints, so a cookie source is
    effectively mandatory.
    """
    # %(id)s is the unique Instagram media id; appending it last guarantees
    # distinct names even when items share a short or empty title.
    out_template = str(output_dir / "%(playlist_index)03d_%(title).40s_%(id)s.%(ext)s")
    cmd = [
        *ytdlp_cmd(), "--yes-playlist", "--write-info-json",
        "--no-abort-on-error",  # one bad item shouldn't drop the rest of the playlist
        "--merge-output-format", "mp4",
        "-o", out_template,
    ]

    cookie_args, cookies_file = _ytdlp_cookie_args(url, cookies_from_browser)
    cmd += cookie_args

    cmd.append(url)
    log("downloading via yt-dlp (playlist)...")
    yt_stderr = ""
    try:
        result = run_ytdlp(cmd)
        yt_stderr = result.stderr.strip()
        # yt-dlp drops photo-only story items (no video format to match);
        # gallery-dl is purpose-built for Instagram and picks them up.
        _supplement_with_gallery_dl(url, output_dir, cookies_file, cookies_from_browser)
    finally:
        if cookies_file:
            try:
                os.unlink(cookies_file)
            except OSError:
                pass

    files = sorted(
        (f for f in output_dir.iterdir()
         if f.is_file() and not f.name.endswith(".info.json")),
        key=lambda f: f.name,
    )

    if not files:
        tail = yt_stderr.splitlines()[-1] if yt_stderr else "unknown error"
        if any(s in tail.lower() for s in ("login required", "rate-limit", "login or 2fa",
                                           "need to log in", "empty media response")):
            raise RuntimeError(
                f"yt-dlp could not authenticate: {tail}\n"
                "Instagram stories and highlights require a logged-in session. Either:\n"
                "  1. add an 'instagram' entry to ~/.config/grab/cookies.json, or\n"
                "  2. run: grab config set cookies_from_browser <chrome|brave|firefox|zen|...>"
            )
        raise RuntimeError(f"yt-dlp failed:\n{yt_stderr}")
    return files


def _gallery_dl_invocation() -> list[str] | None:
    """Resolve how to call gallery-dl. Prefers `python -m gallery_dl` so we
    pick up the package installed in this Python env even when its bin/
    directory isn't on PATH (the common case when grab is invoked via a
    symlink from ~/.local/bin)."""
    import importlib.util
    if importlib.util.find_spec("gallery_dl") is not None:
        return [sys.executable, "-m", "gallery_dl"]
    binary = shutil.which("gallery-dl")
    return [binary] if binary else None


def _supplement_with_gallery_dl(url: str, output_dir: Path, cookies_file: str | None,
                                 cookies_from_browser: str = "") -> None:
    """Use gallery-dl to fetch story photos that yt-dlp drops.

    Filtered to image extensions so any videos yt-dlp already grabbed aren't
    duplicated. No-op (with a loud hint) if gallery-dl isn't installed.
    """
    invocation = _gallery_dl_invocation()
    if not invocation:
        log("warning: gallery-dl is not installed, so the photos in stories will be skipped.")
        log("  install with: uv sync --locked --inexact")
        return

    cmd = list(invocation) + [
        "-D", str(output_dir),  # flat layout, override extractor subdirs
        "--no-mtime",
        "--filter", "extension in ('jpg','jpeg','png','webp','heic','heif')",
    ]
    if cookies_file:
        cmd += ["--cookies", str(cookies_file)]
    elif cookies_from_browser:
        cmd += ["--cookies-from-browser", cookies_from_browser]
    cmd.append(url)

    log("scanning for photos via gallery-dl...")
    vlog(f"gallery-dl cmd: {' '.join(cmd)}")
    before = {p.name for p in output_dir.iterdir() if p.is_file()}
    result = subprocess.run(cmd, capture_output=True, text=True)
    after = {p.name for p in output_dir.iterdir() if p.is_file()}
    new_files = after - before

    if result.returncode != 0:
        lines = (result.stderr or result.stdout).strip().splitlines()
        tail = lines[-1] if lines else "unknown"
        log(f"warning: gallery-dl pass failed (non-fatal): {tail}")
        if result.stderr.strip():
            vlog(f"gallery-dl stderr:\n{result.stderr.strip()}")
        return

    if new_files:
        log(f"gallery-dl added {len(new_files)} photo(s)")
    else:
        log("gallery-dl found no additional photos")
        if result.stderr.strip():
            vlog(f"gallery-dl stderr:\n{result.stderr.strip()}")


# yt-dlp aborts with one of these when a post holds only photos (no video
# stream to select). Instagram photo posts, image tweets, etc. land here; the
# media is real, it just isn't a video, so gallery-dl can pick it up instead.
_NO_VIDEO_MARKERS = (
    "no video formats found",
    "no video could be found",
    "there is no video",
    "no video in this",
    "requested format is not available",
)


def _is_no_video_error(err: str) -> bool:
    """True when yt-dlp failed only because the post has no video (it's photos)."""
    low = err.lower()
    return any(m in low for m in _NO_VIDEO_MARKERS)


def download_gallery_dl(
    url: str,
    output_dir: Path,
    cookies_from_browser: str = "",
) -> list[Path]:
    """Download a post's photos (and any videos) via gallery-dl.

    yt-dlp only understands video posts; an image post has no format for it to
    select and it aborts. gallery-dl is purpose-built for these and returns
    every item in the post, so it's the fallback for single photos and photo
    carousels on Instagram, Twitter, Reddit, and friends.

    Returns the list of downloaded file paths (newest run only).
    """
    invocation = _gallery_dl_invocation()
    if not invocation:
        raise RuntimeError(
            "yt-dlp found no video in this post, and gallery-dl (which fetches "
            "photos) is not installed.\n"
            "  install with: uv sync --locked --inexact"
        )

    cmd = list(invocation) + ["-D", str(output_dir), "--no-mtime"]
    # gallery-dl accepts the same --cookies / --cookies-from-browser flags as yt-dlp.
    cookie_args, cookies_file = _ytdlp_cookie_args(url, cookies_from_browser)
    cmd += cookie_args
    cmd.append(url)

    log("downloading via gallery-dl...")
    vlog(f"gallery-dl cmd: {' '.join(cmd)}")
    before = {p.name for p in output_dir.iterdir() if p.is_file()}
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)
    finally:
        if cookies_file:
            try:
                os.unlink(cookies_file)
            except OSError:
                pass

    new_files = sorted(
        (p for p in output_dir.iterdir()
         if p.is_file() and p.name not in before
         and not p.name.endswith((".info.json", ".json"))),
        key=lambda p: p.name,
    )

    if not new_files:
        lines = (result.stderr or result.stdout).strip().splitlines()
        tail = lines[-1] if lines else "unknown error"
        raise RuntimeError(f"gallery-dl could not fetch this post: {tail}")
    return new_files


def download_ytdlp(
    url: str,
    output_dir: Path,
    quality: str = "1080",
    audio_only: bool = False,
    cookies_from_browser: str = "",
    clip: ClipRange | None = None,
    several: bool = False,
    found: dict | None = None,
    name: str = "",
) -> Path | list[Path]:
    """Download via yt-dlp, only the given range if clip is set. Returns file path.

    several: the link is to a post with more than one video. Fetches them all
    and returns a list.
    found: what fetch_metadata() said about the video, to save looking it up again.
    name: what to call the file, instead of the title the site gives.
    """
    stem = sanitize_filename(name, max_len=60).replace("%", "%%") if name else "%(title).60s"
    out_template = str(output_dir).replace("%", "%%") + f"/{stem}{'_%(playlist_index)02d' if several else ''}.%(ext)s"

    # --no-playlist only picks the video in a link that names both a video and
    # a list. For a link to just a list it would still fetch everything.
    cmd = [*ytdlp_cmd(), "--no-playlist", "--write-info-json", "-o", out_template,
           # Streams come in hundreds of small pieces; get a few at a time.
           "--concurrent-fragments", "4",
           # A stream that is still going would be recorded until it ends.
           "--match-filters", "!is_live"]
    if not several:
        cmd += ["--playlist-items", "1"]
    cmd += impersonate_args(url)

    if audio_only:
        # bestaudio avoids pulling the full video just to strip it: Twitch
        # VODs expose an Audio_Only stream, and a multi-hour broadcast is
        # tens of GB as video vs hundreds of MB as audio.
        cmd += ["-f", "bestaudio/best", "-x", "--audio-format", "mp3"]
    else:
        cmd += ["-f", "bestvideo+bestaudio/best", "--merge-output-format", "mp4"]
        # "res" is the smaller dimension, so 1080 means 1080x1920 for vertical
        # video. A height<=1080 filter would drop those to 608x1080.
        quality = normalize_quality(quality)
        sort = [f"res:{quality}"] if quality != "max" else []
        if found and needs_cobalt(url):
            # Like cobalt, take the kind of video that plays everywhere.
            sort = ["vcodec:h264", *(sort or ["res"])]
        if clip:
            # Clips are re-encoded in the container they arrive in, and x264
            # in mp4 is far faster than VP9 in webm.
            sort = [*(sort or ["res"]), "ext:mp4:m4a"]
        if sort:
            cmd += ["-S", ",".join(sort)]
    if clip:
        cmd += ["--download-sections", clip.section, "--force-keyframes-at-cuts"]
        if not audio_only:
            cmd += ["--downloader-args", "ffmpeg_o:-crf 18 -preset veryfast"]

    log(f"downloading {clip.label} via yt-dlp..." if clip else "downloading via yt-dlp...")

    with cookies_for(url, cookies_from_browser) as cookie_args, _saved_lookup(found) as source:
        # If the addresses found earlier do not work, yt-dlp looks them up again.
        result = run_ytdlp([*cmd, *cookie_args, *(source or [url])])
        if result.returncode and cookie_args and is_instagram_reel(url):
            # A stale Instagram session can break extraction of public Reels.
            log("retrying Instagram Reel without cookies...")
            public = run_ytdlp([*cmd, url])
            if public.returncode == 0:
                result = public

    if expired_cookies(result.stderr or ""):
        _say_login_expired(cookies_from_browser)

    if result.returncode != 0:
        err = (result.stderr or "").strip()
        if "authentication is required" in err.lower() or "login required" in err.lower():
            service = _service_for_url(url) or "<service>"
            raise RuntimeError(
                f"yt-dlp could not authenticate:\n{err}\n"
                f"This site now requires a logged-in session. Refresh cookies with:\n"
                f"  grab cobalt cookies {cookies_from_browser or '<browser>'}\n"
                f"(saves a '{service}' entry to ~/.config/grab/cookies.json)"
            )
        raise RuntimeError(f"yt-dlp failed:\n{err}")

    # Find the downloaded file (skip .info.json sidecar)
    files = sorted(
        (f for f in output_dir.iterdir() if not f.name.endswith(".info.json")),
        key=lambda f: f.stat().st_mtime, reverse=True,
    )
    if not files:
        if "does not pass filter" in (result.stdout or ""):
            raise NotOneVideo(_STILL_LIVE)
        raise RuntimeError("yt-dlp produced no output file")
    for file in files:
        _slim_info_json(file.with_suffix(".info.json"))
    return sorted(files) if several else files[0]


@contextmanager
def _saved_lookup(found: dict | None) -> Iterator[list[str]]:
    """The yt-dlp arguments to go on from an earlier lookup, or [] without one."""
    if not found:
        yield []
        return
    if found.get("extractor") == "generic":
        # Asked for a web page, some sites send one instead of the video.
        found = {**found, "http_headers": {**(found.get("http_headers") or {}), "Accept": "*/*"}}
    # Private, as the addresses can belong to a login.
    fd, path = tempfile.mkstemp(prefix="grab-lookup-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(found, f)
        yield ["--load-info-json", path]
    finally:
        Path(path).unlink(missing_ok=True)


_STILL_LIVE = "this stream is still live, and would be recorded until it ends. Try again when it is over."


# yt-dlp's sidecar carries every automatic-caption track URL (150+ languages)
# and every format record; that is ~10 MB per video and nothing downstream
# reads it. Keep the descriptive fields only.
_INFO_JSON_DROP = ("automatic_captions", "formats", "requested_formats", "thumbnails", "heatmap")


def _write_info_json(media: Path, meta: dict | None) -> None:
    """Save what is known about a video next to it, for the notes."""
    if meta and not meta.get("entries"):
        details = {k: v for k, v in meta.items() if k not in _INFO_JSON_DROP}
        media.with_suffix(".info.json").write_text(json.dumps(details, ensure_ascii=False))


def _slim_info_json(path: Path) -> None:
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text())
        if not any(k in data for k in _INFO_JSON_DROP):
            return
        for key in _INFO_JSON_DROP:
            data.pop(key, None)
        path.write_text(json.dumps(data, ensure_ascii=False))
    except (OSError, ValueError):
        pass


def download(
    url: str,
    output_dir: str | Path | None = None,
    cobalt_api: str | None = None,
    quality: str = "1080",
    audio_only: bool = False,
    cookies_from_browser: str = "",
    clip: ClipRange | None = None,
    title: str = "",
    only_video: bool = False,
) -> MediaInfo | list[MediaInfo]:
    """Download media and return its metadata.

    title names the files if the site does not.
    only_video: the post is known to have one video and nothing else.

    With clip set, the result is just that range. yt-dlp fetches only the
    part it needs; anything else is downloaded whole and cut here.

    On the sites cobalt is for, it goes first where a post can have photos
    that yt-dlp would leave out. It also goes first if an api url is given.
    Returns a list of MediaInfo for gallery/carousel posts.
    """
    if is_live_channel_url(url):
        raise RuntimeError(
            f"{url} is a live channel page, not a VOD.\n"
            "Grab a finished broadcast instead:\n"
            "  twitch: https://www.twitch.tv/videos/<id>  (channel page -> Videos tab)\n"
            "  kick:   https://kick.com/<channel>/videos/<uuid>"
        )

    if output_dir is None:
        output_dir = Path(tempfile.mkdtemp(prefix="grab_"))
    else:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

    cobalt_api = cobalt_api or os.environ.get("GRAB_COBALT_API")
    path = None

    # Instagram stories/highlights: cobalt has no reliable support, route
    # straight to yt-dlp with playlist mode so every item in the set comes back.
    if is_instagram_story(url):
        log("instagram story/highlight detected")
        if not cookies_from_browser:
            log("warning: stories and highlights require Instagram login. "
                "Set: grab config set cookies_from_browser <browser>")
        meta = fetch_metadata(url, cookies_from_browser)
        uploader = _uploader(meta)
        paths = download_ytdlp_playlist(url, output_dir, cookies_from_browser)
        return _described(paths, uploader)

    photos = not audio_only and not clip and knows_photos(url)
    meta = None if photos and not knows_video(url) else fetch_metadata(url, cookies_from_browser)
    if photos and not _is_found(meta):
        return _described(download_gallery_dl(url, output_dir, cookies_from_browser), "")
    if meta and meta.get("is_live"):
        raise NotOneVideo(_STILL_LIVE)
    if meta and linked_entries(meta):
        count = meta.get("playlist_count") if len(meta["entries"]) > 1 else None
        raise NotOneVideo(f"this link is a list{f' of {count}' if count else ''}, not a single video. {HINT}")
    several = len((meta or {}).get("entries") or []) > 1
    uploader = _uploader(meta)
    found = meta if _is_found(meta) else None

    # Auto-start cobalt for platforms that need it
    if not cobalt_api:
        direct = found and (only_video or _is_only_video(url, meta))
        if needs_cobalt(url) and not direct:
            try:
                from grab.cobalt import ensure_running
                cobalt_api = ensure_running(cookies_from_browser)
            except Exception as e:
                log(f"cobalt auto-start failed: {e}, trying yt-dlp...")

    if uploader:
        vlog(f"metadata: uploader={uploader}")
    if clip:
        # Fails here, before downloading, when the range is past the end.
        clip = clip.within((meta or {}).get("duration"))
    needs_cut = clip is not None

    if cobalt_api:
        result = download_cobalt(url, cobalt_api, output_dir, quality, audio_only,
                                 title or str((meta or {}).get("title") or ""))
        if isinstance(result, list):
            return _described(result, uploader)
        path = result
        if path:
            _write_info_json(path, meta)
        else:
            vlog("cobalt failed, falling back to yt-dlp")
            log("cobalt failed, falling back to yt-dlp...")

    if path is None:
        if several and clip:
            raise ValueError("--clip needs a post with a single video")
        try:
            if several:
                return _described(download_ytdlp(url, output_dir, quality, audio_only, cookies_from_browser,
                                                 several=True, name=title), uploader)
            if clip:
                try:
                    path = download_ytdlp(url, output_dir, quality, audio_only, cookies_from_browser, clip=clip,
                                          found=found, name=title)
                    needs_cut = False
                except RuntimeError as e:
                    if _is_no_video_error(str(e)) or "could not authenticate" in str(e):
                        raise
                    vlog(f"partial download failed: {e}")
                    log("could not fetch just that part, downloading the whole thing...")
            if path is None:
                path = download_ytdlp(url, output_dir, quality, audio_only, cookies_from_browser,
                                      found=found, name=title)
        except RuntimeError as e:
            # Image posts have no video for yt-dlp to grab. Fall back to
            # gallery-dl, which returns the photo(s) as a gallery.
            if audio_only or is_instagram_reel(url) or not _is_no_video_error(str(e)):
                raise
            log("no video in this post, fetching photos via gallery-dl...")
            paths = download_gallery_dl(url, output_dir, cookies_from_browser)
            return _described(paths, uploader)
        # yt-dlp .info.json has metadata too
        if not uploader:
            for sj in output_dir.glob("*.info.json"):
                try:
                    sj_data = json.loads(sj.read_text())
                    uploader = sj_data.get("uploader") or sj_data.get("channel") or ""
                except (json.JSONDecodeError, OSError):
                    pass
                break

    if clip:
        sidecar = path.with_suffix(".info.json")
        try:
            details = json.loads(sidecar.read_text())
        except (OSError, ValueError):
            details = {k: v for k, v in (meta or {}).items() if k not in _INFO_JSON_DROP}
        if needs_cut:
            whole, path = path, cut(path, output_dir, clip)
            if whole != path:
                whole.unlink()
        write_sidecar(path, details, url, clip)

    info = probe(path)
    info.uploader = uploader or None
    log(f"downloaded: {path.name} ({human_size(info.size_bytes)})")
    return info


def _described(paths: list[Path], uploader: str) -> list[MediaInfo]:
    infos = []
    for path in paths:
        info = probe(path)
        info.uploader = uploader or None
        log(f"downloaded: {path.name} ({human_size(info.size_bytes)})")
        infos.append(info)
    return infos


def _ext_from_content_type(ct: str) -> str | None:
    mapping = {
        "video/mp4": ".mp4",
        "video/webm": ".webm",
        "audio/mpeg": ".mp3",
        "audio/ogg": ".ogg",
        "audio/wav": ".wav",
        "audio/mp4": ".m4a",
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/heic": ".heic",
    }
    for key, ext in mapping.items():
        if key in ct:
            return ext
    return None


def _stem_from_header(header: str) -> str | None:
    """Filename without its media extension, from a Content-Disposition header.

    Only a real extension is removed, so "Talk v1.5" keeps its ".5".
    """
    from grab.detect import MEDIA_EXTENSIONS
    name = header_filename(header)
    if name and Path(name).suffix.lower() in MEDIA_EXTENSIONS | IMAGE_EXTENSIONS:
        name = Path(name).stem
    return name


def _ext_from_url(url: str) -> str | None:
    from urllib.parse import urlparse
    path = urlparse(url).path
    if "." in path.split("/")[-1]:
        return "." + path.split(".")[-1].split("?")[0][:5]
    return None


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Download media from a URL")
    parser.add_argument("url", help="URL to download")
    parser.add_argument("--cobalt", help="Cobalt API URL")
    parser.add_argument("--quality", default="1080", help="Video quality (default: 1080)")
    parser.add_argument("--audio-only", action="store_true")
    parser.add_argument("--output-dir", help="Directory to save to (default: temp dir)")
    args = parser.parse_args()

    info = download(
        url=args.url,
        output_dir=args.output_dir,
        cobalt_api=args.cobalt,
        quality=args.quality,
        audio_only=args.audio_only,
    )
    print(info.to_json())


if __name__ == "__main__":
    main()
