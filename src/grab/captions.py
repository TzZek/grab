"""Burn captions into a video so they show wherever it is played."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from grab import log
from grab.probe import probe
from grab.progress import run_ffmpeg


def split_segments(segments: list[dict], max_chars: int) -> list[dict]:
    """Break speech segments into single caption lines.

    Whisper segments can run for a whole sentence, which would cover half the
    picture. Time is shared out in proportion to the length of each line.
    """
    out = []
    for seg in segments:
        # Braces and angle brackets are styling commands to the renderer.
        text = seg["text"].translate(str.maketrans("{}<>", "()()"))
        words = [w[i:i + max_chars] for w in text.split() for i in range(0, len(w), max_chars)]
        lines: list[str] = []
        for word in words:
            if lines and len(lines[-1]) + 1 + len(word) <= max_chars:
                lines[-1] += " " + word
            else:
                lines.append(word)
        total = sum(map(len, lines))
        at = seg["start"]
        for line in lines:
            end = at + (seg["end"] - seg["start"]) * len(line) / total
            out.append({"start": at, "end": end, "text": line})
            at = end
    return out


def burn(video: Path, segments: list[dict], style: str = "") -> Path:
    """Render segments onto the video, replacing it. Returns the new path.

    style: also make it vertical, in the same step, so it is only encoded once.
    """
    from grab import vertical
    from grab.transcribe import _write_srt
    info = probe(video)
    width, height = (vertical.WIDTH, vertical.HEIGHT) if style else (info.width or 1920, info.height or 1080)
    reshape = f"{vertical.filters(style)}," if style else ""
    lines = split_segments(segments, 42 if width >= height else 26)
    # Text is 5.5% of the shorter side, in the renderer's units, where the
    # picture is always 288 tall.
    size = round(288 * 0.055 * min(width, height) / height, 1)
    # The apps for vertical video cover the lowest fifth with their own text.
    margin = 62 if style else 24 if width >= height else 40
    look = f"Fontsize={size},Bold=1,Outline={size / 12:.1f},Shadow=0,MarginV={margin}"
    log("adding captions...")
    output = video.with_name(f"{video.stem}.mp4")
    with tempfile.TemporaryDirectory(prefix="grab_caps_") as tmp:
        # A fixed name in the working directory avoids filter path escaping.
        _write_srt(lines, Path(tmp) / "captions.srt")
        part = Path(tmp) / "out.mp4"
        run_ffmpeg(["-i", str(video.resolve()), "-vf", f"{reshape}subtitles=captions.srt:force_style='{look}'",
                    "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "192k", str(part)],
                   "adding captions", info.duration_seconds, cwd=Path(tmp))
        shutil.move(part, output)
    if output != video:
        video.unlink()
    return output
