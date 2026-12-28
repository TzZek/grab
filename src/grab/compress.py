"""Compress media files to a target size using ffmpeg.

Run directly: python -m grab.compress <file> --target-bytes 10485760
              python -m grab.compress <file> --preset discord
Outputs JSON to stdout with the compressed file path and metadata.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from grab import MediaInfo, log
from grab.presets import Preset, resolve_preset
from grab.probe import probe
from grab.progress import run_ffmpeg
from grab.util import human_size, partial

# Below this a video stream is not worth having; the budget goes to audio.
_MIN_VIDEO_KBPS = 40
_MIN_AUDIO_KBPS = 32
_FLOOR_AUDIO_KBPS = 16

# x264 cannot reach very low bitrates at full size (it runs out of quantizer
# range and overshoots), so cap the smaller dimension: (below kbps, pixels).
_LOW_BITRATE_SIZES = ((100, 240), (250, 360), (500, 480))

AUDIO_CODECS = {".m4a": "aac", ".mp3": "libmp3lame", ".ogg": "libopus", ".opus": "libopus"}


def _plan_bitrates(total_kbps: float, audio_kbps: int, has_video: bool, has_audio: bool) -> tuple[int, int]:
    """Split a bitrate budget into (video, audio) kbps. 0 means no stream."""
    if not has_audio:
        return max(_MIN_VIDEO_KBPS, int(total_kbps)), 0
    if has_video:
        # Audio gives way first: at most a third of a tight budget.
        audio = min(audio_kbps, max(_MIN_AUDIO_KBPS, int(total_kbps / 3)))
        video = int(total_kbps - audio)
        if video >= _MIN_VIDEO_KBPS:
            return video, audio
    return 0, max(_FLOOR_AUDIO_KBPS, min(audio_kbps, int(total_kbps)))


def _audio_args(output_path: Path, kbps: int) -> list[str]:
    args = ["-c:a", AUDIO_CODECS.get(output_path.suffix.lower(), "aac"), "-b:a", f"{kbps}k"]
    if kbps < 48:
        args += ["-ac", "1", "-ar", "24000"]
    return args


def compress(
    input_path: str | Path,
    target_bytes: int | None = None,
    preset: Preset | None = None,
    output_path: str | Path | None = None,
) -> MediaInfo:
    """Compress a media file to fit within target size.

    Provide either target_bytes or a Preset. Uses two-pass x264 encoding
    to maximize quality within the size budget.
    """
    input_path = Path(input_path)
    if not input_path.exists():
        raise FileNotFoundError(f"File not found: {input_path}")

    if preset is not None:
        target_bytes = preset.max_bytes
        max_w = preset.max_width
        max_h = preset.max_height
        audio_kbps = preset.audio_bitrate_kbps
    else:
        if target_bytes is None:
            raise ValueError("Must provide either target_bytes or preset")
        max_w = 1920
        max_h = 1080
        audio_kbps = 128

    info = probe(input_path)

    # Already small enough?
    if info.size_bytes <= target_bytes:
        log(f"file already within target ({human_size(info.size_bytes)} <= {human_size(target_bytes)})")
        if output_path:
            import shutil
            output_path = Path(output_path)
            shutil.copy2(input_path, output_path)
            return probe(output_path)
        return info

    if output_path is None:
        output_path = input_path.with_stem(input_path.stem + "_compressed").with_suffix(".mp4")
    else:
        output_path = Path(output_path)

    duration = info.duration_seconds
    if not duration or duration <= 0:
        raise ValueError("Cannot compress: unable to determine duration")

    if (info.height or 0) > (info.width or 0):
        max_w, max_h = max_h, max_w  # the limits are for a video lying on its side

    has_video = info.media_type != "audio" and info.codec is not None
    has_audio = info.audio_codec is not None

    # Total budget in kbps, less 10% for container overhead and VBR variance.
    total_kbps = target_bytes * 8 * 0.90 / duration / 1000

    # Encoders treat the bitrate as a request. Check the result and tighten
    # the budget by however much it overshot.
    for attempt in range(3):
        video_kbps, out_audio_kbps = _plan_bitrates(total_kbps, audio_kbps, has_video, has_audio)
        if video_kbps:
            log(f"compressing: {video_kbps}k video, {out_audio_kbps}k audio, {duration:.0f}s")
            _encode_video(input_path, output_path, video_kbps, out_audio_kbps, max_w, max_h, duration)
        else:
            if has_video and attempt == 0:
                log(f"warning: {human_size(target_bytes)} is too small for {duration / 60:.0f} minutes of video, "
                    "keeping audio only")
            log(f"compressing: {out_audio_kbps}k audio, {duration:.0f}s")
            with partial(output_path) as part:
                run_ffmpeg(["-i", str(input_path), "-map", "0:a:0", "-vn",
                            *_audio_args(output_path, out_audio_kbps), str(part)], "compressing", duration)
        size = output_path.stat().st_size
        if size <= target_bytes:
            break
        log(f"result is {human_size(size)}, over the {human_size(target_bytes)} target")
        total_kbps *= target_bytes / size * 0.95

    result = probe(output_path)
    if result.size_bytes > target_bytes:
        log(f"warning: could not reach the target size: {human_size(result.size_bytes)} "
            f"(target: {human_size(target_bytes)})")
    else:
        log(f"compressed: {human_size(result.size_bytes)} (target: {human_size(target_bytes)})")
    return result


def _encode_video(input_path: Path, output_path: Path, video_kbps: int, audio_kbps: int,
                  max_w: int, max_h: int, duration: float) -> None:
    """Two-pass x264 encode at the given bitrates."""
    scale_filter = (
        f"scale='min({max_w},iw)':'min({max_h},ih)'"
        f":force_original_aspect_ratio=decrease"
        f":force_divisible_by=2"
    )
    cap = next((px for limit, px in _LOW_BITRATE_SIZES if video_kbps < limit), None)
    if cap:
        # -2 keeps the aspect ratio for whichever side is longer.
        scale_filter += (f",scale='if(gt(iw,ih),-2,min({cap},iw))'"
                         f":'if(gt(iw,ih),min({cap},ih),-2)'")

    # The pass logs go in a private folder: in the working directory they
    # collide between concurrent runs and need the directory to be writable.
    with tempfile.TemporaryDirectory(prefix="grab_x264_") as tmp:
        common = [
            "-i", str(input_path),
            "-c:v", "libx264",
            "-b:v", f"{video_kbps}k",
            "-preset", "medium",
            "-pix_fmt", "yuv420p",
            "-vf", scale_filter,
            "-passlogfile", str(Path(tmp) / "pass"),
        ]
        run_ffmpeg([*common, "-pass", "1", "-an", "-f", "null", os.devnull], "compressing 1/2", duration)
        audio = _audio_args(output_path, audio_kbps) if audio_kbps else ["-an"]
        with partial(output_path) as part:
            run_ffmpeg([*common, "-pass", "2", *audio, str(part)], "compressing 2/2", duration)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Compress media to target size")
    parser.add_argument("file", help="Input media file")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--target-bytes", type=int, help="Target size in bytes")
    group.add_argument("--preset", help="Preset name or size in MB")
    parser.add_argument("-o", "--output", help="Output file path")
    args = parser.parse_args()

    preset = resolve_preset(args.preset) if args.preset else None

    result = compress(
        input_path=args.file,
        target_bytes=args.target_bytes,
        preset=preset,
        output_path=args.output,
    )
    print(result.to_json())


if __name__ == "__main__":
    main()
