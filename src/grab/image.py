"""Image download, resizing, optimization, and format conversion.

Uses ImageMagick (magick CLI) for local processing and httpx for downloads.

Run directly: grab image photo.png --max-bytes 10485760
              grab image photo.webp --convert png
              grab image https://example.com/photo.webp --convert jpg
              grab image photo.jpg --resize 1920x1080
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx

from grab import MediaInfo, log, vlog
from grab.util import header_filename, human_size, sanitize_filename

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".avif", ".bmp", ".tiff", ".svg"}

# Formats that cannot hold animation; converting an animated input to one of
# these takes the first frame only (otherwise magick writes out-0.jpg, out-1.jpg, ...).
_STATIC_ONLY_FORMATS = {"jpg", "jpeg", "png", "bmp", "tiff", "heic"}

# Lossless formats: no quality knob, so they are only resized before giving
# up on the format.
_KEEP_FORMATS = {".png", ".bmp", ".tiff"}

# Map content-type values to file extensions for downloads with no path suffix.
_CT_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/heic": ".heic",
    "image/heif": ".heic",
    "image/avif": ".avif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "image/svg+xml": ".svg",
}

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def is_image(path: str | Path) -> bool:
    """Check if a file is an image based on extension."""
    return Path(path).suffix.lower() in IMAGE_EXTENSIONS


def image_info(path: str | Path) -> dict:
    """Get image dimensions, format, and frame count using ImageMagick identify.

    identify emits the format string once per frame, so the newline separator
    matters: without it an animated GIF's frames concatenate into one
    unparseable line. Frame count > 1 means the image is animated.
    """
    path = Path(path)
    result = subprocess.run(
        ["magick", "identify", "-format", "%w %h %m %B\\n", str(path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"identify failed: {result.stderr}")

    lines = result.stdout.strip().splitlines()
    parts = lines[0].split()
    return {
        "width": int(parts[0]),
        "height": int(parts[1]),
        "format": parts[2].lower(),
        "size_bytes": int(parts[3]),
        "frames": len(lines),
    }


def is_animated(path: str | Path) -> bool:
    """Check whether an image file holds more than one frame (gif/apng/webp)."""
    try:
        return image_info(path)["frames"] > 1
    except (RuntimeError, ValueError, IndexError):
        return False


def resize_image(
    input_path: str | Path,
    output_path: str | Path | None = None,
    max_width: int | None = None,
    max_height: int | None = None,
    max_bytes: int | None = None,
    convert_to: str | None = None,
) -> MediaInfo:
    """Resize and/or convert an image.

    Args:
        max_width: Maximum width (maintains aspect ratio)
        max_height: Maximum height (maintains aspect ratio)
        max_bytes: Target file size - iteratively reduces quality
        convert_to: Target format (png, jpg, webp)
    """
    input_path = Path(input_path)
    if not input_path.exists():
        raise FileNotFoundError(f"File not found: {input_path}")

    if output_path is None:
        suffix = f".{convert_to}" if convert_to else input_path.suffix
        output_path = input_path.with_stem(input_path.stem + "_opt").with_suffix(suffix)
    else:
        output_path = Path(output_path)

    # Converting an animated image to a static-only format: take frame 0,
    # otherwise magick writes one numbered file per frame.
    input_spec = str(input_path)
    target_format = (convert_to or output_path.suffix.lstrip(".")).lower()
    if target_format in _STATIC_ONLY_FORMATS and is_animated(input_path):
        vlog(f"animated input -> static {target_format}, using first frame")
        input_spec += "[0]"

    if max_bytes:
        output_path = _compress_to_size(input_spec, output_path, max_bytes, max_width, max_height,
                                        keep_format=bool(convert_to))
    else:
        cmd = ["magick", input_spec]
        if max_width or max_height:
            w = max_width or 999999
            h = max_height or 999999
            cmd += ["-resize", f"{w}x{h}>"]
        # Strip metadata for smaller files
        cmd += ["-strip", str(output_path)]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"magick failed: {result.stderr}")

    info = image_info(output_path)
    log(f"image: {info['width']}x{info['height']}, {human_size(info['size_bytes'])}")

    return MediaInfo(
        path=str(output_path.resolve()),
        size_bytes=info["size_bytes"],
        width=info["width"],
        height=info["height"],
        format=info["format"],
    )


def _compress_to_size(
    input_spec: str | Path,
    output_path: Path,
    max_bytes: int,
    max_width: int | None,
    max_height: int | None,
    keep_format: bool = False,
) -> Path:
    """Iteratively reduce quality to hit target file size.

    Returns the path actually written, which may differ from output_path:
    formats without quality control (png, gif, ...) are switched to webp when
    they do not fit as they are, unless keep_format is set.
    """
    suffix = output_path.suffix.lower()
    # Only JPEG and WebP support quality control
    supports_quality = suffix in (".jpg", ".jpeg", ".webp")

    if suffix in _KEEP_FORMATS:
        # A resize alone is often enough, and it keeps the format. Only an
        # explicit --convert insists on it when the image is still too big.
        for scale in (100, 75, 50, 25) if keep_format else (100,):
            cmd = ["magick", str(input_spec)]
            if max_width or max_height:
                cmd += ["-resize", f"{max_width or 999999}x{max_height or 999999}>"]
            if scale != 100:
                cmd += ["-resize", f"{scale}%"]
            cmd += ["-strip", str(output_path)]
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                raise RuntimeError(f"magick failed: {result.stderr}")
            if output_path.stat().st_size <= max_bytes:
                return output_path
        if keep_format:
            log("warning: could not reach target size")
            return output_path
        output_path.unlink()

    if not supports_quality:
        # Convert to webp for size optimization
        output_path = output_path.with_suffix(".webp")
        suffix = ".webp"

    for quality in range(90, 10, -5):
        cmd = ["magick", str(input_spec)]
        if max_width or max_height:
            w = max_width or 999999
            h = max_height or 999999
            cmd += ["-resize", f"{w}x{h}>"]
        cmd += ["-strip", "-quality", str(quality), str(output_path)]

        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"magick failed: {result.stderr}")

        size = output_path.stat().st_size
        if size <= max_bytes:
            log(f"image compressed at quality={quality}")
            return output_path

    # If we still can't fit, progressively scale down
    for scale in (75, 50, 25):
        cmd = ["magick", str(input_spec), "-resize", f"{scale}%",
               "-strip", "-quality", "20", str(output_path)]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"magick failed: {result.stderr}")
        if output_path.stat().st_size <= max_bytes:
            log(f"image compressed at {scale}% scale, quality=20")
            return output_path

    log("warning: could not reach target size")
    return output_path


def download_image(url: str, output_dir: Path) -> Path:
    """Download an image URL to output_dir. Returns the local path.

    Filename is taken from the URL path or Content-Disposition; extension
    falls back to the Content-Type if neither offers a hint.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    log("downloading image...")

    headers = {"User-Agent": _USER_AGENT, "Accept": "image/*,*/*;q=0.8"}
    with httpx.stream("GET", url, follow_redirects=True, timeout=60, headers=headers) as stream:
        stream.raise_for_status()

        ct = stream.headers.get("content-type", "").split(";")[0].strip().lower()
        ext_from_ct = _CT_TO_EXT.get(ct)

        # Filename from URL path
        url_path = unquote(urlparse(url).path)
        filename = Path(url_path).name if url_path else ""

        # Override with Content-Disposition if present
        filename = header_filename(stream.headers.get("content-disposition", "")) or filename

        if not filename or "." not in filename:
            stem = sanitize_filename(filename or Path(urlparse(url).path).stem or "image",
                                     fallback="image")
            filename = stem + (ext_from_ct or ".jpg")
        elif ext_from_ct and Path(filename).suffix.lower() != ext_from_ct:
            # URL ends in a misleading extension; trust Content-Type
            vlog(f"correcting extension {Path(filename).suffix} -> {ext_from_ct} from {ct}")
            filename = Path(filename).stem + ext_from_ct

        out_path = output_dir / filename
        with open(out_path, "wb") as f:
            f.writelines(stream.iter_bytes(chunk_size=65536))

    log(f"downloaded: {out_path.name} ({human_size(out_path.stat().st_size)})")
    return out_path


def process_image_url(
    url: str,
    output_dir: Path,
    convert_to: str | None = None,
    max_width: int | None = None,
    max_height: int | None = None,
    max_bytes: int | None = None,
) -> MediaInfo:
    """Download an image URL, optionally convert/resize/compress it.

    If no transformations are requested, or the file already satisfies every
    limit, it is returned as-is.
    """
    downloaded = download_image(url, output_dir)
    animated = is_animated(downloaded)

    needs_processing = bool(convert_to or max_width or max_height or max_bytes)
    info = image_info(downloaded) if not convert_to else None
    if info and needs_processing:
        needs_processing = bool(
            (max_width and info["width"] > max_width)
            or (max_height and info["height"] > max_height)
            or (max_bytes and downloaded.stat().st_size > max_bytes)
        )
        if not needs_processing:
            log("already within size limit, no compression needed")
    if info and not needs_processing:
        return MediaInfo(
            path=str(downloaded.resolve()),
            size_bytes=info["size_bytes"],
            width=info["width"],
            height=info["height"],
            format=info["format"],
            media_type="gif" if animated else "image",
        )

    # Animated GIFs stay GIFs: resize/compress via ffmpeg palette generation
    # instead of ImageMagick, whose quality loop would switch the format to webp.
    if animated and downloaded.suffix.lower() == ".gif" and not convert_to:
        from grab.gif import to_gif
        result = to_gif(
            input_path=downloaded,
            output_path=downloaded.with_stem(downloaded.stem + "_opt"),
            width=max_width or 480,
            max_bytes=max_bytes,
        )
        result.media_type = "gif"
        return result

    # Convert/resize/compress in place (write to a target with the new suffix
    # if we are converting, else into a temporary then move over).
    if convert_to:
        target = downloaded.with_suffix(f".{convert_to.lstrip('.')}")
    else:
        target = downloaded
    result = resize_image(
        input_path=downloaded,
        output_path=target if convert_to else None,
        max_width=max_width,
        max_height=max_height,
        max_bytes=max_bytes,
        convert_to=convert_to,
    )
    # If converted to a new format, drop the original download.
    if convert_to and downloaded.exists() and Path(result.path) != downloaded:
        downloaded.unlink(missing_ok=True)
    # Animation survives unless the output format is static-only (jpg/png/...).
    out_format = Path(result.path).suffix.lstrip(".").lower()
    result.media_type = "gif" if animated and out_format not in _STATIC_ONLY_FORMATS else "image"
    return result


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Download, resize, and optimize images")
    parser.add_argument("input", help="Input image file or URL")
    parser.add_argument("-o", "--output", help="Output file path (local files only)")
    parser.add_argument("-d", "--dir", help="Output directory (URLs)", default=".")
    parser.add_argument("--resize", help="Max dimensions WxH (e.g. 1920x1080)")
    parser.add_argument("--max-bytes", type=int, help="Target max file size in bytes")
    parser.add_argument("--preset", help="Use a grab preset for max size")
    parser.add_argument("--convert", help="Convert to format (png, jpg, jpeg, webp)")
    args = parser.parse_args()

    max_w = max_h = None
    if args.resize:
        parts = args.resize.lower().split("x")
        max_w, max_h = int(parts[0]), int(parts[1])

    max_bytes = args.max_bytes
    if args.preset:
        from grab.presets import resolve_preset
        max_bytes = resolve_preset(args.preset).max_bytes

    is_url = args.input.startswith(("http://", "https://"))
    if is_url:
        result = process_image_url(
            url=args.input,
            output_dir=Path(args.dir),
            convert_to=args.convert,
            max_width=max_w,
            max_height=max_h,
            max_bytes=max_bytes,
        )
    else:
        result = resize_image(
            input_path=args.input,
            output_path=args.output,
            max_width=max_w,
            max_height=max_h,
            max_bytes=max_bytes,
            convert_to=args.convert,
        )
    print(result.to_json())


if __name__ == "__main__":
    main()
