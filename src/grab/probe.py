"""Probe media files with ffprobe and return structured metadata.

Run directly: python -m grab.probe <file>
Outputs JSON to stdout with file metadata.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from grab import MediaInfo, log

# Image formats that can hold more than one frame. A multi-frame file here is
# an animation (gif/apng/animated webp/avif), which grab treats as its own
# media type ("gif") so it routes through ffmpeg instead of ImageMagick.
ANIMATABLE_IMAGE_EXTENSIONS = {".gif", ".png", ".apng", ".webp", ".avif"}


def probe(path: str | Path) -> MediaInfo:
    """Run ffprobe on a file and return structured MediaInfo."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    result = subprocess.run(
        [
            "ffprobe",
            "-v", "quiet",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr}")

    data = json.loads(result.stdout)
    fmt = data.get("format", {})
    streams = data.get("streams", [])

    # Embedded cover art (mp3/m4a/flac album art) shows up as a video stream
    # with the attached_pic disposition; skip it or audio files probe as video.
    video = next((s for s in streams if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)

    duration = None
    if "duration" in fmt:
        duration = float(fmt["duration"])

    # Detect media type: image extensions split into static ("image") and
    # animated ("gif") so gifs keep their format through the pipeline.
    # Frame counting goes through ImageMagick (is_animated) because ffprobe
    # cannot demux animated webp on all builds.
    from grab.image import IMAGE_EXTENSIONS, is_animated
    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTENSIONS:
        if suffix in ANIMATABLE_IMAGE_EXTENSIONS and is_animated(path):
            media_type = "gif"
        else:
            media_type = "image"
    elif video and duration and duration > 0:
        media_type = "video"
    elif audio:
        media_type = "audio"
    else:
        media_type = "video"  # default assumption

    return MediaInfo(
        path=str(path.resolve()),
        size_bytes=path.stat().st_size,
        duration_seconds=duration,
        width=int(video["width"]) if video and "width" in video else None,
        height=int(video["height"]) if video and "height" in video else None,
        codec=video.get("codec_name") if video else None,
        audio_codec=audio.get("codec_name") if audio else None,
        format=fmt.get("format_name"),
        media_type=media_type,
    )


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: python -m grab.probe <file>", file=sys.stderr)
        sys.exit(1)

    info = probe(sys.argv[1])
    print(info.to_json())


if __name__ == "__main__":
    main()
