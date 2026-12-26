"""Cut a time range out of a video or audio file.

Run directly: grab clip <url-or-file> 12:30-13:45 [any grab flags]
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from grab import log
from grab.compress import AUDIO_CODECS
from grab.probe import probe
from grab.progress import run_ffmpeg

_HELP = "Use START-END, for example 12:30-13:45, 90-120, 1:02:03- (to the end)."
_UNITS_RE = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?", re.IGNORECASE)


def parse_time(text: str) -> float:
    """Parse '90', '12:30', '1:02:03.5' or '1h2m3s' into seconds."""
    text = text.strip()
    if re.fullmatch(r"\d+(?::\d{1,2}){0,2}(?:\.\d+)?", text):
        seconds = 0.0
        for part in text.split(":"):
            seconds = seconds * 60 + float(part)
        return seconds
    m = _UNITS_RE.fullmatch(text)
    if text and m:
        h, mins, s = (float(g or 0) for g in m.groups())
        return h * 3600 + mins * 60 + s
    raise ValueError(f"'{text}' is not a time. {_HELP}")


def _format(seconds: float) -> str:
    """750 -> '12m30s'. Safe in filenames, unlike 12:30."""
    h, rem = divmod(round(seconds, 2), 3600)
    m, s = divmod(rem, 60)
    head = f"{int(h)}h{int(m):02d}m" if h else f"{int(m)}m"
    whole, _, frac = f"{s:05.2f}".partition(".")
    frac = frac.rstrip("0")
    return f"{head}{whole}{'.' + frac if frac else ''}s"


def clock(seconds: float) -> str:
    """750 -> '12:30'. Reads back through parse_time."""
    h, rem = divmod(round(seconds, 2), 3600)
    m, s = divmod(rem, 60)
    text = f"{s:05.2f}".rstrip("0").rstrip(".") if s % 1 else f"{int(s):02d}"
    return f"{int(h)}:{int(m):02d}:{text}" if h else f"{int(m)}:{text}"


@dataclass(frozen=True)
class ClipRange:
    start: float
    end: float | None = None  # None means until the end

    @property
    def label(self) -> str:
        return f"{_format(self.start)}-{_format(self.end) if self.end is not None else 'end'}"

    @property
    def section(self) -> str:
        """yt-dlp --download-sections value."""
        return f"*{self.start:g}-{'inf' if self.end is None else f'{self.end:g}'}"

    def within(self, duration: float | None) -> ClipRange:
        """Fit the range to a known duration. Raises if it starts past the end."""
        if not duration:
            return self
        if self.start >= duration:
            raise ValueError(f"the clip starts at {_format(self.start)} but the video is only {_format(duration)} long")
        return ClipRange(self.start, min(self.end or duration, duration))


def parse_range(text: str) -> ClipRange:
    """Parse '12:30-13:45'. Either side may be empty."""
    # Dashes pasted from a web page are often the typographic kind.
    parts = re.split(r"[-\u2013\u2014]", str(text).strip())
    if len(parts) != 2 or not any(p.strip() for p in parts):
        raise ValueError(f"'{text}' is not a time range. {_HELP}")
    start = parse_time(parts[0]) if parts[0].strip() else 0.0
    end = parse_time(parts[1]) if parts[1].strip() else None
    if end is not None and end <= start:
        raise ValueError(f"the clip must end after it starts ('{text}')")
    return ClipRange(start, end)


def cut(input_path: Path, output_dir: Path, clip: ClipRange) -> Path:
    """Write the range to output_dir under the same name and return its path.

    Re-encodes: a stream copy can only start on a keyframe, which may be
    several seconds away from the requested time.
    """
    info = probe(input_path)
    clip = clip.within(info.duration_seconds)
    log(f"cutting {clip.label}...")
    ext = input_path.suffix.lower()
    if info.media_type == "audio":
        ext = ext if ext in AUDIO_CODECS else ".m4a"
        codecs = ["-vn", "-c:a", AUDIO_CODECS.get(ext, "aac"), "-b:a", "192k"]
    else:
        ext = ".mp4"
        codecs = ["-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                  "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-c:a", "aac", "-b:a", "192k"]
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"{input_path.stem}{ext}"
    # Written under another name first: the output may replace the input.
    part = output_dir / f"cutting{ext}"
    length = ["-t", f"{clip.end - clip.start:.3f}"] if clip.end is not None else []
    run_ffmpeg(["-ss", f"{clip.start:.3f}", "-i", str(input_path), *length, *codecs, str(part)],
               "cutting", (clip.end or info.duration_seconds or 0) - clip.start)
    part.replace(output)
    return output


def clip_url(url: str, clip: ClipRange) -> str:
    """Link to the clipped part of the source.

    Notes are matched by source URL, so this must differ from the link to the
    full video (and between clips of it) or one note would replace another.
    """
    parts = urlparse(url)
    host = parts.netloc.lower().removeprefix("www.").removeprefix("m.")
    if host in ("youtube.com", "youtu.be", "twitch.tv"):
        query = [(k, v) for k, v in parse_qsl(parts.query) if k not in ("t", "start", "end")]
        query.append(("t", f"{int(clip.start)}s"))
        if clip.end is not None and host != "twitch.tv":
            query.append(("end", str(round(clip.end))))
        parts = parts._replace(query=urlencode(query))
        if host != "twitch.tv":
            return urlunparse(parts)
    end = f",{clip.end:g}" if clip.end is not None else ""
    return urlunparse(parts._replace(fragment=f"t={clip.start:g}{end}"))


def moment_url(url: str, seconds: float) -> str | None:
    """Link to one moment in a video, or None where links cannot do that."""
    parts = urlparse(url)
    host = parts.netloc.lower().removeprefix("www.").removeprefix("m.")
    if host in ("youtube.com", "youtu.be", "twitch.tv"):
        query = [(k, v) for k, v in parse_qsl(parts.query) if k not in ("t", "start", "end")]
        return urlunparse(parts._replace(query=urlencode([*query, ("t", f"{int(seconds)}s")]), fragment=""))
    if host in ("vimeo.com", "dailymotion.com"):
        if host == "vimeo.com":
            return urlunparse(parts._replace(fragment=f"t={int(seconds)}s"))
        return urlunparse(parts._replace(query=f"start={int(seconds)}"))
    return None


def write_sidecar(media_path: Path, meta: dict, url: str, clip: ClipRange) -> None:
    """Describe the clip, rather than the full video, in its .info.json."""
    duration = probe(media_path).duration_seconds
    data = {k: v for k, v in meta.items()
            if k not in ("chapters", "original_url", "section_start", "section_end", "section_title", "section_number")}
    data.update({
        "title": f"{meta.get('title') or media_path.stem} ({clip.label})",
        "webpage_url": clip_url(meta.get("webpage_url") or url, clip),
        "duration": round(duration) if duration else None,
        "clip": {"start": clip.start, "end": clip.end, "source": meta.get("webpage_url") or url},
    })
    media_path.with_suffix(".info.json").write_text(json.dumps(data, ensure_ascii=False))
