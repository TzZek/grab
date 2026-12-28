"""Make a video vertical (9:16), the shape of Shorts, TikTok and Reels."""

from __future__ import annotations

from pathlib import Path

from grab import log
from grab.probe import probe
from grab.progress import run_ffmpeg

WIDTH, HEIGHT = 1080, 1920
BLUR, CROP = "blur", "crop"

# Some old videos have pixels that are not square.
_SQUARE = "scale=trunc(iw*sar/2)*2:trunc(ih/2)*2,setsar=1"


def filters(style: str) -> str:
    """The ffmpeg filters that turn any picture into a vertical one."""
    if style == CROP:
        return f"{_SQUARE},scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,crop={WIDTH}:{HEIGHT},setsar=1"
    # The background is blurred while small, which is far faster and looks the same.
    w, h = WIDTH // 4, HEIGHT // 4
    return (f"{_SQUARE},split[a][b];"
            f"[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},gblur=sigma=10,"
            f"eq=brightness=-0.08,scale={WIDTH}:{HEIGHT}[back];"
            f"[b]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease:force_divisible_by=2[front];"
            "[back][front]overlay=(W-w)/2:(H-h)/2,setsar=1")


def is_vertical(width: int | None, height: int | None) -> bool:
    return bool(width and height) and abs(width / height - WIDTH / HEIGHT) < 0.02


def reshape(video: Path, style: str) -> Path:
    """Make the video vertical, replacing it. Returns the new path."""
    log("making it vertical...")
    output = video.with_name(f"{video.stem}.mp4")
    part = video.with_name("vertical.part.mp4")
    run_ffmpeg(["-i", str(video), "-vf", filters(style),
                "-c:v", "libx264", "-crf", "18", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", str(part)],
               "making it vertical", probe(video).duration_seconds)
    if output != video:
        video.unlink()
    part.replace(output)
    return output
