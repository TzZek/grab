"""Convert video clips to high-quality GIFs using ffmpeg palette generation.

Run directly: python -m grab.gif video.mp4 -o output.gif
              python -m grab.gif video.mp4 --fps 15 --width 480
              python -m grab.gif video.mp4 --max-bytes 10485760
"""

from __future__ import annotations

from pathlib import Path

from grab import MediaInfo, log
from grab.probe import probe as probe_file
from grab.progress import run_ffmpeg
from grab.util import human_size, partial, temp_dir


def to_gif(
    input_path: str | Path,
    output_path: str | Path | None = None,
    fps: int = 15,
    width: int = 480,
    max_bytes: int | None = None,
    start: float | None = None,
    duration: float | None = None,
    colors_from: str = "diff",
) -> MediaInfo:
    """Convert video to GIF using ffmpeg two-step palette method.

    Args:
        fps: Frames per second (default 15, lower = smaller file)
        width: Output width in pixels (default 480, height auto-scales)
        max_bytes: Target max size — will reduce fps/width to fit
        start: Start time in seconds (trim)
        duration: Duration in seconds (trim)
        colors_from: "diff" picks the 256 colors for what moves, "full" for the whole picture
    """
    input_path = Path(input_path)
    if not input_path.exists():
        raise FileNotFoundError(f"File not found: {input_path}")

    if output_path is None:
        output_path = input_path.with_suffix(".gif")
    else:
        output_path = Path(output_path)

    if max_bytes:
        return _compress_gif(input_path, output_path, max_bytes, fps, width, start, duration, colors_from)

    _generate_gif(input_path, output_path, fps, width, start, duration, colors_from)
    info = probe_file(output_path)
    log(f"gif: {human_size(info.size_bytes)}, {info.width}x{info.height}")
    return info


def _generate_gif(
    input_path: Path,
    output_path: Path,
    fps: int,
    width: int,
    start: float | None,
    duration: float | None,
    colors_from: str = "diff",
) -> None:
    """Two-pass GIF generation: palette → final output."""

    time_args = []
    if start is not None:
        time_args += ["-ss", str(start)]
    if duration is not None:
        time_args += ["-t", str(duration)]

    # min() so small inputs are never upscaled (preset widths can exceed the source)
    filters = f"fps={fps},scale='min(iw,{width})':-1:flags=lanczos"

    with temp_dir("grab_gif_") as tmp, partial(output_path) as part:
        palette = tmp / "palette.png"
        run_ffmpeg([*time_args, "-i", str(input_path), "-vf", f"{filters},palettegen=stats_mode={colors_from}", str(palette)])
        run_ffmpeg([*time_args, "-i", str(input_path), "-i", str(palette),
                    "-lavfi", f"{filters} [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=5", str(part)],
                   "making the GIF", duration or probe_file(input_path).duration_seconds)


def _compress_gif(
    input_path: Path,
    output_path: Path,
    max_bytes: int,
    fps: int,
    width: int,
    start: float | None,
    duration: float | None,
    colors_from: str = "diff",
) -> MediaInfo:
    """Iteratively reduce quality to hit target size."""
    # Work down from the real width: _generate_gif never upscales, so steps
    # above it would all produce the same size.
    source_width = probe_file(input_path).width
    if source_width:
        width = min(width, source_width)
    attempts = [
        (fps, width),
        (fps, int(width * 0.75)),
        (max(fps - 5, 5), int(width * 0.75)),
        (max(fps - 5, 5), int(width * 0.5)),
        (8, int(width * 0.5)),
        (5, int(width * 0.25)),
    ]

    for try_fps, try_width in attempts:
        _generate_gif(input_path, output_path, try_fps, try_width, start, duration, colors_from)
        size = output_path.stat().st_size
        if size <= max_bytes:
            log(f"gif fits at {try_fps}fps, {try_width}px wide")
            return probe_file(output_path)
        log(f"gif too large at {try_fps}fps {try_width}px: {human_size(size)}, trying smaller...")

    log("warning: could not reach target GIF size")
    return probe_file(output_path)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Convert video to GIF")
    parser.add_argument("file", help="Input video file")
    parser.add_argument("-o", "--output", help="Output GIF path")
    parser.add_argument("--fps", type=int, default=15, help="Frames per second (default: 15)")
    parser.add_argument("--width", type=int, default=480, help="Output width (default: 480)")
    parser.add_argument("--max-bytes", type=int, help="Target max file size")
    parser.add_argument("--preset", help="Use a grab preset for max size")
    parser.add_argument("--start", type=float, help="Start time in seconds")
    parser.add_argument("--duration", type=float, help="Duration in seconds")
    args = parser.parse_args()

    max_bytes = args.max_bytes
    if args.preset:
        from grab.presets import resolve_preset
        max_bytes = resolve_preset(args.preset).max_bytes

    result = to_gif(
        input_path=args.file,
        output_path=args.output,
        fps=args.fps,
        width=args.width,
        max_bytes=max_bytes,
        start=args.start,
        duration=args.duration,
    )
    print(result.to_json())


if __name__ == "__main__":
    main()
