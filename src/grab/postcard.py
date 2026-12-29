"""Draw a post as a picture, or as a GIF in which its video plays."""

from __future__ import annotations

import base64
import math
import re
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import urlparse

import httpx

from grab import log, omarchy, vlog
from grab.browser import Browser, BrowserError
from grab.clip import clock
from grab.gif import to_gif
from grab.post import Media, Part, Post
from grab.progress import run_ffmpeg
from grab.util import partial, temp_dir

WIDTH = 660  # of the picture, in CSS pixels
_SCALE = 2
_GIF_WIDTH = 720
# Chromium cannot draw a picture with more lines than this.
_MOST_LINES = 16000
_TALLEST = 680  # of a single photo or video, in CSS pixels
_GAP = 4

# ---------------------------------------------------------------------------
# Pictures
# ---------------------------------------------------------------------------


def _from_x(url: str) -> bool:
    parts = urlparse(url)
    return parts.scheme == "https" and f".{parts.hostname}".endswith(".twimg.com")


def _sized(url: str) -> str:
    """The address of a photo in a size that looks sharp on the card."""
    return url if "?" in url else f"{url}?name=large"


def _wanted(post: Post) -> list[str]:
    images = [post.avatar, *(m.image for m in post.media), post.card.image if post.card else ""]
    return [i for i in images if i] + (_wanted(post.quoted) if post.quoted else [])


def fetch_images(post: Post) -> dict[str, str]:
    """The pictures of a post as data: addresses. What cannot be had is left out."""
    with httpx.Client(timeout=30, follow_redirects=False) as client:
        def get(url: str) -> bytes:
            response = client.get(url)
            response.raise_for_status()
            if not response.headers.get("content-type", "").startswith("image/"):
                raise httpx.HTTPError("not a picture")
            return response.content

        def load(url: str) -> tuple[str, str]:
            if not _from_x(url):
                return url, ""  # only ever talk to X
            # Profile pictures come 48 pixels wide unless asked otherwise.
            larger = re.sub(r"_normal(\.\w+)$", r"_400x400\1", url)
            for address in dict.fromkeys((_sized(url) if larger == url else larger, url)):
                try:
                    data = get(address)
                except httpx.HTTPError as e:
                    vlog(f"{address}: {e}")
                    continue
                kind = "png" if data.startswith(b"\x89PNG") else "webp" if data[8:12] == b"WEBP" else \
                    "gif" if data.startswith(b"GIF8") else "jpeg"
                return url, f"data:image/{kind};base64,{base64.b64encode(data).decode()}"
            log("warning: one of the pictures could not be loaded")
            return url, ""

        with ThreadPoolExecutor(6) as pool:
            return {url: data for url, data in pool.map(load, dict.fromkeys(_wanted(post))) if data}


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

_CSS = """
:root { --page: #dfe7ee; --card: #fff; --text: #0f1419; --soft: #536471; --line: #cfd9de; --link: #1d78c9;
        --fill: #eff3f4; --play: #1d78c9; --on-play: #fff; }
.dark { --page: #1b2026; --card: #000; --text: #e7e9ea; --soft: #8b9198; --line: #2f3336; --link: #4aa9f2;
        --fill: #202327; }
* { box-sizing: border-box; margin: 0; }
body { width: 660px; padding: 28px; background: var(--page); color: var(--text); font: 17px/1.42 Inter, "Adwaita Sans",
       "Segoe UI", Roboto, "Helvetica Neue", "Noto Sans", "Liberation Sans", Arial, "Noto Color Emoji", sans-serif;
       -webkit-font-smoothing: antialiased; }
.card { background: var(--card); border-radius: 20px; padding: 22px 24px 18px; box-shadow: 0 0 0 2px var(--edge, transparent); }
.card.bare { padding: 24px; }
.note { color: var(--soft); font-size: 14px; font-weight: 600; margin-bottom: 12px; }
.head { display: flex; align-items: center; gap: 12px; }
.avatar { width: 48px; height: 48px; border-radius: 50%; background: var(--fill); object-fit: cover; flex: none; }
.avatar.square { border-radius: 8px; }
.who { min-width: 0; flex: 1; line-height: 1.3; }
.name { display: flex; align-items: center; gap: 4px; font-weight: 700; }
.name span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.name svg { width: 19px; height: 19px; flex: none; }
.handle { color: var(--soft); font-size: 15px; }
.logo { width: 24px; height: 24px; align-self: flex-start; fill: var(--text); }
.text { white-space: pre-wrap; overflow-wrap: anywhere; margin-top: 14px; }
.text b { font-weight: 400; color: var(--link); }
.row { display: flex; gap: 4px; margin-top: 4px; }
.media { margin-top: 14px; }
.box { position: relative; overflow: hidden; min-width: 0; border-radius: 14px; background: var(--fill); }
.box img { display: block; width: 100%; height: 100%; object-fit: cover; }
.play { position: absolute; inset: 0; margin: auto; width: 68px; height: 68px; border-radius: 50%;
        background: var(--play); border: 3px solid var(--on-play); display: flex; align-items: center; justify-content: center; }
.play svg { width: 30px; height: 30px; fill: var(--on-play); margin-left: 5px; }
.small .play { width: 48px; height: 48px; } .small .play svg { width: 20px; height: 20px; margin-left: 3px; }
.length { position: absolute; left: 10px; bottom: 10px; padding: 1px 7px; border-radius: 5px; background: rgba(0, 0, 0, .75);
          color: #fff; font-size: 14px; font-weight: 600; }
.link { margin-top: 14px; border: 1px solid var(--line); border-radius: 14px; overflow: hidden; }
.link img { display: block; width: 100%; object-fit: cover; border-bottom: 1px solid var(--line); }
.link div { padding: 10px 14px; font-size: 15px; } .link small { display: block; color: var(--soft); font-size: 14px; }
.poll { margin-top: 14px; display: grid; gap: 6px; font-size: 15px; }
.poll div { position: relative; padding: 5px 12px; display: flex; justify-content: space-between; border-radius: 6px; overflow: hidden; }
.poll i { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 6px; background: var(--line); }
.poll span { position: relative; }
.quote { margin-top: 14px; border: 1px solid var(--line); border-radius: 14px; padding: 12px 14px 14px; font-size: 15px; }
.quote .head { gap: 7px; } .quote .avatar { width: 22px; height: 22px; } .quote .avatar.square { border-radius: 4px; }
.quote .name { min-width: 0; } .quote .name svg { width: 16px; height: 16px; }
.quote .handle { white-space: nowrap; } .quote .text { margin-top: 6px; } .quote .media, .quote .link { margin-top: 10px; }
.card > :first-child, .quote > :first-child { margin-top: 0; }
.when { color: var(--soft); font-size: 15px; margin-top: 14px; } .when b { color: var(--text); }
.counts { display: flex; gap: 28px; margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--line);
          color: var(--soft); font-size: 14px; }
.counts span { display: flex; align-items: center; gap: 7px; }
.counts svg { width: 18px; height: 18px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
/* For the GIF: where the videos go, in white on black. */
.playing .moves > * { visibility: hidden; }
.mask, .mask body { background: #000; }
.mask body * { visibility: hidden; }
.mask body .moves { visibility: visible; background: #fff; }
"""

_BADGE_COLORS = {"blue": "#1d9bf0", "gold": "#d9a514", "grey": "#829aab"}
_BADGE = ('<svg viewBox="0 0 24 24"><path fill="{}" d="M12 1.6l2.7 2 3.3-.3 1.2 3.1 3 1.5-.6 3.3 1.5 3-2.4 2.3-.2 3.4-3.3.7-1.9 '
          '2.8-3.3-1.2-3.3 1.2-1.9-2.8-3.3-.7-.2-3.4L.9 14.200l1.500-3-.6-3.300 3-1.500L6 3.300l3.300.3z"/>'
          '<path fill="none" stroke="#fff" stroke-width="2.200" stroke-linecap="round" stroke-linejoin="round" '
          'd="M7.700 12.300l2.900 2.900 5.600-6"/></svg>')
_LOGO = ('<svg class="logo" viewBox="0 0 24 24"><path d="M18.244 2.25h3.308l-7.227 8.260 8.502 11.240H16.170l-5.214-6.817'
         'L4.990 21.750H1.680l7.730-8.835L1.254 2.250H8.080l4.713 6.231zm-1.161 17.520h1.833L7.084 4.126H5.117z"/></svg>')
_PLAY = '<div class="play"><svg viewBox="0 0 24 24"><path d="M5 3l16 9-16 9z"/></svg></div>'
_ICONS = {
    "replies": '<path d="M4 4h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-7l-5 4v-4H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z"/>',
    "reposts": '<path d="M3 9l3.500-4L10 9M6.500 5v11a3 3 0 0 0 3 3H13M21 15l-3.500 4L14 15M17.500 19V8a3 3 0 0 0-3-3H11"/>',
    "likes": '<path d="M12 20.500S3 15.300 3 9a4.800 4.800 0 0 1 9-2.400A4.800 4.800 0 0 1 21 9c0 6.300-9 11.500-9 11.500z"/>',
    "bookmarks": '<path d="M6 3h12v18l-6-4.500L6 21z"/>',
}


def short_number(n: int) -> str:
    """1234567 as 1.2M."""
    for size, letter in ((10 ** 9, "B"), (10 ** 6, "M"), (10 ** 3, "K")):
        if n >= size:
            value = n / size
            return (f"{int(value * 10) / 10:g}" if value < 100 else f"{int(value)}") + letter
    return str(n)


def _when(time: datetime) -> str:
    time = time.astimezone()
    return f"{time.hour % 12 or 12}:{time:%M %p} \u00b7 {time:%b} {time.day}, {time.year}"


def _part(part: Part, full_links: bool) -> str:
    if part.link:
        return f"<b>{escape(part.link.full if full_links else part.link.shown)}</b>"
    return f"<b>{escape(part.text)}</b>" if part.is_tag else escape(part.text)


def _nameless(post: Post) -> Post:
    """The post without who wrote, reposted or was answered. Names in the text are part of what it says."""
    return replace(post, name="", handle="", avatar="", badge="", reposted_by="", reply_to="",
                   quoted=_nameless(post.quoted) if post.quoted else None)


def _head(post: Post, images: dict[str, str], quoted: bool) -> str:
    if not post.name:
        return ""
    shape = "avatar square" if post.square_avatar else "avatar"
    picture = images.get(post.avatar)
    avatar = f'<img class="{shape}" src="{picture}">' if picture else f'<div class="{shape}"></div>'
    badge = _BADGE.format(_BADGE_COLORS[post.badge]) if post.badge else ""
    name = f'<div class="name"><span>{escape(post.name)}</span>{badge}</div>'
    handle = f'<div class="handle">@{escape(post.handle)}</div>'
    if quoted:
        return f'<div class="head">{avatar}{name}{handle}</div>'
    return f'<div class="head">{avatar}<div class="who">{name}{handle}</div>{_LOGO}</div>'


def _box(media: Media, images: dict[str, str], style: str) -> str:
    inside = f'<img src="{images[media.image]}">' if media.image in images else ""
    if media.kind != "photo":
        length = "GIF" if media.kind == "gif" else clock(int(media.duration)) if media.duration else ""
        inside += _PLAY + (f'<div class="length">{length}</div>' if length else "")
    return f'<div class="box{" moves" if media.moves else ""}" style="{style}">{inside}</div>'


def _media(media: tuple[Media, ...], images: dict[str, str]) -> str:
    """Pictures in their own shape. Side by side they get the same height,
    which their widths are chosen for, so that nothing has to be cut off."""
    if not media:
        return ""
    if len(media) == 1:
        aspect = min(max(media[0].aspect, 0.4), 4)
        width = f"min(100%, {_TALLEST * aspect:.1f}px)"
        return f'<div class="media">{_box(media[0], images, f"width:{width};aspect-ratio:{aspect:.4f}")}</div>'
    items = list(media)
    rows = [items] if len(items) == 3 and all(m.aspect < 1 for m in items) else \
        ([items[:1]] if len(items) % 2 else []) + [items[i:i + 2] for i in range(len(items) % 2, len(items), 2)]
    lines = ""
    for row in rows:
        shapes = [min(max(m.aspect, 0.5), 3) for m in row]
        # Room for the gaps is taken evenly from the width of each.
        boxes = [_box(m, images, f"flex:{a:.4f} 1 0;aspect-ratio:{a:.4f}") for m, a in zip(row, shapes, strict=True)]
        lines += f'<div class="row">{"".join(boxes)}</div>'
    return f'<div class="media{" small" if len(items) > 1 else ""}">{lines}</div>'


def _link_preview(post: Post, images: dict[str, str]) -> str:
    card = post.card
    if not card or not (card.title or card.image in images):
        return ""
    picture = f'<img src="{images[card.image]}" style="aspect-ratio:{min(max(card.aspect, 1), 4):.4f}">' \
        if card.image in images else ""
    words = f"<small>{escape(card.site)}</small>{escape(card.title)}" if card.title else ""
    return f'<div class="link">{picture}{f"<div>{words}</div>" if words else ""}</div>'


def _poll(post: Post) -> str:
    if not post.poll:
        return ""
    total = sum(n for _, n in post.poll) or 1
    return '<div class="poll">' + "".join(
        f'<div><i style="width:{max(n / total * 100, 1):.1f}%"></i><span>{escape(label)}</span>'
        f"<span>{n / total:.0%}</span></div>" for label, n in post.poll) + "</div>"


def _body(post: Post, images: dict[str, str], full_links: bool, quoted: bool = False) -> str:
    text = "".join(_part(p, full_links) for p in post.parts)
    lang = f' lang="{escape(post.lang)}"' if post.lang else ""
    return (_head(post, images, quoted) + (f'<div class="text" dir="auto"{lang}>{text}</div>' if text else "")
            + _poll(post) + _media(post.media, images) + _link_preview(post, images))


def page(post: Post, images: dict[str, str], theme: str = "light", full_links: bool = False,
         hide_name: bool = False, hide_stats: bool = False) -> str:
    """The post as a web page that needs nothing from elsewhere.

    theme: "light", "dark" or what omarchy.current() returned.
    hide_stats: leaves out the date too, so that the post ends with what it says.
    """
    if hide_name:
        post = _nameless(post)
    if hide_stats:
        post = replace(post, time=None, counts={})
    style = _CSS + (omarchy.css(theme) if theme.startswith(omarchy.NAME) else "")
    notes = [f"{escape(post.reposted_by)} reposted"] if post.reposted_by else []
    notes += [f"Replying to @{escape(post.reply_to)}"] if post.reply_to and post.reply_to != post.handle else []
    quote = f'<div class="quote">{_body(post.quoted, images, full_links, True)}</div>' if post.quoted else ""
    views = post.counts.get("views")
    when = " \u00b7 ".join(filter(None, [_when(post.time) if post.time else "",
                                        f"<b>{short_number(views)}</b> Views" if views else ""]))
    counts = "".join(f'<span><svg viewBox="0 0 24 24">{icon}</svg>{short_number(post.counts[name])}</span>'
                     for name, icon in _ICONS.items() if name in post.counts)
    return (f'<!DOCTYPE html><html class="{escape(theme)}"><head><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; '
            f"style-src 'unsafe-inline'\"><style>{style}</style></head><body><div class=\"card{'' if when or counts else ' bare'}\">"
            + "".join(f'<div class="note">{n}</div>' for n in notes) + _body(post, images, full_links) + quote
            + (f'<div class="when">{when}</div>' if when else "")
            + (f'<div class="counts">{counts}</div>' if counts else "") + "</div></body></html>")


# ---------------------------------------------------------------------------
# Picture and GIF
# ---------------------------------------------------------------------------

def _picture(browser: Browser, post: Post, images: dict[str, str], *look: str | bool) -> tuple[bytes, int]:
    """Load the post into the browser. Returns it as a PNG, and the height of the page.

    look: what page() takes, in that order.
    """
    browser.load(page(post, images, *look), WIDTH)
    height = browser.run("Math.ceil(document.body.getBoundingClientRect().height)")
    return browser.picture(WIDTH, height, min(_SCALE, _MOST_LINES / height)), height


class Drawings:
    """Pictures of posts exactly as they would be saved, to look at first."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._folder: Path | None = None
        self._closed = False
        self._images: tuple[str, dict[str, str]] = ("", {})  # of the last post

    def get(self, post: Post, theme: str, full_links: bool, hide_name: bool = False, hide_stats: bool = False) -> Path:
        with self._lock:
            if self._closed:  # while this was waiting for its turn
                raise BrowserError("the preview was closed")
            if self._folder is None:
                self._folder = Path(tempfile.mkdtemp(prefix="grab_drawings_"))
            chosen = [word for word, on in (("links", full_links), ("noname", hide_name), ("nostats", hide_stats)) if on]
            path = self._folder / f"{'_'.join([post.id, theme, *chosen])}.png"
            if not path.exists():
                if self._images[0] != post.id:
                    self._images = post.id, fetch_images(post)
                with Browser() as browser:
                    data, _ = _picture(browser, post, self._images[1], theme, full_links, hide_name, hide_stats)
                self._folder.mkdir(mode=0o700, exist_ok=True)  # /tmp may have been cleaned up meanwhile
                with partial(path) as part:
                    part.write_bytes(data)
            return path

    def remove(self) -> None:
        with self._lock:
            self._closed = True
            if self._folder:
                shutil.rmtree(self._folder, ignore_errors=True)
                self._folder = None


def draw(post: Post, picture: Path, gif: Path | None = None, theme: str = "light", full_links: bool = False,
         start: float = 0, seconds: float = 3, fps: int = 15, max_bytes: int | None = None,
         hide_name: bool = False, hide_stats: bool = False) -> None:
    """Save the post as a PNG, and with gif also as a GIF in which its videos play."""
    log("drawing the post...")
    with temp_dir("grab_post_") as tmp:
        with Browser() as browser:
            data, height = _picture(browser, post, fetch_images(post), theme, full_links, hide_name, hide_stats)
            if gif:
                scale = min(_GIF_WIDTH / WIDTH, _MOST_LINES / height)
                boxes = browser.run("[...document.querySelectorAll('.moves')].map(e => e.getBoundingClientRect())"
                                    ".map(r => [r.x, r.y, r.width, r.height])")
                browser.run("document.documentElement.classList.add('playing')")
                (tmp / "card.png").write_bytes(browser.picture(WIDTH, height, scale))
                browser.run("document.documentElement.classList.add('mask')")
                (tmp / "mask.png").write_bytes(browser.picture(WIDTH, height, scale))
        with partial(picture) as part:
            part.write_bytes(data)
        if gif:
            places = [_whole_pixels(*(value * scale for value in box)) for box in boxes]
            film = _compose(tmp, post.videos, places, start, seconds, fps)
            to_gif(film, gif, fps=fps, width=_GIF_WIDTH, max_bytes=max_bytes, colors_from="full")


def _whole_pixels(x: float, y: float, w: float, h: float) -> tuple[int, int, int, int]:
    """The pixels a box touches. The mask takes care of those it only touches partly."""
    left, top = int(x), int(y)
    return left, top, math.ceil(x + w) - left, math.ceil(y + h) - top


def _compose(folder: Path, videos: list[Media], places: list[tuple[int, int, int, int]], start: float, seconds: float,
             fps: int) -> Path:
    """Lay the videos into the holes in the card."""
    longest = max(v.duration or seconds for v in videos)
    seconds = min(seconds, max(longest - start, 0.1))
    inputs: list[str] = []
    chain, below = "", "0:v"
    for i, (video, (x, y, w, h)) in enumerate(zip(videos, places, strict=True)):
        url = video.file_for(min(w, h))
        if not _from_x(url):
            raise RuntimeError("this video is not stored at X")
        piece = folder / f"{i}.mkv"
        begin = start if (video.duration or start + 1) > start else 0
        # Full colour first: in the usual video formats only even sizes and positions exist.
        run_ffmpeg(["-ss", f"{begin:.3f}", "-t", f"{seconds:.3f}", "-i", url, "-an", "-sn",
                    "-vf", f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
                           f"format=gbrp,crop={w}:{h}",
                    "-c:v", "ffv1", str(piece)], "getting the video", seconds)
        inputs += ["-stream_loop", "-1", "-i", str(piece)]
        chain += (f"[1:v]format=gray,crop={w}:{h}:{x}:{y}[m{i}];[{i + 2}:v]format=rgba[v{i}];"
                  f"[v{i}][m{i}]alphamerge[p{i}];[{below}][p{i}]overlay={x}:{y}:format=rgb[o{i}];")
        below = f"o{i}"
    film = folder / "film.mkv"
    still = ["-loop", "1", "-framerate", str(fps), "-i"]
    run_ffmpeg([*still, str(folder / "card.png"), *still, str(folder / "mask.png"), *inputs,
                "-filter_complex", chain.rstrip(";"), "-map", f"[{below}]", "-t", f"{seconds:.3f}",
                "-c:v", "ffv1", "-pix_fmt", "bgr0", str(film)], "putting the video in the post", seconds)
    return film
