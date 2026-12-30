"""Obsidian vault integration for grab.

Writes summary notes with YAML frontmatter to an Obsidian vault.
Generates obsidian:// URIs for clickable terminal links.

Run directly: python -m grab.obsidian --help
"""

from __future__ import annotations

import glob
import json
import re
from pathlib import Path
from urllib.parse import quote

from grab import link, links_enabled, log
from grab.clip import clock, moment_url
from grab.util import format_duration, sanitize_filename


def load_video_metadata(media_path: Path) -> dict:
    """Load metadata from .info.json sidecar.

    Searches: exact match, stem match, base stem (strip .en etc), any in dir.
    """
    candidates = [
        media_path.with_suffix(".info.json"),
        media_path.parent / f"{media_path.stem}.info.json",
    ]
    base_stem = media_path.stem.split(".")[0]
    if base_stem != media_path.stem:
        candidates.append(media_path.parent / f"{base_stem}.info.json")

    for c in candidates:
        if c.exists():
            try:
                return json.loads(c.read_text())
            except (json.JSONDecodeError, OSError):
                continue
    return {}


def _build_tags(meta: dict, content_type: str = "video-note",
                auto_tags: list[str] | None = None) -> list[str]:
    tags = [content_type]
    for cat in (meta.get("categories") or []):
        tag = cat.lower().replace(" ", "-").replace("&", "and")
        if tag and tag != content_type:
            tags.append(tag)
    author = meta.get("channel") or meta.get("uploader") or meta.get("author") or ""
    if author:
        slug = re.sub(r"[^a-z0-9]+", "-", author.lower()).strip("-")
        if slug:
            tags.append(slug)
    # Merge auto-tags, deduplicating
    if auto_tags:
        seen = set(tags)
        for t in auto_tags:
            if t not in seen:
                tags.append(t)
                seen.add(t)
    return tags


# Note filename prefixes. A short marker at the front of the name tells the
# two notes apart in the vault's file list and sidebar search, where a long
# title with " - Transcript" at the end wraps or gets cut off and the pair
# becomes hard to tell apart once there are dozens of them.
DEFAULT_SUMMARY_PREFIX = "SUM"
DEFAULT_TRANSCRIPT_PREFIX = "TRAN"
DEFAULT_TITLE_MAX = 60


def short_title(title: str, max_len: int = DEFAULT_TITLE_MAX) -> str:
    """Shorten a title for use in a note filename.

    Titles like "Talk Name | DEF CON 34 | Workshop" keep only the first
    segment when it is substantial on its own, since the rest is usually the
    event or channel. Whitespace left behind by stripped separators is
    collapsed, then the name is cut at a word boundary so it never ends
    mid-word.
    """
    first = re.split(r"\s+[|\u2022]\s+", title, maxsplit=1)[0]
    if len(first.strip()) >= 15:
        title = first
    name = sanitize_filename(title, max_len=10_000)
    name = re.sub(r"\s+", " ", name).strip(" -")
    if len(name) > max_len:
        cut = name[:max_len]
        if " " in cut:
            cut = cut[:cut.rfind(" ")]
        name = cut.rstrip(" -:,;")
        # A cut that lands after a connective ("... Pipelines From") reads
        # worse than one word shorter.
        stop = r"(?:a|an|the|of|to|for|from|and|or|in|on|with|at|by|vs|is|are|your|my|our|their|this|that|how|why|what)"
        while (m := re.search(rf"\s+{stop}$", name, flags=re.IGNORECASE)) and len(name) > 20:
            name = name[:m.start()]
    return name or "untitled"


def note_name(title: str, prefix: str, max_len: int = DEFAULT_TITLE_MAX) -> str:
    """Build a note stem like 'SUM Short Title'."""
    prefix = (prefix or "").strip()
    stem = short_title(title, max_len)
    return f"{prefix} {stem}" if prefix else stem


def _resolve_meta(media_path: Path | None, meta: dict | None) -> tuple[dict, str]:
    """Resolve metadata and return it with the raw (unshortened) title."""
    # Sidecar first, caller-supplied keys on top: a caller that only knows
    # the source URL must not hide the title/channel/date yt-dlp wrote.
    sidecar = load_video_metadata(media_path) if media_path else {}
    meta = {**sidecar, **(meta or {})}
    title = meta.get("title") or (media_path.stem if media_path else "Untitled")
    return meta, title


def _yq(value: object) -> str:
    """Quote a value for a double-quoted YAML scalar."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _original_title(meta: dict, title: str) -> str:
    """The source's own title, when the note is being filed under a new one."""
    original = (meta.get("original_title") or "").strip()
    return original if original and original != title else ""


_GRAB_NOTE_TYPES = ("video-note", "pdf-note", "article-note", "podcast-note")


def _read_head(path: Path) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(4000)
    except OSError:
        return ""


def _has_source(head: str, url: str) -> bool:
    return f"source: {_yq(url)}\n" in head


def _claim_path(dest_dir: Path, stem: str, url: str, taken: Path | None = None) -> Path:
    """Pick a note path that does not belong to anything else.

    Shortened titles collide ("Show | Episode 1" and "Show | Episode 2" are
    both "Show"), so an existing file is only reused when it is grab's note
    for this same source. Otherwise the name gets a number.
    """
    n = 1
    while True:
        path = dest_dir / (f"{stem}.md" if n == 1 else f"{stem} ({n}).md")
        if path != taken:
            if not path.exists():
                return path
            head = _read_head(path)
            if _has_source(head, url) and any(f"type: {t}\n" in head for t in (*_GRAB_NOTE_TYPES, "transcript")):
                return path
        n += 1


def _remove_linked_transcript(vault_path: Path, head: str, url: str) -> None:
    """Delete the transcript a summary note links to, if grab wrote it for url.

    Notes from older versions of grab may have an empty source.
    """
    link = re.search(r"\*\*Full transcript:\*\* \[\[(.+?)\]\]", head)
    if not link:
        return
    for path in list(vault_path.rglob(f"{glob.escape(link.group(1))}.md")):
        t_head = _read_head(path)
        if "type: transcript\n" in t_head and (_has_source(t_head, url) or _has_source(t_head, "")):
            path.unlink(missing_ok=True)


def _remove_stale_notes(vault_path: Path, dest_dir: Path, url: str, keep: Path,
                        new_transcript: bool = True) -> None:
    """Delete an earlier grab note for the same source URL.

    A note's filename comes from its title, and a generated title can differ
    between runs, so grabbing a URL twice would otherwise leave two notes for
    one source. Only notes grab wrote (by frontmatter type) with an identical
    source are touched, along with the transcript note they link to.
    """
    if not url or not dest_dir.is_dir():
        return
    for path in list(dest_dir.glob("*.md")):
        head = _read_head(path)
        if not _has_source(head, url) or not any(f"type: {t}\n" in head for t in _GRAB_NOTE_TYPES):
            continue
        if new_transcript or path != keep:
            _remove_linked_transcript(vault_path, head, url)
        if path == keep:
            continue  # about to be overwritten in place
        path.unlink(missing_ok=True)
        log(f"replaced earlier note for this source: {path.name}")


def timed_paragraphs(segments: list[dict], meta: dict) -> str:
    """A transcript in paragraphs of about half a minute, each starting with
    its time, which links to that moment where the site can do that. If the
    speakers are known, each turn is a paragraph and starts with the name."""
    clip = meta.get("clip") or {}
    url = clip.get("source") or meta.get("webpage_url") or meta.get("original_url") or meta.get("source") or ""
    offset = clip.get("start") or 0  # times in a clip start at zero
    paragraphs: list[tuple[float, str, list[str]]] = []
    ended, speaker = 0.0, ""
    for segment in segments:
        text = segment["text"].strip()
        if not text:
            continue
        start, who = segment["start"], segment.get("speaker") or ""
        if not paragraphs or who != speaker:
            paragraphs.append((start, who, []))
            speaker = who
        else:
            length, said = start - paragraphs[-1][0], paragraphs[-1][2]
            finished = said[-1].endswith((".", "?", "!", "\u3002", "\uff1f", "\uff01"))
            if length >= 60 or (length >= 30 and finished) or (length >= 10 and start - ended > 3):
                paragraphs.append((start, "", []))
        paragraphs[-1][2].append(text)
        ended = segment["end"]
    out = []
    for start, who, said in paragraphs:
        time = clock(int(start + offset))
        link_to = moment_url(url, start + offset)
        out.append(" ".join([f"[{time}]({link_to})" if link_to else f"**{time}**",
                             *([f"**{who}:**"] if who else []), *said]))
    return "\n\n".join(out)


def write_transcript(
    transcript: str,
    vault_path: Path,
    folder: str,
    media_path: Path | None = None,
    meta: dict | None = None,
    prefix: str = DEFAULT_TRANSCRIPT_PREFIX,
    title_max: int = DEFAULT_TITLE_MAX,
    taken: Path | None = None,
    segments: list[dict] | None = None,
) -> Path:
    """Write the full transcript as a vault note. Returns the note path.

    segments: timed pieces of the transcript, to start each paragraph with its time.

    taken: a path reserved for the summary note, not to be used here.
    """
    meta, title = _resolve_meta(media_path, meta)
    url = meta.get("webpage_url") or meta.get("original_url") or meta.get("source") or ""
    author = meta.get("channel") or meta.get("uploader") or meta.get("author") or ""

    fm = ["---", "tags:", "  - transcript", "type: transcript",
          f"title: {_yq(title)}", f"author: {_yq(author)}", f"source: {_yq(url)}"]
    original = _original_title(meta, title)
    if original:
        fm += [f"original_title: {_yq(original)}", "aliases:", f"  - {_yq('Transcript: ' + original)}"]
    fm.append("---")
    frontmatter = "\n".join(fm)

    if segments:
        transcript = timed_paragraphs(segments, meta)
    content = f"{frontmatter}\n\n# Transcript: {title}\n\n{transcript}\n"

    dest_dir = vault_path / folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    note_path = _claim_path(dest_dir, note_name(title, prefix, title_max), url, taken=taken)
    note_path.write_text(content)
    return note_path


def write_note(
    summary: str,
    vault_path: Path,
    folder: str,
    media_path: Path | None = None,
    meta: dict | None = None,
    transcript: str | None = None,
    content_type: str = "video-note",
    auto_tags: list[str] | None = None,
    prefix: str = DEFAULT_SUMMARY_PREFIX,
    transcript_prefix: str = DEFAULT_TRANSCRIPT_PREFIX,
    title_max: int = DEFAULT_TITLE_MAX,
    transcript_folder: str = "",
    segments: list[dict] | None = None,
) -> Path:
    """Write a summary as an Obsidian note with YAML frontmatter.

    If transcript is provided, also writes a companion transcript note
    and adds a [[backlink]] to it from the summary.
    content_type: "video-note" or "pdf-note", controls tags, frontmatter, callout.
    auto_tags: topic tags from LLM summarization to merge into frontmatter.
    prefix / transcript_prefix: short markers at the front of each filename.
    title_max: cap on the title part of the filename.
    transcript_folder: vault folder for the transcript note; defaults to the
        summary's folder. Wikilinks resolve by name, so the backlink works
        from any folder.
    segments: timed pieces of the transcript, for times in the transcript note.
    """
    meta, title = _resolve_meta(media_path, meta)
    author = meta.get("channel") or meta.get("uploader") or meta.get("author") or ""
    url = meta.get("webpage_url") or meta.get("original_url") or meta.get("source") or ""
    tags = _build_tags(meta, content_type, auto_tags=auto_tags)

    # Build frontmatter based on content type
    tags_yaml = "\n".join(f"  - {t}" for t in tags)
    fm_lines = [
        "---",
        "tags:",
        tags_yaml,
        f'type: {content_type}',
        f'title: {_yq(title)}',
        f'author: {_yq(author)}',
        f'source: {_yq(url)}',
    ]
    # A retitled note keeps the source's own title: as a field for reference,
    # and as an alias so Obsidian's quick switcher and search find the note by
    # the name it had on YouTube.
    original = _original_title(meta, title)
    if original:
        fm_lines += [f"original_title: {_yq(original)}", "aliases:", f"  - {_yq(original)}"]

    if content_type == "pdf-note":
        pages = meta.get("pages") or ""
        fm_lines.append(f'pages: {pages}')
    elif content_type == "article-note":
        # archive_source goes right after source so the two URLs read as a pair
        archive_url = meta.get("archive_url") or ""
        if archive_url:
            fm_lines.append(f'archive_source: "{archive_url}"')
        date = meta.get("date") or ""
        sitename = meta.get("sitename") or ""
        fm_lines.append(f'date: "{date}"')
        fm_lines.append(f'site: {_yq(sitename)}')
        pdf_path = meta.get("pdf_path") or ""
        if pdf_path:
            fm_lines.append(f'pdf: "{pdf_path}"')
    elif content_type == "podcast-note":
        date = meta.get("date") or ""
        show = meta.get("show") or ""
        duration = meta.get("duration") or ""
        fm_lines.append(f'date: {_yq(date)}')
        fm_lines.append(f'show: {_yq(show)}')
        fm_lines.append(f'duration: "{duration}"')
    else:
        upload_date = meta.get("upload_date") or ""
        if upload_date and len(upload_date) == 8:
            upload_date = f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:]}"
        duration = format_duration(meta.get("duration"))
        fm_lines.append(f'date: {upload_date}')
        fm_lines.append(f'duration: "{duration}"')

    fm_lines.append("---")
    frontmatter = "\n".join(fm_lines)

    dest_dir = vault_path / folder
    dest_dir.mkdir(parents=True, exist_ok=True)
    note_path = _claim_path(dest_dir, note_name(title, prefix, title_max), url)
    # Before the transcript is written: the old pair may share its name.
    _remove_stale_notes(vault_path, dest_dir, url, keep=note_path, new_transcript=bool(transcript))

    # Write transcript companion note if provided
    transcript_link = ""
    if transcript:
        t_path = write_transcript(transcript, vault_path, transcript_folder or folder,
                                  media_path, meta,
                                  prefix=transcript_prefix, title_max=title_max,
                                  taken=note_path, segments=segments)
        transcript_link = f"\n**Full transcript:** [[{t_path.stem}]]\n"

    # Build info callout
    info_parts = []
    if content_type == "pdf-note":
        if author:
            info_parts.append(f"**Author:** {author}")
        if meta.get("pages"):
            info_parts.append(f"**Pages:** {meta['pages']}")
        if url:
            info_parts.append(f"**Source:** {url}")
    elif content_type == "article-note":
        if author:
            info_parts.append(f"**Author:** {author}")
        sitename = meta.get("sitename") or ""
        if sitename:
            info_parts.append(f"**Site:** {sitename}")
        if url:
            info_parts.append(f"**URL:** {url}")
        archive_url = meta.get("archive_url") or ""
        if archive_url:
            info_parts.append(f"**Archive:** {archive_url}")
        pdf_path = meta.get("pdf_path") or ""
        if pdf_path:
            # The PDF lives outside the vault, so use a file:// link rather
            # than a [[wikilink]] (which would only resolve in-vault).
            info_parts.append(f"**PDF:** [{Path(pdf_path).name}](file://{quote(pdf_path)})")
    elif content_type == "podcast-note":
        show = meta.get("show") or ""
        if show:
            info_parts.append(f"**Show:** {show}")
        if author:
            info_parts.append(f"**Host:** {author}")
        duration = meta.get("duration") or ""
        if duration:
            info_parts.append(f"**Duration:** {duration}")
        if url:
            info_parts.append(f"**URL:** {url}")
    else:
        if author:
            info_parts.append(f"**Channel:** {author}")
        if url:
            info_parts.append(f"**URL:** {url}")
        duration = format_duration(meta.get("duration"))
        if duration:
            info_parts.append(f"**Duration:** {duration}")

    if original:
        info_parts.insert(0, f"**Original title:** {original}")

    callout = ""
    if info_parts:
        callout_body = "\n".join(f"> {p}" for p in info_parts)
        callout = f"\n> [!info] Source\n{callout_body}\n"

    note_content = f"{frontmatter}\n\n# {title}\n{callout}{transcript_link}\n{summary}\n"

    note_path.write_text(note_content)
    return note_path


def existing_retitle(dest_dir: Path, url: str) -> str:
    """Title of an already-retitled grab note for this source URL, or ''.

    Lets a re-grab keep the name the note already has, including one the
    user corrected by hand, instead of generating a different one each run.
    """
    if not url or not dest_dir.is_dir():
        return ""
    needle = f"source: {_yq(url)}"
    for path in sorted(dest_dir.glob("*.md")):
        try:
            head = path.read_text()[:4000]
        except OSError:
            continue
        if needle in head and "\noriginal_title: " in head:
            m = re.search(r'^title: "(.*)"$', head, re.MULTILINE)
            if m:
                return m.group(1).replace('\\"', '"').replace("\\\\", "\\")
    return ""


def open_uri(vault_path: Path, note_path: Path) -> str:
    """Generate an obsidian:// URI for opening a note.

    Returns a clickable URI that most terminals will render as a link.
    """
    vault_name = vault_path.name
    rel = note_path.relative_to(vault_path)
    return f"obsidian://open?vault={quote(vault_name)}&file={quote(str(rel))}"


def print_link(vault_path: Path, note_path: Path) -> None:
    """Print a clickable obsidian:// link, or the bare link where that won't work."""
    uri = open_uri(vault_path, note_path)
    log(f"open in obsidian: {link(note_path.stem, uri) if links_enabled() else uri}")


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(
        prog="grab-obsidian",
        description="Write a markdown file as an Obsidian note with metadata",
    )
    parser.add_argument("input", help="Markdown summary file to import")
    parser.add_argument("--vault", required=True, help="Path to Obsidian vault")
    parser.add_argument("--folder", default="reference/videos", help="Vault subfolder")
    parser.add_argument("--media", help="Media file path (for .info.json metadata)")
    args = parser.parse_args()

    summary = Path(args.input).read_text()
    media = Path(args.media) if args.media else None
    vault = Path(args.vault)

    note_path = write_note(summary, vault, args.folder, media_path=media)
    log(f"note: {note_path}")
    print_link(vault, note_path)


if __name__ == "__main__":
    main()
