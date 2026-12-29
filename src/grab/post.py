"""Read a post on X: its text, links, pictures and numbers.

Everything comes from X itself, the way its own website loads a post. X
publishes where the shortened t.co links in a post lead, so a full link can be
shown without ever opening it; the sites behind the links are not contacted.

Run directly: python -m grab.post <url>
Outputs the post as JSON.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from urllib.parse import urlparse

from grab import vlog
from grab.clip import parse_time

_POST_RE = re.compile(
    r"^https?://(?:(?:www|m|mobile)\.)?(?:x|twitter)\.com/(?:i/web|i|\w+)/status(?:es)?/(\d+)(?:[/?#]|$)",
    re.IGNORECASE)


# "12:30 Why it broke", also with brackets or a dash around the time.
_CHAPTER_RE = re.compile(r"^[^\w\n]{0,4}(\d{1,2}(?::\d{2}){1,2})\b[\s)\]|:.\u2013\u2014-]*(\S.*)$", re.MULTILINE)


def chapters(text: str) -> list[dict]:
    """The chapters people list under a long video, or [] if the text has no such list."""
    found = [{"start_time": parse_time(time), "title": title.strip()} for time, title in _CHAPTER_RE.findall(text)]
    starts = [c["start_time"] for c in found]
    return found if len(found) > 2 and starts == sorted(set(starts)) else []


class PostError(RuntimeError):
    """Carries a message meant for the user."""


class Unreachable(PostError):
    """X did not answer, which has nothing to do with the post."""


def post_id(url: str) -> str | None:
    """The number of the post a link leads to, or None if it is not a link to one."""
    m = _POST_RE.match(url.strip())
    return m[1] if m else None


@dataclass(frozen=True)
class Link:
    short: str  # the t.co address in the text
    shown: str  # how X shows it, with the end cut off
    full: str

    @property
    def warning(self) -> str:
        """What to know before trusting the address, or ''."""
        address = urlparse(self.full)
        host = (address.hostname or "").removeprefix("www.")
        if host == "t.co":
            return "X does not say where this leads"
        coded = _CODE_RE.fullmatch(address.path) and not address.query and host != "youtu.be"
        if host in _SHORTENERS or coded:
            return "a short link, so where it really leads is hidden"
        if not host.isascii():
            try:
                real = host.encode("idna").decode()
            except UnicodeError:
                real = "unusual letters"
            return f"look-alike letters are possible here, the real name is {real}"
        return ""


_SHORTENERS = {"bit.ly", "buff.ly", "cutt.ly", "dlvr.it", "goo.gl", "ift.tt", "is.gd", "lnkd.in", "ow.ly", "rb.gy",
               "rebrand.ly", "s.id", "shorturl.at", "t.ly", "tiny.cc", "tinyurl.com", "trib.al", "v.gd"}

# What brands use as their own short links looks like go.nasa.gov/3y2vLlZ.
_CODE_RE = re.compile(r"/(?=\w*\d)(?=\w*[a-z])(?=\w*[A-Z])\w{5,10}")


@dataclass(frozen=True)
class Part:
    """A piece of the text: plain, a link, or a @name/#tag."""
    text: str
    link: Link | None = None
    is_tag: bool = False


@dataclass(frozen=True)
class Media:
    kind: str  # photo, video or gif
    image: str  # the photo, or the still picture of a video
    width: int
    height: int
    alt: str = ""
    duration: float | None = None
    # (bits per second, address) of the mp4 files, smallest first
    files: tuple[tuple[int, str], ...] = ()

    @property
    def moves(self) -> bool:
        return bool(self.files)

    @property
    def aspect(self) -> float:
        return self.width / self.height

    def file_for(self, lines: int) -> str:
        """The smallest file with at least this many lines, else the best one."""
        def size(url: str) -> int:
            m = re.search(r"/(\d+)x(\d+)/", url)
            return min(int(m[1]), int(m[2])) if m else 0
        return next((url for _, url in self.files if size(url) >= lines), self.files[-1][1])


@dataclass(frozen=True)
class Card:
    """The preview of a linked page that X puts under a post."""
    title: str = ""
    site: str = ""
    image: str = ""
    aspect: float = 1.91


@dataclass(frozen=True)
class Post:
    id: str
    name: str
    handle: str
    parts: tuple[Part, ...] = ()
    avatar: str = ""
    square_avatar: bool = False
    badge: str = ""  # blue, gold, grey or none
    time: datetime | None = None
    lang: str = ""
    reply_to: str = ""
    reposted_by: str = ""
    media: tuple[Media, ...] = ()
    card: Card | None = None
    poll: tuple[tuple[str, int], ...] = ()
    quoted: Post | None = None
    counts: dict[str, int] = field(default_factory=dict)
    needed_login: bool = False  # X does not show it to everyone

    @property
    def text(self) -> str:
        """The text with the full links in it."""
        return "".join(p.link.full if p.link else p.text for p in self.parts)

    @property
    def title(self) -> str:
        """The text on one line, without links."""
        return " ".join("".join(p.text for p in self.parts if not p.link).split())

    @property
    def links(self) -> list[Link]:
        """Every link in the post and in the post it quotes, once."""
        found = [p.link for p in self.parts if p.link] + (self.quoted.links if self.quoted else [])
        return list({link.full: link for link in found}.values())

    @property
    def videos(self) -> list[Media]:
        return [m for m in self.media if m.moves] + (self.quoted.videos if self.quoted else [])

    @property
    def url(self) -> str:
        return f"https://x.com/{self.handle}/status/{self.id}"

    def to_dict(self) -> dict:
        data = asdict(self)
        del data["parts"]
        return {**data, "url": self.url, "text": self.text, "time": self.time.isoformat() if self.time else None,
                "links": [link.full for link in self.links],
                "quoted": self.quoted.to_dict() if self.quoted else None}


# ---------------------------------------------------------------------------
# Getting it
# ---------------------------------------------------------------------------

class _Silent:
    """yt-dlp reports through this instead of printing, which would garble the UI."""

    def debug(self, text: str) -> None:
        vlog(text)

    info = warning = error = debug


def fetch(url: str, cookies_from_browser: str = "") -> Post:
    """Look a post up. Raises PostError with the reason if that is not possible."""
    number = post_id(url)
    if not number:
        raise PostError("this is not a link to a post on X")
    try:
        # As a guest first: most posts need no login, and then the request
        # says nothing about who is asking.
        return parse(_request(number, []))
    except Unreachable:
        raise
    except PostError as guest_error:
        from grab.download import cookies_for
        with cookies_for(url, cookies_from_browser) as cookie_args:
            if not cookie_args:
                raise
            vlog(f"as a guest: {guest_error}")
            try:
                post = parse(_request(number, cookie_args))
            except PostError as e:
                vlog(f"with the saved login: {e}")
            else:
                return replace(post, needed_login=True)
        raise


def _request(number: str, cookie_args: list[str]) -> dict:
    """X's own description of a post. yt-dlp knows how to ask for it."""
    import yt_dlp
    from yt_dlp.utils import YoutubeDLError
    options = yt_dlp.parse_options(cookie_args).ydl_opts if cookie_args else {}
    options = {k: v for k, v in options.items() if k in ("cookiefile", "cookiesfrombrowser")}
    try:
        with yt_dlp.YoutubeDL({**options, "quiet": True, "logger": _Silent(), "socket_timeout": 20}) as ydl:
            site = ydl.get_info_extractor("Twitter")
            site.initialize()
            data = site._call_graphql_api(site._GRAPHQL_ENDPOINT, number)
            site._graphql_to_legacy(json.loads(json.dumps(data)), number)  # raises if X refuses the post
    except YoutubeDLError as e:
        raise _explained(str(e)) from e
    except (AttributeError, KeyError, TypeError) as e:
        raise PostError(f"X or yt-dlp changed how posts are read ({e})") from e
    return ((data or {}).get("tweetResult") or {}).get("result") or {}


def _explained(error: str) -> PostError:
    error = re.sub(r"\x1b\[[\d;]*m", "", error)
    error = re.sub(r"^(ERROR:\s*)?(\[\w+\]\s*)?(\d+:\s*)?", "", error).split(". Use --")[0].split("; please report")[0]
    if "429" in error:
        return Unreachable("X is getting too many requests right now, try again in a few minutes")
    if "Unable to download" in error and "HTTP Error" not in error:
        return Unreachable("X could not be reached")
    if any(word in error for word in ("NSFW", "authentic", "authorized", "logged", "login")):
        return PostError(f"X only shows this post to people who are logged in ({error})")
    return PostError(error)


# ---------------------------------------------------------------------------
# Understanding it
# ---------------------------------------------------------------------------

def _clean(text: object) -> str:
    """Text for one line, without control characters. Those include the ones
    that reverse the direction of the text, a way to disguise an address."""
    return " ".join("".join(c if c.isprintable() or c == "\u200d" else " " for c in str(text or "")).split())


def _address(text: object) -> str:
    return "".join(c for c in str(text or "") if c.isprintable() and not c.isspace())


def parse(result: dict, quoted: bool = False) -> Post:
    """Turn X's description of a post into a Post."""
    result = result.get("tweet") or result  # wrapped when X limits replies
    legacy = result.get("legacy") or {}
    if not legacy:
        raise PostError("this post does not exist, or X does not show it")
    person = ((result.get("core") or {}).get("user_results") or {}).get("result") or {}
    user = {**(person.get("core") or {}), **(person.get("legacy") or {})}
    inner = (legacy.get("retweeted_status_result") or {}).get("result")
    if inner:
        try:
            post = parse(inner)
        except PostError:
            pass  # the original is gone; show what the repost says
        else:
            return replace(post, reposted_by=_clean(user.get("name")))

    quote = None
    if not quoted:
        try:
            quote = parse((result.get("quoted_status_result") or {}).get("result") or {}, quoted=True)
        except PostError:
            pass  # nothing quoted, or it was deleted
    raw_card = _card_values(result.get("card"))
    card, card_media = _card(raw_card)
    media = [_media(m) for m in (legacy.get("extended_entities") or legacy.get("entities") or {}).get("media") or []]
    media = [m for m in media or card_media if m]
    try:
        time = datetime.strptime(legacy.get("created_at") or "", "%a %b %d %H:%M:%S %z %Y")
    except ValueError:
        time = None
    kind = user.get("verified_type") or (person.get("verification") or {}).get("verified_type")
    counts = {name: int(legacy.get(key) or 0) for name, key in (
        ("replies", "reply_count"), ("reposts", "retweet_count"), ("likes", "favorite_count"),
        ("bookmarks", "bookmark_count"))}
    counts["reposts"] += int(legacy.get("quote_count") or 0)
    if str(views := (result.get("views") or {}).get("count") or "").isdigit():
        counts["views"] = int(views)
    return Post(
        id=str(result.get("rest_id") or legacy.get("id_str") or ""),
        name=_clean(user.get("name")) or "unknown",
        handle=re.sub(r"\W", "", str(user.get("screen_name") or "")),
        parts=_text(result, legacy, quote),
        avatar=str(user.get("profile_image_url_https") or (person.get("avatar") or {}).get("image_url") or ""),
        square_avatar=person.get("profile_image_shape") == "Square",
        badge={"Business": "gold", "Government": "grey"}.get(kind) or ("blue" if person.get("is_blue_verified") else ""),
        time=time, lang=re.sub(r"[^\w-]", "", str(legacy.get("lang") or "")),
        reply_to=re.sub(r"\W", "", str(legacy.get("in_reply_to_screen_name") or "")),
        media=tuple(media), card=card if card_media or not media else None,
        poll=_poll(raw_card), quoted=quote, counts=counts)


_TOKEN_RE = re.compile(r"https?://t\.co/\w+|(?<![\w/&])(?:@\w{1,15}\b|#\w*[^\W\d]\w*|\$[A-Za-z]{1,6}\b)")


def _text(result: dict, legacy: dict, quote: Post | None) -> tuple[Part, ...]:
    # A long post has its beginning in the usual place and all of it here.
    note = ((result.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {}
    if note.get("text"):
        text, entities = note["text"], note.get("entity_set") or {}
    else:
        start = (legacy.get("display_text_range") or [0])[0]  # leaves out the names a reply starts with
        text, entities = html.unescape((legacy.get("full_text") or "")[start:]), legacy.get("entities") or {}
    links = {}
    for u in entities.get("urls") or []:
        short, full = _address(u.get("url")), _address(u.get("expanded_url") or u.get("url"))
        links[short] = Link(short, _address(u.get("display_url")) or full, full)
    # X puts the address of the post's own pictures at the end of the text.
    own = {m.get("url") for e in ("entities", "extended_entities") for m in (legacy.get(e) or {}).get("media") or []}

    parts: list[Part] = []
    position = 0
    for token in _TOKEN_RE.finditer(text):
        parts.append(Part(text[position:token.start()]))
        position, word = token.end(), token[0]
        if not word.startswith("http"):
            parts.append(Part(word, is_tag=True))
        elif word not in own:
            link = links.get(word) or Link(word, word.split("://")[1], word)
            parts.append(Part(link.shown, link))
    parts.append(Part(text[position:]))

    def blank(part: Part) -> bool:
        # The quoted post is shown below the text, so its address says nothing new.
        return not part.text.strip() or bool(quote and part.link and post_id(part.link.full) == quote.id)
    while parts and blank(parts[-1]):
        parts.pop()
    while parts and not parts[0].text.strip():
        parts.pop(0)
    if parts:
        parts[0] = Part(parts[0].text.lstrip(), parts[0].link, parts[0].is_tag)
        parts[-1] = Part(parts[-1].text.rstrip(), parts[-1].link, parts[-1].is_tag)
    return tuple(p for p in parts if p.text)


def _media(m: dict) -> Media | None:
    size, video = m.get("original_info") or {}, m.get("video_info") or {}
    width, height = size.get("width"), size.get("height")
    if not m.get("media_url_https") or not width or not height:
        return None
    files = sorted((v.get("bitrate") or 0, v["url"]) for v in video.get("variants") or []
                   if v.get("content_type") == "video/mp4" and v.get("url"))
    kind = {"photo": "photo", "animated_gif": "gif"}.get(m.get("type"), "video")
    return Media(kind, m["media_url_https"], width, height, _clean(m.get("ext_alt_text")),
                 (video.get("duration_millis") or 0) / 1000 or None, tuple(files))


def _card_values(card: dict | None) -> dict:
    values = ((card or {}).get("legacy") or {}).get("binding_values") or []
    return {v["key"]: (v.get("value") or {}).get("string_value") or (v.get("value") or {}).get("image_value")
            for v in values if v.get("key")}


def _card(values: dict) -> tuple[Card | None, list[Media]]:
    """The link preview, and the pictures or videos that come with it."""
    if values.get("unified_card"):
        return _unified_card(values["unified_card"])
    image = next((values[key] for key in (
        "summary_photo_image_large", "photo_image_full_size_large", "broadcast_thumbnail_large", "player_image_large",
        "thumbnail_image_large") if isinstance(values.get(key), dict) and values[key].get("url")), {})
    card = Card(_clean(values.get("title") or values.get("broadcast_title")),
                _clean(values.get("vanity_url") or values.get("domain")), str(image.get("url") or ""),
                image["width"] / image["height"] if image.get("width") and image.get("height") else 1.91)
    return (card if card.title or card.image else None), []


def _unified_card(text: str) -> tuple[Card | None, list[Media]]:
    try:
        data = json.loads(text)
        items = [c.get("data") or {} for c in (data.get("component_objects") or {}).values()]
        wanted = [i for item in items for i in [item.get("id"), *(e.get("id") for e in item.get("media_list") or [])]]
        entities = data.get("media_entities") or {}
        media = [_media(entities[i]) for i in wanted if i in entities]
        title = next((item["title"]["content"] for item in items if isinstance(item.get("title"), dict)
                      and item["title"].get("content")), "")
        site = next((d["data"]["url_data"]["vanity"] for d in (data.get("destination_objects") or {}).values()
                     if ((d.get("data") or {}).get("url_data") or {}).get("vanity")), "")
    except (ValueError, AttributeError, TypeError, KeyError):
        return None, []
    return (Card(_clean(title), _clean(site)) if title else None), [m for m in media if m]


def _poll(values: dict) -> tuple[tuple[str, int], ...]:
    return tuple((_clean(values[f"choice{i}_label"]), int(values.get(f"choice{i}_count") or 0))
                 for i in range(1, 5) if values.get(f"choice{i}_label"))


def main() -> None:
    import argparse

    from grab.config import load
    parser = argparse.ArgumentParser(prog="grab post", description="Show what a post on X says, with its full links")
    parser.add_argument("url")
    args = parser.parse_args()
    try:
        post = fetch(args.url, load().get("cookies_from_browser", ""))
    except PostError as e:
        raise SystemExit(f"error: {e}") from None
    print(json.dumps(post.to_dict(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
