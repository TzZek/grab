"""Podcast episode support: resolve audio URLs, download, extract metadata.

Handles Apple Podcasts (iTunes API), Spotify (yt-dlp), and RSS feeds.

Run directly: grab podcast <url>
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from grab import log
from grab.progress import run_ytdlp, track
from grab.util import add_folder_paths, format_duration, sanitize_filename, ytdlp_cmd

_HEADERS = {"User-Agent": "Mozilla/5.0"}


@dataclass
class PodcastInfo:
    url: str
    title: str
    show: str
    path: str | None
    duration: str
    description: str
    date: str
    # Page or audio URL of this one episode. Differs from url when that is a
    # feed, which points at whatever episode is newest today.
    episode_url: str = ""
    # The audio was there already, so a transcript next to it is still good.
    reused: bool = False

    def to_dict(self) -> dict:
        data = {k: v for k, v in asdict(self).items() if v and k != "reused"}
        return add_folder_paths(data, "path")

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)


def _resolve_apple_podcast(url: str) -> dict | None:
    """Resolve Apple Podcasts URL to episode metadata via iTunes API.

    Returns None when the episode is too old for the API to list.
    """
    # Extract episode ID from URL like /id123456789?i=987654321
    match = re.search(r"[?&]i=(\d+)", url)
    if not match:
        raise RuntimeError(f"Cannot extract episode ID from Apple Podcasts URL: {url}")
    episode_id = match.group(1)

    show = re.search(r"/id(\d+)", url)
    if not show:
        raise RuntimeError(f"Cannot extract show ID from Apple Podcasts URL: {url}")

    log("resolving apple podcast episode...")
    # The API finds nothing when given an episode ID; it only lists a show's
    # episodes, newest first and 200 at most.
    resp = httpx.get("https://itunes.apple.com/lookup",
                     params={"id": show.group(1), "entity": "podcastEpisode", "limit": 200},
                     timeout=30, headers=_HEADERS)
    resp.raise_for_status()
    ep = next((r for r in resp.json().get("results", [])
               if str(r.get("trackId")) == episode_id and r.get("episodeUrl")), None)
    if ep is None:
        return None
    return {
        "title": ep.get("trackName", ""),
        "show": ep.get("collectionName", ""),
        "audio_url": ep.get("episodeUrl", ""),
        "duration": ep.get("trackTimeMillis", 0) // 1000 if ep.get("trackTimeMillis") else 0,
        "description": ep.get("description", ""),
        "date": ep.get("releaseDate", ""),
    }


def _parse_rss_feed(url: str) -> list[dict]:
    """Parse an RSS feed and return episode metadata."""
    log("fetching RSS feed...")
    resp = httpx.get(url, follow_redirects=True, timeout=30, headers=_HEADERS)
    resp.raise_for_status()

    root = ET.fromstring(resp.text)
    ns = {"itunes": "http://www.itunes.com/dtds/podcast-1.0.dtd"}
    channel = root.find("channel")
    show_title = channel.findtext("title", "") if channel is not None else ""

    episodes = []
    for item in root.iter("item"):
        enclosure = item.find("enclosure")
        audio_url = enclosure.get("url", "") if enclosure is not None else ""
        duration = item.findtext("itunes:duration", "", ns)

        episodes.append({
            "title": item.findtext("title", ""),
            "show": show_title,
            "audio_url": audio_url,
            "duration": duration,
            "description": item.findtext("description", ""),
            "date": item.findtext("pubDate", ""),
            "link": (item.findtext("link") or "").strip(),
        })
    # Some feeds give every item the show's homepage; that identifies nothing.
    links = [ep["link"] for ep in episodes]
    for ep in episodes:
        ep["episode_url"] = ep["link"] if ep["link"] and links.count(ep["link"]) == 1 else ep["audio_url"]
    return episodes


def _download_audio(audio_url: str, output_dir: Path, filename: str = "") -> tuple[Path, bool]:
    """Download audio file from URL. The second value is True if it was there already."""
    output_dir.mkdir(parents=True, exist_ok=True)

    if not filename:
        url_path = urlparse(audio_url).path
        filename = Path(url_path).name or "episode.mp3"
    if not Path(filename).suffix:
        filename += ".mp3"

    out_path = output_dir / filename
    log(f"downloading audio: {filename}")

    part_path = output_dir / f"{filename}.part"
    with httpx.stream("GET", audio_url, follow_redirects=True, timeout=120, headers=_HEADERS) as stream:
        stream.raise_for_status()
        ct = stream.headers.get("content-type", "").lower()
        if ct.startswith("text/html"):
            raise RuntimeError(f"expected audio but got a web page from {audio_url}")
        size = stream.headers.get("content-length")
        if out_path.is_file() and size == str(out_path.stat().st_size):
            log("already have this episode")
            return out_path, True
        with open(part_path, "wb") as f:
            f.writelines(track(stream.iter_bytes(chunk_size=65536), "downloading", size))
    part_path.replace(out_path)

    log(f"downloaded: {out_path.name} ({out_path.stat().st_size / 1024:.0f} KB)")
    return out_path, False


def _download_via_ytdlp(url: str, output_dir: Path) -> Path:
    """Download podcast audio via yt-dlp (for Spotify etc)."""
    log("downloading via yt-dlp...")
    output_dir.mkdir(parents=True, exist_ok=True)
    template = str(output_dir / "%(title).80s.%(ext)s")

    # One episode, even when the URL is a whole show. yt-dlp prints the final
    # path itself: the folder is shared with earlier episodes, so guessing by
    # modification time can pick the wrong one.
    cmd = [*ytdlp_cmd(), "--no-playlist", "--playlist-items", "1",
           "-x", "--audio-format", "mp3", "--write-info-json",
           "--no-simulate", "--print", "after_move:filepath",
           "-o", template, url]
    result = run_ytdlp(cmd)
    if result.returncode != 0:
        raise RuntimeError(f"yt-dlp failed: {result.stderr.strip()}")

    lines = result.stdout.strip().splitlines()
    if lines and Path(lines[-1]).is_file():
        return Path(lines[-1])
    raise RuntimeError("yt-dlp produced no audio file")


def _sidecar_meta(audio_path: Path) -> dict | None:
    """Metadata from the .info.json yt-dlp wrote next to this audio file."""
    try:
        data = json.loads(audio_path.with_suffix(".info.json").read_text())
    except (ValueError, OSError):
        return None
    return {
        "title": data.get("title") or "",
        "show": data.get("series") or data.get("album") or data.get("channel") or "",
        "duration": data.get("duration") or 0,
        "description": data.get("description") or "",
        "date": data.get("upload_date") or "",
        "episode_url": data.get("webpage_url") or "",
    }


def process_podcast(url: str, output_dir: Path) -> PodcastInfo:
    """Download and process a podcast episode from a URL."""
    parsed = urlparse(url)
    domain = parsed.netloc.lower().replace("www.", "")

    meta = None
    audio_path = None
    reused = False

    if domain == "podcasts.apple.com":
        meta = _resolve_apple_podcast(url)
        if meta:
            safe = sanitize_filename(meta["title"], fallback="episode")
            audio_path, reused = _download_audio(meta["audio_url"], output_dir, f"{safe}.mp3")
        else:
            # Older than the API's 200 most recent; yt-dlp reads the page.
            audio_path = _download_via_ytdlp(url, output_dir)
            meta = _sidecar_meta(audio_path)

    elif any(p in url.lower() for p in ("/feed", "/rss", ".rss", ".xml", "/atom")):
        episodes = _parse_rss_feed(url)
        if not episodes:
            raise RuntimeError(f"No episodes found in feed: {url}")
        # Get latest episode
        ep = episodes[0]
        meta = ep
        if ep.get("audio_url"):
            safe = sanitize_filename(ep["title"], fallback="episode")
            audio_path, reused = _download_audio(ep["audio_url"], output_dir, f"{safe}.mp3")

    else:
        # Spotify and everything else: let yt-dlp try
        audio_path = _download_via_ytdlp(url, output_dir)
        meta = _sidecar_meta(audio_path)

    if meta is None:
        meta = {"title": "", "show": "", "duration": 0, "description": "", "date": ""}

    return PodcastInfo(
        url=url,
        title=meta.get("title", ""),
        show=meta.get("show", ""),
        path=str(audio_path) if audio_path else None,
        duration=format_duration(meta.get("duration", 0)),
        description=meta.get("description", ""),
        date=meta.get("date", ""),
        episode_url=meta.get("episode_url") or url,
        reused=reused,
    )


# ---------------------------------------------------------------------------
# Standalone CLI
# ---------------------------------------------------------------------------

def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="grab-podcast", description="Download podcast episodes")
    parser.add_argument("url", help="Podcast episode URL or RSS feed URL")
    parser.add_argument("--output-dir", "-d", help="Output directory (default: output_dir from config)")
    args = parser.parse_args()

    from grab.config import default_output_dir
    out_dir = Path(args.output_dir) if args.output_dir else default_output_dir("podcasts")
    info = process_podcast(args.url, out_dir)
    print(info.to_json())


if __name__ == "__main__":
    main()
