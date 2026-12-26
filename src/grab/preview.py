"""Fetch single frames or a short run of frames for the live preview in the UI.

Frames come from ffmpeg as raw pixels; graphics.py draws them.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections.abc import AsyncIterator, Coroutine
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from pathlib import Path

from grab.graphics import BLOCKS, SIXEL, Box
from grab.playlist import Playlist, from_info, linked_entries
from grab.post import Media, Post, PostError, fetch, post_id

FPS = 12
# Seeking to the very end of a file yields nothing, and the clip stops just
# before its end time anyway, so the end picture is taken slightly earlier.
_BEFORE_END = 0.1
_LOOKUP_TIMEOUT = 40
_FRAME_TIMEOUT = 20


class PreviewError(Exception):
    """Carries a message meant for the user."""


@dataclass(frozen=True)
class Chapter:
    start: float
    end: float
    title: str


@dataclass(frozen=True)
class Source:
    """Something ffmpeg can seek in, and what is known about it."""
    location: str  # empty if there is only sound
    title: str = ""
    duration: float | None = None
    headers: dict = field(default_factory=dict)
    uploader: str = ""
    date: str = ""  # 2024-03-12
    lines: int = 0  # the best quality on offer, as in 1080p
    chapters: tuple[Chapter, ...] = ()
    aspect: float = 16 / 9
    post: Post | None = None  # what the link leads to, if it is to a post on X
    extra: str = ""  # anything else worth knowing
    without_picture: str = "sound only, so there is nothing to show"  # said if location is empty
    fallback: Source | None = None  # to use when this one turns out not to work
    sharper: Source | None = None  # the same video in more detail, but slower to seek in
    valid_from: float = 0  # YouTube refuses some links for the first few seconds
    found_at: float = field(default_factory=time.monotonic)

    @property
    def is_remote(self) -> bool:
        return "://" in self.location

    @property
    def wait(self) -> float:
        """Seconds until the site will answer."""
        return min(max(self.valid_from - time.time(), 0), 30)

    @property
    def is_expired(self) -> bool:
        return self.is_remote and time.monotonic() - self.found_at > 1800


_unfinished: set[asyncio.Task] = set()


async def _finish(cleanup: Coroutine) -> None:
    """Wait for a cleanup that also completes if we are cancelled meanwhile,
    as happens when keys are pressed in quick succession."""
    task = asyncio.ensure_future(cleanup)
    _unfinished.add(task)
    task.add_done_callback(_unfinished.discard)
    await asyncio.shield(task)


async def cleaned_up() -> None:
    """Wait until every process that was cut short is gone."""
    await asyncio.sleep(0)  # let what was just cancelled get to its cleanup
    while _unfinished:
        await asyncio.wait(_unfinished)


async def _start(cmd: list[str], **options) -> asyncio.subprocess.Process:
    """Start a command that writes to a pipe. If we are cancelled halfway
    through starting it, nobody would know the process, so stop it here."""
    starting = asyncio.ensure_future(asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, **options))
    try:
        return await asyncio.shield(starting)
    except asyncio.CancelledError:
        async def clean_up() -> None:
            await _stop(await starting)
        await _finish(clean_up())
        raise


async def _run(cmd: list[str], timeout: float) -> tuple[int, bytes, str]:
    """Run a command, killing it if it takes too long or is no longer wanted."""
    proc = await _start(cmd, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        raise PreviewError("the video took too long to answer") from None
    finally:
        await _stop(proc)
    return proc.returncode or 0, out, err.decode(errors="replace").strip()


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        # Not wait(): that hangs while unread output is left in the pipe.
        await _finish(proc.communicate())


class IsList(PreviewError):
    """The link is to a playlist, channel or album."""

    def __init__(self, found: Playlist) -> None:
        super().__init__("this link holds several videos")
        self.playlist = found


# Enough to choose from in a menu; long channels have thousands.
LIST_LIMIT = 300


async def find_source(target: str, cookies_from_browser: str = "") -> Source:
    """Turn a file path or URL into something ffmpeg can read frames from."""
    path = Path(target).expanduser()
    if "://" not in target:
        if not path.is_file():
            raise PreviewError("no such file")
        return await asyncio.to_thread(_local_source, path)
    if post_id(target):
        # Not through yt-dlp's own lookup: for a post without a video that
        # visits the address of the first link in it.
        try:
            return _post_source(await asyncio.to_thread(fetch, target, cookies_from_browser))
        except PostError as e:
            raise PreviewError(str(e)) from None

    from grab.download import _ytdlp_cookie_args, impersonate_args, is_live_channel_url
    from grab.util import ytdlp_cmd
    if is_live_channel_url(target):
        raise PreviewError("this is a live channel, not a video")
    cookie_args, cookies_file = _ytdlp_cookie_args(target, cookies_from_browser)
    try:
        # A small H.264 stream, because it is by far the quickest to seek in.
        code, out, err = await _run(
            [*ytdlp_cmd(), "-J", "--no-playlist", "--flat-playlist", "--playlist-items", f"1:{LIST_LIMIT}", "-f", "bv*/b/ba", "-S", "res:360,vcodec:h264",
             *impersonate_args(target), *cookie_args, "--", target], _LOOKUP_TIMEOUT)
    finally:
        if cookies_file:
            try:
                os.unlink(cookies_file)
            except OSError:
                pass
    try:
        info = json.loads(out)
    except json.JSONDecodeError:
        info = None
    if code or not info:
        reason = next((ln for ln in reversed(err.splitlines()) if ln.startswith("ERROR")), "")
        raise PreviewError(reason.removeprefix("ERROR:").strip() or "could not read this link")
    if "entries" in info:
        if linked_entries(info):
            raise IsList(from_info(info))
        entries = [e for e in info["entries"] or [] if e]
        if len(entries) != 1:
            raise PreviewError("this link holds several videos")
        info = entries[0]
    if info.get("is_live"):
        raise PreviewError("this video is still live")
    has_picture = info.get("url") and info.get("vcodec") != "none"
    duration, day = info.get("duration"), str(info.get("upload_date") or "")
    quick, sharper = _streams(info) if has_picture else (None, None)
    return replace(
        quick or Source(""),
        title=_one_line(info.get("title")),
        duration=duration,
        uploader=_one_line(info.get("channel") or info.get("uploader")),
        date=f"{day[:4]}-{day[4:6]}-{day[6:]}" if len(day) == 8 else "",
        lines=max(map(_lines, [info, *(info.get("formats") or [])])),
        chapters=_chapters(info.get("chapters"), duration),
        aspect=_aspect(info.get("width"), info.get("height")),
        sharper=sharper)


def _post_source(post: Post) -> Source:
    photos = sum(m.kind == "photo" for m in post.media)
    count = len(post.videos)
    known = {
        "title": _one_line("".join(p.text for p in post.parts)), "uploader": f"{post.name} (@{post.handle})",
        "date": f"{post.time.astimezone():%Y-%m-%d}" if post.time else "", "post": post,
        "extra": ", ".join(filter(None, [f"{count} videos" if count > 1 else "",
                                         f"{photos} photo{'s' if photos > 1 else ''}" if photos else ""])),
        "without_picture": "this post has no video to show",
    }
    if not post.videos:
        return Source("", **known)
    video: Media = post.videos[0]
    quick, sharp = video.file_for(360), video.file_for(720)
    return Source(quick, duration=video.duration, lines=min(video.width, video.height), aspect=video.aspect,
                  sharper=Source(sharp) if sharp != quick else None, **known)


def _one_line(text: object) -> str:
    """Text from a website, without line breaks and control characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split())


def _aspect(width: int | None, height: int | None) -> float:
    return width / height if width and height else 16 / 9


def _lines(f: dict) -> int:
    return min(f.get("width") or 0, f.get("height") or 0)


def _chapters(found: list | None, duration: float | None) -> tuple[Chapter, ...]:
    chapters = []
    for c in found or []:
        start, end = c.get("start_time"), c.get("end_time") or duration
        if start is not None and end and end > start:
            chapters.append(Chapter(start, end, _one_line(c.get("title")) or "untitled"))
    return tuple(chapters)


def _streams(info: dict) -> tuple[Source | None, Source | None]:
    """The quick and the sharp version to take pictures from."""
    # YouTube's plain files are slow to seek in, and for some videos the 360p
    # one is a stub without any picture. Its HLS streams are quick and complete.
    prefer_hls = info.get("extractor_key") == "Youtube"

    def order(f: dict) -> tuple:
        # Then the lower frame rate: less to read for one picture.
        return -_lines(f), prefer_hls != _is_hls(f), f.get("fps") or 0

    usable = sorted((f for f in info.get("formats") or [] if f.get("url")
                     and str(f.get("vcodec")).startswith(("avc1", "h264"))), key=order)
    same = [f for f in usable if _lines(f) == _lines(info) and f["url"] != info["url"]]
    quick = [info, *same]
    if prefer_hls:
        quick.sort(key=lambda f: not _is_hls(f))
    sharp = [f for f in usable if _lines(info) < _lines(f) <= 720]
    # If the small versions are all unusable a larger one still will do.
    return _chain([*quick[:3], *sharp[:1]]), _chain(sharp[:2])


def _is_hls(f: dict) -> bool:
    return str(f.get("protocol")).startswith("m3u8")


def _chain(formats: list[dict]) -> Source | None:
    """A source that falls back to the next format when one does not work."""
    source = None
    for f in reversed(formats):
        source = Source(f["url"], headers=f.get("http_headers") or {}, valid_from=f.get("available_at") or 0,
                        fallback=source)
    return source


def _local_source(path: Path) -> Source:
    from grab.probe import probe
    try:
        info = probe(path)
    except (RuntimeError, ValueError):
        raise PreviewError("not a video file") from None
    has_picture = info.media_type in ("video", "gif") and info.width
    if not has_picture and info.media_type != "audio":
        raise PreviewError("not a video file")
    return Source(str(path.resolve()) if has_picture else "", _one_line(path.name), info.duration_seconds,
                  lines=min(info.width or 0, info.height or 0), aspect=_aspect(info.width, info.height))


def _ffmpeg(source: Source, at: float, box: Box, *extra: str, filters: str = "", colors: int = 256) -> list[str]:
    cmd = ["ffmpeg", "-nostdin", "-v", "error"]
    if source.is_remote and source.headers:
        cmd += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in source.headers.items())]
    w, h = box.pixels
    # dar is the shape the video wants to be shown in.
    shape = f"dar/{box.pixel_aspect}"
    chain = (f"scale=w='max(2,trunc(min({w},{h}*{shape})))':h='max(2,trunc(min({h},{w}/({shape}))))'"
             f"{':flags=area' if box.mode == BLOCKS else ''},"
             f"format=rgb24,pad={w}:{h}:-1:-1:color=0x{box.background}")
    pixels = "rgb24"
    if box.mode == SIXEL:
        pixels = "pal8"
        chain += (",split[a][b];[a]palettegen=stats_mode=single:reserve_transparent=0"
                  f":max_colors={colors}[p];[b][p]paletteuse=new=1:dither=bayer:bayer_scale=4")
    return [*cmd, "-ss", f"{max(at, 0):.3f}", "-i", source.location, "-an", "-sn", *extra,
            "-vf", filters + chain, "-f", "rawvideo", "-pix_fmt", pixels, "-"]


_broken: set[str] = set()  # locations that failed while another one worked


def _candidates(source: Source) -> list[Source]:
    chain, following = [], source
    while following:
        chain.append(following)
        following = following.fallback
    return [s for s in chain if s.location not in _broken] or chain[-1:]


async def still(source: Source, at: float, box: Box) -> bytes:
    """One frame at the given time, as box.frame_bytes of pixels."""
    failed, first_error = [], None
    for candidate in _candidates(source):
        try:
            frame = await _still(candidate, at, box)
        except PreviewError as e:
            failed.append(candidate.location)
            first_error = first_error or e
        else:
            _broken.update(failed)
            return frame
    assert first_error
    raise first_error


async def _still(source: Source, at: float, box: Box) -> bytes:
    await asyncio.sleep(source.wait)
    err = ""
    # The last frame can sit well before the end (long audio tail, low frame
    # rate), so step back if there is nothing at the requested time.
    for back in (0, 1, 5):
        code, out, err = await _run(_ffmpeg(source, at - back, box, "-frames:v", "1"),
                                    _FRAME_TIMEOUT / 2 if source.fallback else _FRAME_TIMEOUT)
        if len(out) >= box.frame_bytes:
            return out[:box.frame_bytes]
        if code or at - back <= 0:
            break
    raise PreviewError(_explain(err))


def _explain(error: str) -> str:
    """ffmpeg's messages are for developers; keep only what helps."""
    refused = re.search(r"(?:Server returned|HTTP error) (\d{3}[^\n(]*)", error)
    return f"the site refused: {refused[1].strip()}" if refused else "no picture could be read here"


def end_time(source: Source, end: float | None) -> float | None:
    """Where to take the end picture. None if the video's length is unknown."""
    if source.duration:
        end = min(end or source.duration, source.duration)
    return max(end - _BEFORE_END, 0) if end else None


async def play(source: Source, start: float, end: float | None, box: Box) -> AsyncIterator[tuple[float, bytes]]:
    """Yield (time, frame) at normal speed, skipping frames that are late."""
    candidates = _candidates(source)
    for candidate in candidates:
        shown = False
        try:
            # aclosing: stop ffmpeg right away when the viewer stops watching.
            async with aclosing(_play(candidate, start, end, box)) as frames:
                async for item in frames:
                    shown = True
                    yield item
            return
        except PreviewError:
            if shown or candidate is candidates[-1]:
                raise


async def _play(source: Source, start: float, end: float | None, box: Box) -> AsyncIterator[tuple[float, bytes]]:
    await asyncio.sleep(source.wait)
    length = ["-t", f"{end - start:.3f}"] if end is not None else []
    proc = await _start(_ffmpeg(source, start, box, *length, filters=f"fps={FPS},", colors=128),
                        stderr=asyncio.subprocess.DEVNULL, limit=box.frame_bytes * 2)
    assert proc.stdout is not None
    try:
        began, n = None, 0
        while True:
            try:
                frame = await asyncio.wait_for(proc.stdout.readexactly(box.frame_bytes), _FRAME_TIMEOUT)
            except asyncio.IncompleteReadError:
                break
            except asyncio.TimeoutError:
                raise PreviewError("the video stopped loading") from None
            now = time.monotonic()
            began = now if began is None else began
            wait = began + n / FPS - now
            if wait > 0:
                await asyncio.sleep(wait)
            if wait < -1:
                began -= wait  # it stalled: carry on from here, don't race to catch up
            if wait > -1 / FPS or wait < -1:
                yield start + n / FPS, frame
            n += 1
        if n == 0:
            raise PreviewError("nothing to play here")
    finally:
        await _stop(proc)
