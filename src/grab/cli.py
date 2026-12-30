"""Main CLI entry point for grab.

Orchestrates smart URL routing → download → process → summarize → obsidian.
Run: grab <url> [options]
     grab config show|set|get
     grab gif <file> [options]
     grab transcribe <file> [options]
     grab summarize <file> [options]

Outputs JSON to stdout with final file metadata.
All progress/status goes to stderr.
"""

# PYTHON_ARGCOMPLETE_OK

from __future__ import annotations

import argparse
import shutil
import signal
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import grab
from grab import dim, history, log, log_file, omarchy, vertical
from grab.clip import ClipRange, cut, parse_range, write_sidecar
from grab.compress import compress
from grab.config import load as load_config
from grab.config import output_subdir
from grab.download import download, normalize_quality
from grab.gif import to_gif
from grab.image import is_image, resize_image
from grab.naming import deduplicate, generate_filename
from grab.playlist import parse_items
from grab.post import Post, PostError, post_id
from grab.presets import MB, PRESETS, resolve_preset
from grab.probe import probe
from grab.util import add_folder_paths, copy_file, sanitize_filename, temp_dir

THEMES = ("light", "dark", omarchy.NAME)


def get_output_dir(cli_dir: str | None, config: dict, subfolder: str | None = None) -> Path:
    """Resolve the output directory for this run.

    With organize_by_type on (default), each content kind goes into its own
    subfolder of output_dir so a busy content dir stays tidy. An explicit
    -d/--dir always wins and skips the subfolder.
    """
    if cli_dir:
        d = Path(cli_dir)
    else:
        d = output_subdir(config, subfolder)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _story_session_name(url: str) -> str:
    """Per-session subfolder name for an Instagram stories/highlights URL.

    Stories and highlights resolve to multiple files; grouping each download
    keeps them addressable as a unit instead of mixed in with everything else.
    """
    from datetime import datetime
    from urllib.parse import urlparse
    parts = [p for p in urlparse(url).path.strip("/").split("/") if p]
    if len(parts) >= 3 and parts[0] == "stories" and parts[1] == "highlights":
        stem = f"ig_highlight_{parts[2]}"
    elif len(parts) >= 2 and parts[0] == "stories":
        stem = f"ig_{parts[1]}"
    else:
        stem = "ig_stories"
    return f"{stem}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


_EXAMPLES = """\
Examples:
  grab                                  open the interactive UI (also: grab ui)
  grab <url>                            download, auto-detect content type
  grab <url> --vault                    full pipeline + Obsidian note
  grab <url> --vault --archive --pdf    also preserve to archive.today + PDF
  grab <url> --convert jpg              download an image and convert format
  grab <url> -p discord                 compress for Discord (10 MB target)
  grab <url> -p 25MB                    compress to any size cap (8, 25MB, 500KB, ...)
  grab presets                          list all size targets
  grab <url> -a                         audio only
  grab <url> --gif --gif-fps 10         download then convert to GIF
  grab clip <url> 12:30-13:45           only that part (also: --clip 12:30-13:45)
  grab clip video.mp4 0:10-0:40 --captions -p discord
  grab --batch urls.txt -p discord      batch download from a file
  grab <url> <url> <url>                several links, one after the other
  grab <url> --vertical                 make it fit Shorts, TikTok and Reels (9:16)
  grab <web page> --video               the video on a page that is mainly text
  grab <x post> --post                  a picture of a post on X, with its photos
  grab <x post> --post-gif              also a GIF in which the post's video plays
  grab <x post> --hide-name --hide-stats   only its text and photos
  grab <playlist> --items 1-3,7         some videos of a playlist (or: --items all)

Subcommands (each runs standalone, see --help for each):
  grab article <url>      grab podcast <url>      grab pdf <url>
  grab image <file/url>   grab archive submit <url>
  grab transcribe <file>  grab summarize <file>
  grab gif <file>         grab cobalt status      grab presets
  grab post <url>         what a post on X says, with its full links
  grab doctor             check that this machine has everything the config needs

Profiles (~/.config/grab/config.toml [profiles.NAME] sections):
  grab <url> --profile research         apply your saved profile

Common config:
  grab config show                      list all settings
  grab config set obsidian_vault ~/vault
  grab config set archive_articles true
  grab config set pdf_articles true

Environment:
  NO_COLOR=1      disable colored output    FORCE_COLOR=1   force colored output
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="grab",
        description="Download and compress media for target platforms",
        epilog=_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("urls", nargs="*", metavar="url", help="URL to download (several are done one after the other)")
    preset_arg = p.add_argument(
        "-p", "--preset", metavar="PRESET|SIZE",
        help="Size target: "
             + ", ".join(f"{name} ({preset.max_bytes // MB}MB)" for name, preset in PRESETS.items())
             + ", or a size like 8, 25MB, 500KB")
    # Tab completion for preset names when argcomplete is active (inert otherwise)
    preset_arg.completer = lambda **_: list(PRESETS)
    p.add_argument("-q", "--quality", help="Video quality: max, 2160, 1440, 1080, 720, 480, 360")
    p.add_argument("-a", "--audio-only", action="store_true", help="Download audio only")
    p.add_argument("-o", "--output", help="Output file path")
    p.add_argument("-d", "--dir", help="Output directory (overrides config)")
    p.add_argument("-k", "--keep", action="store_true", help="Keep original after compression")
    p.add_argument("--cobalt", help="Cobalt API URL (overrides config)")
    p.add_argument("--no-compress", action="store_true", help="Skip compression")
    p.add_argument("--gif", action="store_true", help="Convert output to GIF")
    p.add_argument("--gif-fps", type=int, default=15, help="GIF fps (default: 15)")
    p.add_argument("--gif-width", type=int, default=480, help="GIF width (default: 480)")
    p.add_argument("--clip", metavar="START-END",
                   help="Get only part of a video or audio, e.g. 12:30-13:45, 90-120, 1:02:03- (to the end)")
    p.add_argument("--captions", action="store_true",
                   help="Transcribe the speech and burn it into the video as captions")
    p.add_argument("--vertical", action="store_true",
                   help="Make the video vertical (9:16) for Shorts, TikTok and Reels, with a blurred background")
    p.add_argument("--vertical-crop", action="store_true",
                   help="Make it vertical by cutting off the sides instead")
    p.add_argument("--video", action="store_true",
                   help="Get the video on a web page that is mainly text, like a news story")
    p.add_argument("--items", metavar="LIST",
                   help="Which videos of a playlist, channel or album to get: all, or numbers like 1-3,7")
    p.add_argument("--post", action="store_true",
                   help="Save a picture of a post on X, with its photos or a still of its video")
    p.add_argument("--post-gif", action="store_true",
                   help="Also save the post as a GIF in which its video plays (with --clip: that part of it)")
    p.add_argument("--post-gif-seconds", type=float, default=3, metavar="N",
                   help="Length of that GIF (default: 3)")
    p.add_argument("--full-links", action="store_true",
                   help="Write out the links in the picture of a post, where X cuts them off")
    p.add_argument("--hide-name", action="store_true",
                   help="Leave the name, @name and profile picture out of the picture of a post")
    p.add_argument("--hide-stats", action="store_true",
                   help="Leave out the likes, reposts, views and date")
    p.add_argument("--post-theme", choices=THEMES, help="Look of the picture; omarchy takes the colors of your current Omarchy theme (default: light)")
    p.add_argument("--post-media", action="store_true", help="With --post, also save the video or photos themselves")
    p.add_argument("--again", action="store_true", help="Download even if an earlier run already saved the same thing")
    p.add_argument("--json", action="store_true", help="Output JSON only (no human summary)")
    p.add_argument("--batch", metavar="FILE", help="Read URLs from file (one per line, - for stdin)")
    p.add_argument("--transcribe", action="store_true", help="Transcribe audio/video to text")
    p.add_argument("--transcribe-backend", help="Transcription backend")
    p.add_argument("--transcribe-model", help="Transcription model name")
    p.add_argument("--summarize", action="store_true", help="Summarize content (implies --transcribe for media)")
    p.add_argument("--summarize-backend", help="Summarization backend")
    p.add_argument("--summarize-model", help="Summarization model name")
    p.add_argument("--language", default="", help="Language code for transcription (e.g. en, ja)")
    p.add_argument("--vault", action="store_true", help="Save summary as Obsidian note (implies --summarize)")
    p.add_argument("--archive", action=argparse.BooleanOptionalAction, default=None,
                   help="Submit articles to archive.today (overrides archive_articles config)")
    p.add_argument("--pdf", action=argparse.BooleanOptionalAction, default=None,
                   help="Save PDF snapshot of articles via headless Chromium (overrides pdf_articles config)")
    p.add_argument("--convert", choices=("jpg", "jpeg", "png", "webp"),
                   help="Convert downloaded images to this format")
    p.add_argument("--no-color", action="store_true",
                   help="Disable colored output (also honors NO_COLOR env var)")
    p.add_argument("--profile", help="Apply a saved profile from ~/.config/grab/config.toml [profiles.NAME]")
    p.add_argument("-v", "--verbose", action="store_true", help="Verbose output (debug logging to stderr)")
    return p


# Map profile keys (TOML field names) to argparse dest names. Allows users to
# write `archive = true` in their profile and have it set args.archive.
_PROFILE_DEST_MAP = {
    "vault": "vault",
    "archive": "archive",
    "pdf": "pdf",
    "summarize": "summarize",
    "transcribe": "transcribe",
    "preset": "preset",
    "quality": "quality",
    "convert": "convert",
    "audio_only": "audio_only",
    "audio-only": "audio_only",
    "no_compress": "no_compress",
    "no-compress": "no_compress",
    "gif": "gif",
    "gif_fps": "gif_fps",
    "gif-fps": "gif_fps",
    "gif_width": "gif_width",
    "gif-width": "gif_width",
    "json": "json",
    "keep": "keep",
    "language": "language",
    "transcribe_backend": "transcribe_backend",
    "transcribe_model": "transcribe_model",
    "summarize_backend": "summarize_backend",
    "summarize_model": "summarize_model",
}


def _user_set_dests(parser: argparse.ArgumentParser, argv: list[str]) -> set[str]:
    """Return the set of argparse dest names whose flags appear in argv.

    Used to distinguish between "default value" and "user explicitly passed
    this flag" so profiles never override explicit CLI input. argparse does
    the reading, with every default suppressed, so attached values (-p8) and
    abbreviated flags (--qual 720) are recognized too. Uses up the parser.
    """
    for action in parser._actions:
        action.default = argparse.SUPPRESS
    return set(vars(parser.parse_intermixed_args(argv)))


def _apply_profile(args: argparse.Namespace, profile: dict, user_set: set[str]) -> None:
    """Apply profile values to args. Never overrides flags the user set on CLI.

    Profile values are additive: they fill in gaps for flags the user did
    not explicitly pass. Detection of "user-set" relies on sys.argv parsing
    via _user_set_dests rather than guessing from the value.
    """
    for key, value in profile.items():
        dest = _PROFILE_DEST_MAP.get(key, key.replace("-", "_"))
        if not hasattr(args, dest):
            log(f"warning: profile key '{key}' is not a known flag, skipping")
            continue
        if dest in user_set:
            continue  # user explicitly passed the flag, profile must not override
        setattr(args, dest, value)


def _is_truthy(value) -> bool:
    """Coerce a config string ('true'/'1'/'yes'/'on') or bool into bool."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def make_output_path(url: str, downloaded_path: Path, out_dir: Path, config: dict,
                     ext: str | None = None, username: str | None = None, stem_suffix: str = "") -> Path:
    template = config.get("filename_template", "{source}_{username}_{title}_{date}")
    suffix = ext or downloaded_path.suffix
    name = generate_filename(url, title=downloaded_path.stem, template=template, ext=suffix, username=username)
    # The suffix goes on first: checking the name without it would miss a
    # numbered file from an earlier carousel and overwrite it.
    path = out_dir / name
    return deduplicate(path.with_name(f"{path.stem}{stem_suffix}{path.suffix}"))


def process_media(info, url: str, downloaded_path: Path, out_dir: Path, args: argparse.Namespace, config: dict,
                  username: str | None = None, output: Path | None = None, stem_suffix: str = "") -> Path | None:
    """Compress to the preset if one applies. Returns None when nothing was written.

    url is passed separately because a run can have several.
    """
    def target(ext: str) -> Path:
        return output or make_output_path(url, downloaded_path, out_dir, config, ext=ext,
                                          username=username, stem_suffix=stem_suffix)

    preset_name = args.preset or config.get("default_preset") or None
    if not preset_name or args.no_compress:
        return None
    preset = resolve_preset(preset_name)
    if info.size_bytes <= preset.max_bytes:
        log("already within size limit, no compression needed")
        return None
    # Animated GIFs compress via ffmpeg palette generation and stay GIFs;
    # the image path would silently convert them to webp. Other animated
    # formats (webp/apng) fall through to ImageMagick, which keeps their
    # animation; ffmpeg cannot decode animated webp on every build.
    if info.media_type == "gif" and downloaded_path.suffix.lower() == ".gif":
        return Path(to_gif(input_path=downloaded_path, output_path=target(".gif"),
                           max_bytes=preset.max_bytes, width=preset.max_width).path)
    if is_image(downloaded_path):
        return Path(resize_image(input_path=downloaded_path, output_path=target(downloaded_path.suffix),
                                 max_bytes=preset.max_bytes,
                                 max_width=preset.max_width, max_height=preset.max_height).path)
    ext = ".mp4"
    if info.media_type == "audio":
        # Audio stays audio; formats compress() cannot encode become m4a.
        ext = downloaded_path.suffix.lower()
        ext = ext if ext in (".mp3", ".m4a", ".ogg", ".opus") else ".m4a"
    return Path(compress(input_path=downloaded_path, preset=preset, output_path=target(ext)).path)


def _retitle(note_meta: dict, summary: str, args: argparse.Namespace, config: dict,
             media_path: Path | None, kind: str, dest_dir: Path | None = None) -> None:
    """Swap the source's title for a descriptive one generated from the summary.

    The original is kept in note_meta["original_title"] so the note can record
    it and alias it. Leaves note_meta untouched when generation fails. A note
    that already exists for this source keeps its current title, so re-grabs
    are stable and hand-corrected titles survive.
    """
    from grab.obsidian import existing_retitle, load_video_metadata
    from grab.summarize import generate_title, model_settings

    # The title may only exist in the yt-dlp sidecar at this point.
    original = note_meta.get("title") or (load_video_metadata(media_path).get("title") if media_path else "") or ""
    url = note_meta.get("webpage_url") or note_meta.get("original_url") or note_meta.get("source") or ""
    kept = existing_retitle(dest_dir, url) if dest_dir else ""
    new_title = kept or generate_title(
        summary=summary, original_title=original,
        **model_settings(config, args.summarize_backend, args.summarize_model),
        meta=note_meta, kind=kind,
        max_chars=int(config.get("note_title_max", "60") or 60),
    )
    if not new_title or new_title == original:
        return
    if not args.json:
        log(f"retitled: {original!r} -> {new_title!r}")
    note_meta["title"] = new_title
    if original:
        note_meta["original_title"] = original


def _summarize_to_vault(text: str, url: str, args: argparse.Namespace, config: dict,
                        content_type: str, folder_key: str, default_folder: str,
                        output_path: Path, meta: dict | None = None,
                        media_path: Path | None = None, segments: list[dict] | None = None) -> None:
    """Shared summarize → obsidian pipeline for all content types."""
    from grab import speakers
    from grab.summarize import get_default_prompt, model_settings
    from grab.summarize import summarize as run_summarize

    prompt_type = {"pdf-note": "document", "article-note": "article",
                   "podcast-note": "podcast", "video-note": "video"}.get(content_type, "video")
    prompt = config.get("summarize_prompt") or get_default_prompt(prompt_type, bool(speakers.people(segments)))
    do_auto_tags = _is_truthy(config.get("auto_tags", "true"))
    taxonomy = config.get("auto_tags_taxonomy", "")
    s_info = run_summarize(
        text=text, prompt=prompt, output_path=output_path,
        **model_settings(config, args.summarize_backend, args.summarize_model),
        taxonomy=taxonomy, auto_tags=do_auto_tags,
        meta=meta,
        num_ctx=_num_ctx(config),
        tags_backend=config.get("tags_backend", "llm"),
        tags_api_base=config.get("tags_api_base", ""),
        tags_model=config.get("tags_model", ""),
        tags_api_key=config.get("tags_api_key", ""),
        tags_threshold=float(config.get("tags_threshold", "0.5") or 0.5),
    )
    if not args.json:
        log(f"summary: {s_info.path}")

    vault_path = config.get("obsidian_vault", "")
    if args.vault or vault_path:
        if not vault_path:
            raise ValueError("no obsidian_vault configured. Run: grab config set obsidian_vault /path/to/vault")
        from grab.obsidian import print_link, write_note
        vault = Path(vault_path)
        note_meta = dict(meta or {})
        note_meta.setdefault("source", url)
        if (content_type in ("video-note", "podcast-note")
                and _is_truthy(config.get("retitle_videos", "false"))):
            _retitle(note_meta, s_info.summary, args, config, media_path, prompt_type,
                     dest_dir=vault / config.get(folder_key, default_folder))
        note_path = write_note(
            summary=s_info.summary, vault_path=vault,
            folder=config.get(folder_key, default_folder),
            media_path=media_path, meta=note_meta,
            transcript=text, content_type=content_type,
            auto_tags=s_info.tags,
            prefix=config.get("note_summary_prefix", "SUM"),
            transcript_prefix=config.get("note_transcript_prefix", "TRAN"),
            title_max=int(config.get("note_title_max", "60") or 60),
            transcript_folder=config.get("obsidian_transcript_folder", ""),
            segments=segments if _is_truthy(config.get("transcript_timestamps", "true")) else None,
        )
        if not args.json:
            print_link(vault, note_path)


def _num_ctx(config: dict) -> int:
    return int(config.get("summarize_num_ctx", "32768") or 32768)


def _transcribe(path: Path, url: str, args: argparse.Namespace, config: dict, meta: dict, try_subs: bool):
    """Transcribe a file with the configured backend, writing .srt and .json beside it."""
    from grab.transcribe import metadata_prompt, transcribe
    return transcribe(
        input_path=path, url=url,
        backend=args.transcribe_backend or config.get("transcribe_backend", "faster-whisper"),
        model=args.transcribe_model or config.get("transcribe_model", "base"),
        language=args.language or config.get("transcribe_language", ""),
        output_dir=path.parent,
        initial_prompt=metadata_prompt(meta),
        try_subs_first=try_subs,
    )


def _run_transcribe_summarize(final_path: Path, url: str, args: argparse.Namespace, config: dict,
                              content_type: str = "video-note", folder_key: str = "obsidian_folder",
                              default_folder: str = "reference/videos", extra_meta: dict | None = None,
                              transcript=None, reused: bool = False) -> None:
    """Run the transcribe → summarize → obsidian pipeline for media.

    transcript: a TranscriptInfo made earlier in the run, to save doing it twice.
    reused: the file is from an earlier run, and so is any transcript next to it.
    """
    do_summarize = args.summarize or args.vault
    do_transcribe = args.transcribe or do_summarize
    if not do_transcribe:
        return

    from grab.obsidian import load_video_metadata
    meta = load_video_metadata(final_path)
    meta["source"] = url
    meta.update(extra_meta or {})
    earlier = _earlier_transcript(final_path, args) if reused and not transcript else None
    if earlier:
        t_info = earlier
    elif transcript:
        t_info = transcript
        for attr, ext in (("srt_path", ".srt"), ("json_path", ".transcript.json")):
            saved = final_path.with_suffix(ext)
            shutil.copy2(getattr(t_info, attr), saved)
            setattr(t_info, attr, str(saved))
    else:
        # Podcast pages and feeds have no subtitles to look for, and a clip's
        # source has them for the whole video.
        t_info = _transcribe(final_path, url, args, config, meta,
                             try_subs=content_type != "podcast-note" and not meta.get("clip"))
    if not args.json:
        log(f"transcript: {len(t_info.text)} chars via {t_info.source}")

    from grab import speakers
    if _is_truthy(config.get("speaker_names", "true")):
        from grab.summarize import model_settings
        # The same context size as for the summary, so Ollama loads the model only once.
        model = {**model_settings(config, args.summarize_backend, args.summarize_model), "num_ctx": _num_ctx(config)}
        speakers.add(t_info, final_path, meta, model if do_summarize or speakers.is_private(model) else None)

    if do_summarize:
        named = speakers.people(t_info.segments)
        _summarize_to_vault(
            text=speakers.spoken(t_info.segments) if named else t_info.text, url=url, args=args, config=config,
            content_type=content_type, folder_key=folder_key,
            default_folder=default_folder, output_path=final_path.with_suffix(".summary.md"),
            media_path=final_path, meta=meta, segments=t_info.segments,
        )


def _earlier_transcript(path: Path, args: argparse.Namespace):
    """The transcript saved with a file, unless this run asks for a different one."""
    from grab.transcribe import load_transcript
    if args.again or args.transcribe_backend or args.transcribe_model:
        return None
    found = load_transcript(path)
    return found if found and (not args.language or args.language == found.language) else None


@contextmanager
def _saved(info, path: str | Path | None, args: argparse.Namespace, label: str = "saved",
           resumes: bool = True) -> Iterator[None]:
    """Do more with a finished file, then report it. When that fails the file
    is still there, and this makes sure the user knows."""
    report = path and not args.json
    if report and (args.transcribe or args.summarize or args.vault):
        log_file(label, path)  # already now, because the rest can take a while
    try:
        yield
    except Exception:
        print(info.to_json())
        if report:
            log("the file above was saved, only the steps after it failed."
                + (" Running the same command again continues from there" if resumes else ""))
        raise
    print(info.to_json())
    if report:
        log_file(label, path)


def run_pdf(url: str, args: argparse.Namespace, config: dict) -> None:
    """Pipeline for PDF URLs: download → extract text → summarize → obsidian."""
    from grab.pdf import process_pdf

    out_dir = get_output_dir(args.dir, config, "documents")
    pdf_info = process_pdf(url, out_dir)
    final_path = Path(pdf_info.path)

    with _saved(pdf_info, final_path, args):
        if args.summarize or args.vault:
            meta = pdf_info.metadata or {}
            meta["source"] = url
            _summarize_to_vault(
                text=pdf_info.text, url=url, args=args, config=config,
                content_type="pdf-note", folder_key="obsidian_pdf_folder",
                default_folder="reference/documents", output_path=final_path.with_suffix(".summary.md"),
                meta=meta, media_path=final_path,
            )


def run_image(url: str, args: argparse.Namespace, config: dict) -> None:
    """Pipeline for direct image URLs: download → optional convert/resize."""
    from grab.image import process_image_url

    out_dir = get_output_dir(args.dir, config, "images")

    # If a preset is set we honor its size cap as max_bytes; if a quality
    # preset is missing we still pass through the convert flag if provided.
    preset_name = args.preset or config.get("default_preset") or None
    max_bytes = None
    max_w = max_h = None
    if preset_name and not args.no_compress:
        from grab.presets import resolve_preset
        preset = resolve_preset(preset_name)
        max_bytes = preset.max_bytes
        max_w = preset.max_width
        max_h = preset.max_height

    info = process_image_url(
        url=url,
        output_dir=out_dir,
        convert_to=args.convert,
        max_width=max_w,
        max_height=max_h,
        max_bytes=max_bytes,
    )

    print(info.to_json())
    if not args.json:
        log_file("saved", info.path)


def run_article(url: str, args: argparse.Namespace, config: dict, min_chars: int = 0) -> None:
    """Pipeline for articles: fetch → extract → archive/pdf → summarize → obsidian."""
    from grab.article import process_article

    out_dir = get_output_dir(args.dir, config, "articles")
    cookies = config.get("cookies_from_browser", "")
    article_info = process_article(url, out_dir, cookies_from_browser=cookies, min_chars=min_chars)

    # Optional preservation: archive.today submission and PDF snapshot.
    # CLI flags override config; config defaults to off.
    do_archive = args.archive if args.archive is not None else _is_truthy(config.get("archive_articles", "false"))
    do_pdf = args.pdf if args.pdf is not None else _is_truthy(config.get("pdf_articles", "false"))

    if do_archive:
        from grab.archive import submit_to_archive
        archive_url = submit_to_archive(url)
        if archive_url:
            article_info.archive_url = archive_url

    if do_pdf and article_info.path:
        from grab.archive import save_pdf
        pdf_target = Path(article_info.path).with_suffix(".pdf")
        saved = save_pdf(url, pdf_target)
        if saved:
            article_info.pdf_path = str(saved)

    if not args.json:
        log(f"extracted: {article_info.title or url}")
    with _saved(article_info, article_info.path, args):
        if args.summarize or args.vault:
            meta = {
                "title": article_info.title, "author": article_info.author,
                "date": article_info.date, "sitename": article_info.sitename,
                "source": url,
            }
            if article_info.archive_url:
                meta["archive_url"] = article_info.archive_url
            if article_info.pdf_path:
                meta["pdf_path"] = article_info.pdf_path
            output_path = Path(article_info.path).with_suffix(".summary.md") if article_info.path else None
            _summarize_to_vault(
                text=article_info.text, url=url, args=args, config=config,
                content_type="article-note", folder_key="obsidian_article_folder",
                default_folder="reference/articles", output_path=output_path,
                meta=meta,
            )


def run_podcast(url: str, args: argparse.Namespace, config: dict) -> None:
    """Pipeline for podcasts: resolve → download audio → transcribe → summarize."""
    from grab.podcast import process_podcast

    out_dir = get_output_dir(args.dir, config, "podcasts")
    pod_info = process_podcast(url, out_dir)

    if not args.json:
        log(f"podcast: {pod_info.title or url}")
    with _saved(pod_info, pod_info.path, args):
        if pod_info.path and (args.transcribe or args.summarize or args.vault):
            audio_path = Path(pod_info.path)
            meta = {k: v for k, v in {
                "title": pod_info.title, "show": pod_info.show, "date": pod_info.date,
                "duration": pod_info.duration, "description": pod_info.description,
            }.items() if v}
            # The episode, not the feed: notes are matched by source, and a feed
            # URL would make each new episode replace the previous one's note.
            source = pod_info.episode_url or url
            meta["source"] = source
            _run_transcribe_summarize(audio_path, source, args, config, content_type="podcast-note",
                                      folder_key="obsidian_podcast_folder",
                                      default_folder="reference/podcasts", extra_meta=meta,
                                      reused=pod_info.reused)


def _run_gallery(items: list, url: str, out_dir: Path, args: argparse.Namespace, config: dict) -> list[Path]:
    """Handle gallery/carousel downloads (multiple images/videos)."""
    import json as json_mod
    # All items share the same uploader
    uploader = items[0].uploader if items else None
    results = []
    if args.output and len(items) > 1:
        log("warning: -o names a single file; ignoring it for a post with several items")
    output = Path(args.output) if args.output and len(items) == 1 else None
    for i, info in enumerate(items):
        downloaded_path = Path(info.path)
        suffix_num = f"_{i+1}" if len(items) > 1 else ""

        # Each item keeps its own type: photos are resized, videos and animated
        # gifs compressed, and anything already small enough is just copied.
        final_path = process_media(info, url, downloaded_path, out_dir, args, config,
                                   username=uploader, output=output, stem_suffix=suffix_num)
        if final_path is None:
            final_path = output or make_output_path(url, downloaded_path, out_dir, config,
                                                    username=uploader, stem_suffix=suffix_num)
            copy_file(downloaded_path, final_path)

        results.append(final_path)
        if not args.json:
            log_file("saved", final_path)

    print(json_mod.dumps([probe(path).to_dict() for path in results], indent=2))
    return results


def run_single(url: str, args: argparse.Namespace, config: dict) -> None:
    from grab.detect import ARTICLE, IMAGE, MEDIA, PDF, PODCAST, detect, detect_from_url, knows_video

    clip = parse_range(args.clip) if args.clip else None
    if clip or args.captions or _vertical_style(args):
        local = Path(url).expanduser()
        if local.is_file():
            return run_local(local, clip, args, config)

    content_type = MEDIA if args.video else detect(url)
    log(f"detected: {content_type}")
    post = None
    if _wants_post(args):
        if not post_id(url):
            raise ValueError("--post works on links to a post on X, like https://x.com/name/status/123")
        post = run_post(url, args, config)
        if not _wants_media_of_post(args):
            return
        if not post.media:
            log("this post has no video or photos to save besides the picture")
            return
        args = argparse.Namespace(**{**vars(args), "output": None})
    elif post_id(url):
        post = _look_up(url, config)
        if post and _is_only_text(post):
            log("this post has no video or photos, saving a picture of it")
            run_post(url, args, config, post)
            return
    if args.items:
        if content_type != MEDIA:
            raise ValueError(f"--items works on playlists, channels and albums, and this is a {content_type} link")
        return run_playlist(url, args, config)
    if content_type != MEDIA:
        if clip:
            raise ValueError(f"--clip works on video and audio links, and this is a {content_type} link")
        for flag, given in (("--captions", args.captions), ("--vertical", _vertical_style(args))):
            if given:
                log(f"warning: {flag} only applies to videos, ignoring it")

    if content_type == PDF:
        return run_pdf(url, args, config)
    if content_type == IMAGE:
        return run_image(url, args, config)
    if content_type == ARTICLE:
        run_article(url, args, config)
        if not args.json and knows_video(url):
            log(dim("  tip: if you wanted the video on this page, add --video"))
        return
    if content_type == PODCAST:
        return run_podcast(url, args, config)

    # MEDIA — original download + compress pipeline. Stories/highlights bundle
    # into a per-session subfolder since each URL resolves to many files.
    from grab.download import NotOneVideo, is_instagram_story
    if is_instagram_story(url):
        if clip:
            raise ValueError("--clip needs a link to a single video, not a set of stories")
        subfolder = f"stories/{_story_session_name(url)}"
    else:
        subfolder = "videos"
    out_dir = get_output_dir(args.dir, config, subfolder)
    quality = args.quality or config.get("default_quality") or "1080"
    cobalt = args.cobalt or config.get("cobalt_api") or None
    cookies = config.get("cookies_from_browser", "")

    options = _file_options(args, config, quality, clip, out_dir)
    earlier = [] if args.again else history.find(url, options)
    if earlier:
        log("already have this, not downloading it again (--again does)")
        return _reuse(earlier, url, args, config)

    # Everything worth keeping is written to out_dir, so the raw download can go.
    with temp_dir() as tmp:
        try:
            result = download(url=url, output_dir=tmp, cobalt_api=cobalt, quality=quality,
                              audio_only=args.audio_only, cookies_from_browser=cookies, clip=clip,
                              title=post.title or post.handle if post else "",
                              only_video=post is not None and [m.kind for m in post.media] == ["video"])
        except RuntimeError as e:
            wants_video = args.video or clip or args.audio_only or args.gif or args.captions or _vertical_style(args)
            if isinstance(e, NotOneVideo) or wants_video or detect_from_url(url):
                raise
            # That this page is there for its video was a guess.
            log("could not get a video or photos from this page, trying its text")
            try:
                return run_article(url, args, config, min_chars=1000)
            except Exception as no_text:  # noqa: BLE001 - the first problem says more
                grab.vlog(str(no_text))
                raise e from None
        if subfolder == "videos" and all(i.media_type in ("image", "gif")
                                         for i in (result if isinstance(result, list) else [result])):
            out_dir = get_output_dir(args.dir, config, "images")  # a post with nothing but photos
        if post and not isinstance(result, list):
            _add_text_of_post(Path(result.path).with_suffix(".info.json"), post)
        _finish_media(result, url, out_dir, args, config, clip=clip,
                      on_saved=lambda files: history.add(url, options, files))


def _wants_post(args: argparse.Namespace) -> bool:
    return args.post or args.post_gif or args.full_links or args.hide_name or args.hide_stats


def _wants_media_of_post(args: argparse.Namespace) -> bool:
    return any((args.post_media, args.transcribe, args.summarize, args.vault, args.gif, args.audio_only, args.captions,
                _vertical_style(args)))


def _add_text_of_post(sidecar: Path, post: Post) -> None:
    """Give the notes all of a post's text. yt-dlp only has the beginning of a long one."""
    import json

    from grab.post import chapters
    try:
        meta = json.loads(sidecar.read_text())
    except (OSError, ValueError):
        return
    meta["description"] = post.text
    if not meta.get("clip"):  # its times are those of the whole video
        meta["chapters"] = chapters(post.text)
    sidecar.write_text(json.dumps(meta, ensure_ascii=False))


def _vertical_style(args: argparse.Namespace) -> str:
    return vertical.CROP if args.vertical_crop else vertical.BLUR if args.vertical else ""


def _look_up(url: str, config: dict) -> Post | None:
    from grab.post import fetch
    try:
        return fetch(url, config.get("cookies_from_browser", ""))
    except PostError as e:
        log(f"warning: {e}")
        return None


def _is_only_text(post: Post) -> bool:
    """Whether there is nothing to download in a post on X.

    yt-dlp opens the first link in such a post to look for a video there. That
    is fine for the sites grab knows, but not for any address someone posts.
    """
    from grab.detect import MEDIA, detect_from_url
    return not post.media and not (post.links and detect_from_url(post.links[0].full) == MEDIA)


def run_post(url: str, args: argparse.Namespace, config: dict, post: Post | None = None) -> Post:
    """Save a post on X as a picture, and as a GIF if asked to."""
    import json

    from grab.post import fetch
    from grab.postcard import draw

    theme = args.post_theme or config.get("post_theme") or THEMES[0]
    if theme not in THEMES:
        raise ValueError(f"post_theme is '{theme}', but can only be {', '.join(THEMES)}")
    if theme == omarchy.NAME:
        theme = omarchy.current()
        if not theme:
            raise ValueError("no Omarchy theme was found here, so use --post-theme light or dark")
    clip = parse_range(args.clip) if args.clip else ClipRange(0)
    seconds = args.post_gif_seconds if clip.end is None else clip.end - clip.start
    if args.post_gif and not 1 <= seconds <= 60:
        raise ValueError("the GIF of a post can take 1 to 60 seconds")

    post = post or fetch(url, config.get("cookies_from_browser", ""))
    if post.needed_login:
        log("X does not show this post to everyone, so your saved login was used")
    log(f"post: {post.name} (@{post.handle})" + (f", {post.time.astimezone():%Y-%m-%d}" if post.time else ""))
    if post.links:
        log("links in this post (none was opened):")
        for link in post.links:
            log(f"  {link.full}" + (f"  <- {link.warning}" if link.warning else ""))
    has_gif = args.post_gif and bool(post.videos)
    if args.post_gif and not has_gif:
        log("warning: this post has no video, so there is only the picture")

    out_dir = get_output_dir(args.dir, config, "posts")
    preset = None if args.no_compress else args.preset or config.get("default_preset") or None
    hidden = [flag for flag in ("hide_name", "hide_stats") if getattr(args, flag)]
    options = {"post": [theme, args.full_links, *hidden], "gif": [clip.start, seconds, args.gif_fps] if has_gif else None,
               "preset": str(preset).lower() if preset else None,
               "to": str(Path(args.output).absolute() if args.output else out_dir.absolute())}
    files = [] if args.again else history.find(url, options)
    if files:
        log("already have this picture, not making it again (--again does)")
    else:
        files = _draw_post(draw, post, url, out_dir, args, config, has_gif, theme=theme, full_links=args.full_links,
                           hide_name=args.hide_name, hide_stats=args.hide_stats,
                           start=clip.start, seconds=seconds, fps=args.gif_fps,
                           max_bytes=resolve_preset(preset).max_bytes if preset else None)
        history.add(url, options, files)
    details = {"path": str(files[0]), **({"gif_path": str(files[1])} if has_gif else {}), "post": post.to_dict()}
    print(json.dumps(add_folder_paths(details, "path", "gif_path"), indent=2))
    if not args.json:
        for label, path in zip(("saved", "saved gif"), files, strict=False):
            log_file(label, path)
    return post


def _draw_post(draw: Callable, post: Post, url: str, out_dir: Path, args: argparse.Namespace, config: dict,
               has_gif: bool, **look) -> list[Path]:
    output = Path(args.output) if args.output else None
    author = post.handle
    if args.hide_name:  # whoever gets the file sees what it is called
        author, url = "", f"https://x.com/i/status/{post.id}"
    with temp_dir() as tmp:
        picture = tmp / f"{sanitize_filename(post.title, fallback=author or 'post')}.png"
        gif = picture.with_suffix(".gif") if has_gif else None
        draw(post, picture, gif, **look)
        named = output.with_suffix(".png") if output else None
        final = process_media(probe(picture), url, picture, out_dir, args, config, username=author,
                              output=named, stem_suffix="_post")
        if final is None:
            final = named or make_output_path(url, picture, out_dir, config, username=author, stem_suffix="_post")
            copy_file(picture, final)
        if not gif:
            return [final]
        target = output.with_suffix(".gif") if output else deduplicate(final.with_suffix(".gif"))
        copy_file(gif, target)
        return [final, target]


def run_playlist(url: str, args: argparse.Namespace, config: dict) -> None:
    """Get the chosen videos of a list, each as if its own link had been given."""
    from grab.playlist import pick
    log("reading the list...")
    found = pick(url, args.items, config.get("cookies_from_browser", ""))
    log(f"list: {found.title or url}, {len(found.entries)} to get")
    single = argparse.Namespace(**{**vars(args), "items": None})
    failed = run_many([e.url for e in found.entries], single, config)
    if failed:
        raise RuntimeError(f"{failed} of {len(found.entries)} videos failed. "
                           "Running the same command again only gets the missing ones")


def _file_options(args: argparse.Namespace, config: dict, quality: str, clip: ClipRange | None, out_dir: Path) -> dict:
    """Everything that shapes the saved file. The same link with the same
    options gives the same file."""
    preset = None if args.no_compress else args.preset or config.get("default_preset") or None
    options = {
        "quality": normalize_quality(quality), "audio": args.audio_only, "clip": clip.label if clip else None,
        "preset": str(preset).lower() if preset else None, "keep": args.keep,
        "gif": [args.gif_fps, args.gif_width] if args.gif else None,
        "captions": args.captions and [args.language, args.transcribe_model],
        "vertical": _vertical_style(args),
        "to": str(Path(args.output).absolute() if args.output else out_dir.absolute()),
    }
    return {k: v for k, v in options.items() if v}


def _reuse(files: list[Path], url: str, args: argparse.Namespace, config: dict) -> None:
    """Carry on with files that an earlier run saved."""
    import json
    if len(files) > 1:
        for path in files:
            if not args.json:
                log_file("saved", path)
        print(json.dumps([probe(path).to_dict() for path in files], indent=2))
    else:
        _after_saving(files[0], url, args, config, reused=True)


def run_local(source: Path, clip: ClipRange | None, args: argparse.Namespace, config: dict) -> None:
    """Clip, caption or reshape a file that is already on disk. The original is not changed."""
    from grab.obsidian import load_video_metadata

    if not probe(source).duration_seconds:
        raise ValueError(f"{source.name} is not a video or audio file")
    url = source.resolve().as_uri()
    with temp_dir() as tmp:
        if clip:
            work = cut(source, tmp, clip)
            write_sidecar(work, load_video_metadata(source), url, clip)
        else:
            work = Path(shutil.copy2(source, tmp))
        info = probe(work)
        if not args.output:
            folder = Path(args.dir) if args.dir else source.parent
            folder.mkdir(parents=True, exist_ok=True)
            ext = ".mp4" if info.media_type == "video" else work.suffix
            name = f"{source.stem}_{clip.label if clip else 'captioned' if args.captions else 'vertical'}{ext}"
            args = argparse.Namespace(**{**vars(args), "output": str(deduplicate(folder / name))})
        _finish_media(info, url, source.parent, args, config, clip=clip)


def _edit(info, url: str, args: argparse.Namespace, config: dict):
    """Make a downloaded video vertical and burn in captions, as asked.
    Returns (info, transcript or None)."""
    style = _vertical_style(args)
    if style and info.media_type != "video":
        log("warning: --vertical needs a video, skipping it")
        style = ""
    elif style and vertical.is_vertical(info.width, info.height):
        log("already vertical")
        style = ""
    transcript = None
    if args.captions:
        captioned, transcript = _add_captions(info, url, args, config, style)
        if captioned is not info:
            return captioned, transcript
    if style:
        info = _probe_again(vertical.reshape(Path(info.path), style), info)
    return info, transcript


def _probe_again(path: Path, before):
    info = probe(path)
    info.uploader = before.uploader
    return info


def _add_captions(info, url: str, args: argparse.Namespace, config: dict, style: str):
    """Burn captions into a downloaded video. Returns (info, transcript or None)."""
    import json

    from grab.captions import burn
    from grab.obsidian import load_video_metadata

    path = Path(info.path)
    if info.media_type != "video" or not info.audio_codec:
        log("warning: --captions needs a video with sound, skipping it")
        return info, None
    transcript = _transcribe(path, url, args, config, load_video_metadata(path), try_subs=False)
    segments = json.loads(Path(transcript.json_path).read_text())["segments"]
    if not any(s["text"].strip() for s in segments):
        log("warning: no speech found, so there are no captions to add")
        return info, transcript
    return _probe_again(burn(path, segments, style), info), transcript


def _finish_media(result, url: str, out_dir: Path, args: argparse.Namespace, config: dict,
                  clip: ClipRange | None = None, on_saved: Callable[[list[Path]], None] = lambda files: None) -> None:
    """Turn a finished download into the files the user asked for."""
    # Gallery/carousel: multiple files
    if isinstance(result, list):
        if clip:
            raise ValueError("--clip needs a post with a single video")
        for flag, given in (("--captions", args.captions), ("--vertical", _vertical_style(args))):
            if given:
                log(f"warning: {flag} does not apply to posts with several items, ignoring it")
        on_saved(_run_gallery(result, url, out_dir, args, config))
        return

    info, transcript = _edit(result, url, args, config)
    stem_suffix = f"_{clip.label}" if clip else ""
    downloaded_path = Path(info.path)
    uploader = info.uploader

    output = Path(args.output) if args.output else None
    gif_output = None
    if args.gif and output:
        # -o names the GIF. The video it is made from is kept next to it.
        gif_output = output.with_suffix(".gif")
        output = deduplicate(output.with_suffix(downloaded_path.suffix))

    compressed = process_media(info, url, downloaded_path, out_dir, args, config, username=uploader,
                               output=output, stem_suffix=stem_suffix)
    if compressed:
        final_path = compressed
        if args.keep:
            keep_path = final_path.with_stem(final_path.stem + "_original").with_suffix(downloaded_path.suffix)
            copy_file(downloaded_path, keep_path)
            log_file("original kept", keep_path)
    else:
        final_path = output or make_output_path(url, downloaded_path, out_dir, config, username=uploader,
                                                stem_suffix=stem_suffix)
        if final_path != downloaded_path:
            copy_file(downloaded_path, final_path)

    # Copy .info.json sidecar next to final file (enables metadata for notes)
    for sj in downloaded_path.parent.glob("*.info.json"):
        dest = final_path.with_suffix(".info.json")
        if not dest.exists():
            shutil.copy2(sj, dest)
        break

    if args.gif:
        gif_path = gif_output or final_path.with_suffix(".gif")
        preset_name = args.preset or config.get("default_preset") or None
        max_bytes = resolve_preset(preset_name).max_bytes if preset_name else None
        # ffmpeg cannot write over its own input, which is what a post that
        # already was a GIF would ask for; start from the download instead.
        source = downloaded_path if gif_path == final_path else final_path
        gif_info = to_gif(input_path=source, output_path=gif_path, fps=args.gif_fps,
                          width=args.gif_width, max_bytes=max_bytes)
        on_saved([Path(gif_path)])
        with _saved(gif_info, gif_path, args, "saved gif"):
            return

    on_saved([final_path])
    _after_saving(final_path, url, args, config, transcript=transcript)


def _after_saving(final_path: Path, url: str, args: argparse.Namespace, config: dict,
                  transcript=None, reused: bool = False) -> None:
    """Report the saved file, then transcribe and summarize it if asked to."""
    final_info = probe(final_path)
    with _saved(final_info, final_path, args, resumes=not url.startswith("file:")):
        # Images and gifs have no audio track, so nothing to transcribe or summarize.
        if final_info.media_type in ("video", "audio"):
            _run_transcribe_summarize(final_path, url, args, config, transcript=transcript, reused=reused)
    if not args.json:
        # Discoverability nudge: big file, no size target anywhere in play.
        if (final_info.size_bytes > 10 * MB
                and not (args.preset or config.get("default_preset"))):
            log(dim("  tip: add -p to fit a size limit, e.g. -p discord (10 MB) "
                    "or -p 25MB. 'grab presets' lists targets"))


def run_batch(batch_file: str, args: argparse.Namespace, config: dict) -> int:
    """Run every link in a file. Returns how many failed."""
    lines = sys.stdin.read().splitlines() if batch_file == "-" else Path(batch_file).read_text().splitlines()
    return run_many([l.strip() for l in lines if l.strip() and not l.strip().startswith("#")], args, config)


def run_many(urls: list[str], args: argparse.Namespace, config: dict) -> int:
    """Run several links one after the other. Returns how many failed."""
    if args.output and len(urls) > 1:
        raise ValueError("-o names a single file, so it cannot be used with several links. Use -d for a folder")
    log(f"batch: {len(urls)} URLs to process")
    failed = []
    for i, url in enumerate(urls, 1):
        log(f"[{i}/{len(urls)}] {url}")
        try:
            run_single(url, args, config)
        except Exception as e:  # noqa: BLE001 - one bad link must not stop the rest
            failed.append(url)
            log(f"error processing {url}: {_describe_error(e)}")
    if failed:
        log(f"warning: {len(failed)} of {len(urls)} URLs failed:")
        for url in failed:
            log(f"  {url}")
    return len(failed)


# Subcommand dispatch table
_SUBCOMMANDS = {
    "config": ("grab.config", "main", "grab-config"),
    "gif": ("grab.gif", "main", "grab-gif"),
    "pdf": ("grab.pdf", "main", "grab-pdf"),
    "image": ("grab.image", "main", "grab-image"),
    "article": ("grab.article", "main", "grab-article"),
    "podcast": ("grab.podcast", "main", "grab-podcast"),
    "detect": ("grab.detect", "main", "grab-detect"),
    "transcribe": ("grab.transcribe", "main", "grab-transcribe"),
    "summarize": ("grab.summarize", "main", "grab-summarize"),
    "cobalt": ("grab.cobalt", "main", "grab-cobalt"),
    "archive": ("grab.archive", "main", "grab-archive"),
    "presets": ("grab.presets", "main", "grab-presets"),
    "post": ("grab.post", "main", "grab-post"),
    "doctor": ("grab.doctor", "main", "grab-doctor"),
    "tags": ("grab.tags", "main", "grab tags"),
    "ui": ("grab.tui", "main", "grab ui"),
}


def _expand_clip_command(argv: list[str]) -> list[str]:
    """Rewrite `clip <source> <range> [flags]` as `<source> --clip=<range> [flags]`."""
    if len(argv) < 3 or argv[1].startswith("-"):
        print("usage: grab clip <url-or-file> START-END [any grab flags]\n\n"
              "  grab clip https://youtube.com/watch?v=xyz 12:30-13:45\n"
              "  grab clip video.mp4 0:10-0:40 --captions -p discord\n"
              "  grab clip video.mp4 1:02:03-      (from there to the end)", file=sys.stderr)
        sys.exit(0 if "-h" in argv or "--help" in argv else 2)
    return [argv[1], f"--clip={argv[2]}", *argv[3:]]


def main() -> None:
    if sys.argv[1:2] == ["clip"]:
        sys.argv[1:] = _expand_clip_command(sys.argv[1:])

    if len(sys.argv) > 1 and sys.argv[1] in _SUBCOMMANDS:
        mod_name, func_name, prog = _SUBCOMMANDS[sys.argv[1]]
        from importlib import import_module
        sys.argv = [prog] + sys.argv[2:]
        getattr(import_module(mod_name), func_name)()
        return

    if len(sys.argv) == 1 and sys.stdin.isatty() and sys.stdout.isatty():
        # Bare `grab` in a terminal opens the UI; piping/scripts still get --help.
        from grab.tui import main as tui_main
        sys.argv = ["grab ui"]
        tui_main()
        return

    parser = build_parser()
    # Optional shell completion. Silently no-op when argcomplete is not installed.
    try:
        import argcomplete
        argcomplete.autocomplete(parser)
    except ImportError:
        pass
    args = parser.parse_intermixed_args()
    grab.set_verbose(args.verbose)
    if getattr(args, "no_color", False):
        grab.disable_color()

    # Apply profile (if any) before loading the rest of config so profile
    # values cascade into the run_* dispatchers. Profile values fill in for
    # flags the user did NOT explicitly pass on the command line.
    if getattr(args, "profile", None):
        from grab.config import load_profiles
        profiles = load_profiles()
        if args.profile not in profiles:
            available = ", ".join(profiles.keys()) or "(none defined)"
            log(f"error: profile '{args.profile}' not found. available: {available}")
            sys.exit(1)
        user_set = _user_set_dests(build_parser(), sys.argv[1:])
        log(f"profile: {args.profile}")
        _apply_profile(args, profiles[args.profile], user_set)

    config = load_config()

    # Validate the size target up front: a typo in -p (or in a profile or
    # config default_preset) must fail here, not after minutes of downloading.
    preset_name = args.preset or config.get("default_preset") or None
    if preset_name and not args.no_compress:
        try:
            resolve_preset(preset_name)
        except ValueError as e:
            log(f"error: {e}")
            sys.exit(2)

    try:
        normalize_quality(args.quality or config.get("default_quality") or "1080")
        if args.clip:
            parse_range(args.clip)
        if args.items:
            parse_items(args.items)
        if args.vault and not config.get("obsidian_vault"):
            raise ValueError("--vault needs to know where your vault is. "
                             "Run: grab config set obsidian_vault /path/to/vault")
    except ValueError as e:
        log(f"error: {e}")
        sys.exit(2)

    if not args.batch and not args.urls:
        parser.print_help()
        sys.exit(1)
    # Without this a terminated job leaves its programs running and its
    # temporary files behind.
    signal.signal(signal.SIGTERM, _terminated)
    try:
        if args.batch:
            failed = run_batch(args.batch, args, config)
        elif len(args.urls) > 1:
            failed = run_many(args.urls, args, config)
        else:
            failed = run_single(args.urls[0], args, config) or 0
        sys.exit(1 if failed else 0)
    except KeyboardInterrupt:
        log("interrupted")
        sys.exit(130)
    except Exception as e:
        if args.verbose:
            raise
        log(f"error: {_describe_error(e)}")
        log("(run with -v for the full traceback)")
        sys.exit(1)


def _terminated(*_) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # once is enough; let the cleanup finish
    sys.exit(143)


def _describe_error(e: Exception) -> str:
    """Turn the common failure types into a sentence a user can act on."""
    import httpx
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        hint = {403: "the site refused the request (login, cookies, or bot protection)",
                404: "not found (check the URL)", 429: "rate limited, try again later"}.get(code, "")
        return f"HTTP {code} for {e.request.url}" + (f": {hint}" if hint else "")
    if isinstance(e, httpx.TransportError):
        return f"network error: {e}"
    if isinstance(e, FileNotFoundError):
        return f"missing file or program: {e.filename or e}"
    text = str(e).strip() or e.__class__.__name__
    return text


if __name__ == "__main__":
    main()
