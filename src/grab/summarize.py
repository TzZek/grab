"""Summarize transcript text via LLMs. Multi-backend via BACKENDS dict.

Backends:
  ollama             — local Ollama (default)
  anthropic          — Claude API
  openai             — OpenAI API
  openai-compatible  — any OpenAI-compatible API with custom base_url

Run directly: python -m grab.summarize transcript.txt --backend ollama --model llama3.2
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from grab import log, log_file, progress, vlog
from grab.util import add_folder_paths, parse_srt

DEFAULT_OLLAMA_MODEL = "llama3.2"  # when no summarize_model is configured

# About transcripts, depending on whether grab knows who is speaking.
_WITHOUT_SPEAKERS = """- The transcript is made by speech recognition and does not say who is speaking. Work that out from the context
  - A question, rumor, report or letter that an interviewer brings up is not a claim by the guest: say who it comes from
"""
_WITH_SPEAKERS = """- The transcript is made by speech recognition. Each paragraph starts with who is speaking
  - What an interviewer says, asks or has heard is not a claim by the guest: say who it comes from
"""

DEFAULT_PROMPT = """You are summarizing a video transcript into a thorough reference note.

Rules:
- Start with a 1-2 sentence TL;DR
- Then use "## Key Ideas" with bullet points for the main concepts
- Use "## Details" for supporting facts, names, numbers, examples
  - Be thorough — capture all significant points, not just the headline
- Use "## Resources" if any tools, links, books, or people are mentioned worth following up on
- The transcript is made by speech recognition and does not say who is speaking. Work that out from the context
  - A question, rumor, report or letter that an interviewer brings up is not a claim by the guest: say who it comes from
  - Leave out words and abbreviations that make no sense, they were probably misheard
- Do NOT repeat information across sections
- Do NOT include a heading for the note title (it's handled externally)
- Use markdown formatting: **bold** for emphasis, `code` for technical terms
- {length_hint}

{context}Transcript:
{text}"""

DEFAULT_PDF_PROMPT = """You are summarizing a document into a detailed reference note.

Rules:
- Start with a 1-2 sentence TL;DR
- Then use "## Key Points" with bullet points for the main arguments, findings, or provisions
- Use "## Details" for supporting facts, data, definitions, exceptions, and specifics
  - Be thorough — capture all significant details, not just the top-level points
  - For policy/legal documents, note specific requirements, thresholds, dates, and scope
  - For technical documents, note methodologies, parameters, and caveats
- Use "## Context" for background information, related documents, or historical context mentioned
- Use "## Resources" if any references, citations, or links are mentioned
- Do NOT repeat information across sections
- Do NOT include a heading for the note title (it's handled externally)
- Use markdown formatting: **bold** for emphasis, `code` for technical terms
- {length_hint}

{context}Document text:
{text}"""

DEFAULT_ARTICLE_PROMPT = """You are summarizing a web article into a detailed reference note.

Rules:
- Start with a 1-2 sentence TL;DR
- Then use "## Key Points" with bullet points for the main arguments or findings
- Use "## Details" for supporting facts, quotes, data, and specifics
  - Be thorough — capture all significant details, not just the headline
  - Include notable quotes, statistics, or examples from the article
- Use "## Context" for background info, related events, or historical context
- Use "## Resources" if any links, tools, people, or references are mentioned
- Do NOT repeat information across sections
- Do NOT include a heading for the note title (it's handled externally)
- Use markdown formatting: **bold** for emphasis, `code` for technical terms
- {length_hint}

{context}Article text:
{text}"""

DEFAULT_PODCAST_PROMPT = """You are summarizing a podcast episode transcript into a detailed reference note.

Rules:
- Start with a 1-2 sentence TL;DR of the episode
- Then use "## Key Ideas" with bullet points for the main topics discussed
- Use "## Details" for supporting points, stories, examples, and specifics
  - Be thorough — capture all significant discussion points
  - Note any disagreements, nuances, or caveats mentioned
- Use "## Quotes" for notable or memorable quotes from speakers (with attribution if possible)
- Use "## Resources" if any tools, books, links, or people are mentioned
- The transcript is made by speech recognition and does not say who is speaking. Work that out from the context
  - A question, rumor, report or letter that an interviewer brings up is not a claim by the guest: say who it comes from
  - Leave out words and abbreviations that make no sense, they were probably misheard
- Do NOT repeat information across sections
- Do NOT include a heading for the note title (it's handled externally)
- Use markdown formatting: **bold** for emphasis, `code` for technical terms
- {length_hint}

{context}Transcript:
{text}"""

_PROMPTS = {
    "video": DEFAULT_PROMPT,
    "document": DEFAULT_PDF_PROMPT,
    "article": DEFAULT_ARTICLE_PROMPT,
    "podcast": DEFAULT_PODCAST_PROMPT,
}


def get_default_prompt(content_type: str = "video", speakers: bool = False) -> str:
    """Return the default summarization prompt for a content type.

    speakers: the transcript says who is speaking.
    """
    prompt = _PROMPTS.get(content_type, DEFAULT_PROMPT)
    return prompt.replace(_WITHOUT_SPEAKERS, _WITH_SPEAKERS) if speakers else prompt


def model_settings(config: dict, backend: str | None = None, model: str | None = None) -> dict:
    """Which model writes, for summarize() and the backends. backend and model override the config."""
    return {"backend": backend or config.get("summarize_backend", "ollama"),
            "model": model or config.get("summarize_model", ""),
            "api_base": config.get("summarize_api_base", ""),
            "api_key": config.get("summarize_api_key", "")}


# Ollama sizes the KV cache from num_ctx, not from the prompt, and silently
# truncates anything past it. 32k covers a ~2.5 hour transcript; longer
# inputs bump it in _fit_num_ctx.
DEFAULT_NUM_CTX = 32768
MAX_NUM_CTX = 131072
_CHARS_PER_TOKEN = 3.5
_DESCRIPTION_MAX_CHARS = 1500


def _estimate_tokens(text: str) -> int:
    return int(len(text) / _CHARS_PER_TOKEN)


def _fit_num_ctx(prompt: str, num_ctx: int) -> int:
    """Grow num_ctx so the prompt plus a generous answer budget fits."""
    needed = _estimate_tokens(prompt) + 4096
    while num_ctx < needed and num_ctx < MAX_NUM_CTX:
        num_ctx *= 2
    if needed > num_ctx:
        log(f"warning: input (~{needed} tokens) exceeds num_ctx={num_ctx}; the model will truncate")
    return min(num_ctx, MAX_NUM_CTX)


def format_context(meta: dict | None) -> str:
    """Render source metadata as a block the LLM can use for names and spellings.

    Whisper mangles proper nouns (channel names, speakers, products) and the
    model has no way to recover them from the transcript alone. The sidecar
    metadata usually has the correct spellings.
    """
    if not meta:
        return ""
    lines = []
    title = meta.get("title")
    if title:
        lines.append(f"Title: {title}")
    author = meta.get("channel") or meta.get("uploader") or meta.get("author") or meta.get("show")
    if author:
        lines.append(f"Author/Channel: {author}")
    date = meta.get("upload_date") or meta.get("date")
    if date:
        date = str(date)
        if len(date) == 8 and date.isdigit():
            date = f"{date[:4]}-{date[4:6]}-{date[6:]}"
        lines.append(f"Published: {date}")
    site = meta.get("sitename") or meta.get("extractor_key")
    if site:
        lines.append(f"Site: {site}")
    desc = (meta.get("description") or "").strip()
    if desc:
        if len(desc) > _DESCRIPTION_MAX_CHARS:
            desc = desc[:_DESCRIPTION_MAX_CHARS].rsplit(" ", 1)[0] + " [...]"
        lines.append(f"Description:\n{desc}")
    tags = meta.get("tags")
    if isinstance(tags, list) and tags:
        lines.append("Source topics: " + ", ".join(str(t) for t in tags[:15]))
    chapters = meta.get("chapters")
    if isinstance(chapters, list) and chapters:
        from grab.util import format_duration
        chapter_lines = [f"  {format_duration(c.get('start_time'))} {c.get('title', '')}".rstrip()
                         for c in chapters[:40]]
        lines.append("Chapters:\n" + "\n".join(chapter_lines))
    if not lines:
        return ""
    return ("Source metadata (authoritative for names, spellings, and dates; "
            "the transcript below is machine-generated and may misspell them):\n"
            + "\n".join(lines) + "\n\n")


def length_hint(input_chars: int) -> str:
    """Size the requested summary to the source.

    A fixed 400-800 word target makes the model pad a three-paragraph
    article into fluff (or invent content it never saw). Roughly: a third
    of short sources, tapering to a tenth of long ones, capped at 1200.
    """
    words_in = max(1, input_chars // 6)
    if words_in < 300:
        lo, hi = 60, 150
    elif words_in < 1500:
        lo, hi = words_in // 4, words_in // 2
    elif words_in < 6000:
        lo, hi = 400, 800
    else:
        lo, hi = 700, 1200
    return (f"Aim for about {lo}-{hi} words. Cover every significant point without padding, "
            f"and never invent details that are not in the source; if the source is thin, keep the summary short.")


def render_prompt(template: str, text: str, context: str = "") -> str:
    """Fill a prompt template. Uses replace, not str.format, so braces in
    the transcript or in a user-supplied template cannot break rendering."""
    if "{context}" in template:
        template = template.replace("{context}", context)
    elif context:
        template = context + template
    template = template.replace("{length_hint}", length_hint(len(text)))
    return template.replace("{text}", text)


class SummaryError(RuntimeError):
    """Raised when the model output is not a usable summary."""


_JUNK_TOKEN_RE = re.compile(r"<unused\d+>|<\|[a-z_]+\|>|\ufffd")


def validate_summary(summary: str, input_chars: int) -> None:
    """Reject degenerate output before it reaches disk or the vault.

    A broken runtime (e.g. an Ollama server/client version mismatch) can
    make a model emit nothing but filler tokens; without this gate that
    garbage gets written into the Obsidian note as if it were a summary.
    """
    stripped = summary.strip()
    if not stripped:
        raise SummaryError("model returned an empty summary")
    junk = len(_JUNK_TOKEN_RE.findall(stripped))
    if junk and junk * 10 >= len(stripped.split()):
        raise SummaryError(f"model output is mostly filler/special tokens ({junk} found)")
    if input_chars > 2000 and len(stripped) < 200:
        raise SummaryError(f"summary is implausibly short ({len(stripped)} chars for {input_chars} chars of input)")
    words = stripped.split()
    if len(words) >= 50 and len(set(w.lower() for w in words)) < len(words) * 0.15:
        raise SummaryError("summary is degenerate (a few tokens repeated)")


_BANNED_TAGS = {
    "technology", "information", "analysis", "research", "discussion",
    "overview", "important", "update", "news", "general", "misc",
    "article", "video", "podcast", "summary", "document", "content",
    "introduction", "conclusion", "review", "report",
}

MAX_TAGS = 5
MAX_TAG_LEN = 50


def _tag_instruction(taxonomy: str) -> str:
    """Build the tag instruction to append to summarization prompts."""
    if taxonomy:
        taxonomy_clause = (
            f"Pick tags from this list: {taxonomy}. "
            "You may add 1 tag not on this list if the content clearly warrants it."
        )
    else:
        taxonomy_clause = "Choose tags that describe the main topics covered."
    return (
        f"\n\nAfter your summary, on the very last line, output exactly one line "
        f"starting with \"Tags:\" followed by 2-5 comma-separated lowercase topic tags.\n"
        f"{taxonomy_clause}\n"
        f"Do not include generic tags like \"article\", \"video\", \"summary\", or \"technology\". "
        f"Only topical/subject tags.\n"
        f"Example: Tags: kubernetes, container-security, supply-chain-attacks"
    )


def _normalize_tag(tag: str) -> str:
    """Normalize a tag: lowercase, strip, replace spaces/slashes with hyphens."""
    tag = tag.lower().strip().strip("#")
    tag = re.sub(r"[^a-z0-9-]", "-", tag)
    tag = re.sub(r"-+", "-", tag).strip("-")
    return tag[:MAX_TAG_LEN]


def _parse_tags_from_summary(text: str) -> tuple[str, list[str]]:
    """Extract Tags: line from LLM output. Returns (clean_summary, tags)."""
    lines = text.rstrip().split("\n")
    tags = []
    clean_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.lower().startswith("tags:"):
            raw = stripped[5:]
            for t in raw.split(","):
                normalized = _normalize_tag(t)
                if normalized and normalized not in _BANNED_TAGS and len(normalized) > 1:
                    tags.append(normalized)
        else:
            clean_lines.append(line)

    # Deduplicate preserving order, cap at MAX_TAGS
    seen = set()
    unique = []
    for t in tags:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    tags = unique[:MAX_TAGS]

    summary = "\n".join(clean_lines).rstrip()
    if tags:
        vlog(f"auto-tags: {', '.join(tags)}")
    return summary, tags


def _tags_from_summary(summary: str, taxonomy: str, backend: str, **kwargs) -> list[str]:
    """Pick tags from the taxonomy with the summary model. [] if that fails."""
    prompt = f"Read this summary.\n\n{summary[:6000]}\n\nDo not write a new summary.{_tag_instruction(taxonomy)}"
    try:
        _, tags = _parse_tags_from_summary(_quiet_call(backend, prompt=prompt, num_ctx=8192, **kwargs))
    except Exception as e:  # noqa: BLE001 - tags are optional; never fail the note over them
        log(f"warning: no tags ({e})")
        return []
    allowed = {_normalize_tag(t) for t in taxonomy.split(",")}
    return [t for t in tags if t in allowed]


TITLE_MAX_CHARS = 60

_TITLE_PROMPT = """Write a plain, accurate title for the {kind} summarized below.

The original title is: "{original}"
Original titles are often clickbait or vague. Yours must say what the {kind} actually covers, so that someone scanning a list of notes months later knows what is in it.

Rules:
- Aim for 30 to 50 characters. Never more than {max_chars}. One idea, not a list of three.
- Name the concrete subject. No hype, no questions, no "you", no exclamation marks, no emoji.
- Do not start with "How", "Why", "The Truth About", "A Guide to" or similar filler when a direct noun phrase works.
- Keep proper nouns from the content (tools, people, companies) when they are the subject.
- The summary comes from speech recognition, which misspells names. When a name also appears in the original title or channel, use that spelling.
- Do not invent anything that is not in the summary.
- Title Case. No quotes, no trailing period.
- If the original title is already plain and accurate, return it unchanged.

Reply with the title on a single line and nothing else.
{context}
SUMMARY:
{summary}
"""

_TITLE_JUNK_RE = re.compile(r"^(?:title|new title|suggested title)\s*[:\-]\s*", re.IGNORECASE)


def clean_title(raw: str, max_chars: int = TITLE_MAX_CHARS) -> str:
    """Reduce a model reply to a usable one-line title, or '' if it is not one.

    Models wrap titles in quotes or markdown, prepend "Title:", or add a
    second line of explanation. Anything still too long after cleanup is
    rejected rather than truncated: a cut-off title is worse than the original.
    """
    for line in raw.strip().splitlines():
        line = line.strip().strip("#*`").strip()
        if line:
            break
    else:
        return ""
    line = _TITLE_JUNK_RE.sub("", line).strip()
    line = line.strip("\"'\u201c\u201d\u2018\u2019").strip()
    line = re.sub(r"\s+", " ", line).rstrip(".")
    line = line.replace("\u2014", "-").replace("\u2013", "-")
    # Generous slack over the requested length; models overshoot by a word.
    if not line or len(line) > max_chars + 15 or len(line) < 4:
        return ""
    return line


def _quiet_call(backend: str, **kwargs) -> str:
    """Run a backend without its "summarizing..." line and token progress.

    The backends narrate to stderr as if writing the summary; for a
    one-line follow-up that reads as the summary being generated twice.
    """
    import contextlib
    import io
    with contextlib.redirect_stderr(io.StringIO()):
        return BACKENDS[backend](**kwargs)


def generate_title(
    summary: str,
    original_title: str = "",
    backend: str = "ollama",
    model: str = "",
    api_base: str = "",
    api_key: str = "",
    meta: dict | None = None,
    kind: str = "video",
    max_chars: int = TITLE_MAX_CHARS,
) -> str:
    """Ask the summarizer model for a descriptive title based on the summary.

    Returns '' when the model gives nothing usable, so callers keep the
    original. Works from the summary rather than the transcript: it is short,
    already distilled, and the model is still loaded from writing it.
    """
    if not summary.strip() or backend not in BACKENDS:
        return ""
    channel = (meta or {}).get("channel") or (meta or {}).get("uploader") or (meta or {}).get("show") or ""
    context = f"Channel: {channel}\n" if channel else ""
    prompt = _TITLE_PROMPT.format(
        kind=kind, original=original_title.replace('"', "'"), max_chars=max_chars,
        context=context, summary=summary.strip()[:6000],
    )
    log("generating descriptive title...")
    try:
        raw = _quiet_call(backend, prompt=prompt, model=model, api_base=api_base,
                          api_key=api_key, num_ctx=8192)
    except Exception as e:  # noqa: BLE001 - a title is optional; never fail the note over it
        log(f"warning: title generation failed ({e}); keeping original title")
        return ""
    title = clean_title(raw, max_chars)
    if len(title) > max_chars:
        # Models overshoot a character budget. One explicit shortening pass
        # works better than truncating, which cuts the title mid-thought.
        shorten = (f"Shorten this title to at most {max_chars} characters. Keep the main subject, "
                   f"drop secondary details. Title Case, no quotes. Reply with the title only.\n\n{title}")
        try:
            shorter = clean_title(_quiet_call(backend, prompt=shorten, model=model, api_base=api_base,
                                              api_key=api_key, num_ctx=2048), max_chars)
        except Exception:  # noqa: BLE001 - keep the first attempt
            shorter = ""
        if shorter and len(shorter) < len(title):
            title = shorter
        if len(title) > max_chars:
            title = ""
    if not title:
        vlog(f"title generation returned nothing usable: {raw[:80]!r}")
    return title


@dataclass
class SummaryInfo:
    summary: str
    source: str
    model: str
    input_chars: int
    path: str | None = None
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = {k: v for k, v in asdict(self).items() if v is not None}
        if not d.get("tags"):
            d.pop("tags", None)
        return add_folder_paths(d, "path")

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)


# ---------------------------------------------------------------------------
# Streaming progress
# ---------------------------------------------------------------------------

class _StreamProgress:
    """Live status line on stderr while an LLM streams tokens.

    A daemon thread refreshes a single carriage-return line every ~0.2s with
    elapsed time, token count, and tokens/sec. Before the first chunk arrives
    it shows a "warming up" tick so the user knows the model is loading
    rather than the process having hung. When stderr is not a TTY the live
    line is suppressed, but a single final summary line is still emitted so
    logs/CI output retain the timing record.
    """

    INTERVAL = 0.2

    def __init__(self) -> None:
        self.start = time.monotonic()
        self.tokens = 0
        self.chars = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._live = sys.stderr.isatty() or progress.for_ui()

    def begin(self) -> None:
        if self._live:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def update(self, text: str) -> None:
        if text:
            self.tokens += 1
            self.chars += len(text)

    def end(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        if self._live:
            progress.clear()
        elapsed = time.monotonic() - self.start
        if self.tokens > 0:
            rate = self.tokens / elapsed if elapsed > 0 else 0.0
            log(f"streamed: {self.tokens} tokens in {elapsed:.1f}s ({rate:.1f} tok/s)")

    def _loop(self) -> None:
        while not self._stop.wait(self.INTERVAL):
            self._render()

    def _render(self) -> None:
        elapsed = time.monotonic() - self.start
        if self.tokens == 0:
            msg = f"summarizing  loading the model  {elapsed:.0f}s"
        else:
            rate = self.tokens / elapsed if elapsed > 0 else 0.0
            msg = f"summarizing  {self.tokens} tokens  {rate:.1f} tok/s"
        progress.show(msg)


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

def _summarize_ollama(prompt: str, model: str, num_ctx: int = DEFAULT_NUM_CTX,
                      temperature: float | None = None, **_) -> str:
    try:
        import ollama
    except ImportError:
        raise RuntimeError("ollama not installed. Install: pip install ollama")
    model = model or DEFAULT_OLLAMA_MODEL
    log(f"summarizing with ollama ({model})...")
    stream_progress = _StreamProgress()
    stream_progress.begin()
    parts: list[str] = []
    try:
        stream = ollama.chat(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            stream=True,
            think=False,
            options={"num_ctx": num_ctx, **({} if temperature is None else {"temperature": temperature})},
        )
        for chunk in stream:
            content = chunk.get("message", {}).get("content", "")
            if content:
                parts.append(content)
                stream_progress.update(content)
    finally:
        stream_progress.end()
    return "".join(parts)


def _summarize_anthropic(prompt: str, model: str, **_) -> str:
    try:
        import anthropic
    except ImportError:
        raise RuntimeError("anthropic not installed. Install: pip install anthropic")
    model = model or "claude-sonnet-5-6"
    log(f"summarizing with anthropic ({model})...")
    client = anthropic.Anthropic()
    stream_progress = _StreamProgress()
    stream_progress.begin()
    parts: list[str] = []
    try:
        with client.messages.stream(
            # Thinking counts toward max_tokens, so leave room beyond the summary.
            model=model, max_tokens=16000,
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            for delta in stream.text_stream:
                if delta:
                    parts.append(delta)
                    stream_progress.update(delta)
    finally:
        stream_progress.end()
    return "".join(parts)


def _summarize_openai(prompt: str, model: str, **_) -> str:
    try:
        import openai
    except ImportError:
        raise RuntimeError("openai not installed. Install: pip install openai")
    model = model or "gpt-4o-mini"
    log(f"summarizing with openai ({model})...")
    client = openai.OpenAI()
    stream_progress = _StreamProgress()
    stream_progress.begin()
    parts: list[str] = []
    try:
        stream = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            stream=True,
        )
        for chunk in stream:
            delta = chunk.choices[0].delta.content or ""
            if delta:
                parts.append(delta)
                stream_progress.update(delta)
    finally:
        stream_progress.end()
    return "".join(parts)


def _summarize_openai_compatible(prompt: str, model: str, api_base: str = "", api_key: str = "", **_) -> str:
    try:
        import openai
    except ImportError:
        raise RuntimeError("openai not installed. Install: pip install openai")
    base_url = api_base or "http://localhost:8080/v1"
    model = model or "default"
    log(f"summarizing with openai-compatible ({base_url}, {model})...")
    client = openai.OpenAI(base_url=base_url, api_key=api_key or "not-needed")
    stream_progress = _StreamProgress()
    stream_progress.begin()
    parts: list[str] = []
    try:
        stream = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            stream=True,
        )
        for chunk in stream:
            delta = chunk.choices[0].delta.content or ""
            if delta:
                parts.append(delta)
                stream_progress.update(delta)
    finally:
        stream_progress.end()
    return "".join(parts)


# ---------------------------------------------------------------------------
# Main API
# ---------------------------------------------------------------------------

BACKENDS = {
    "ollama": _summarize_ollama,
    "anthropic": _summarize_anthropic,
    "openai": _summarize_openai,
    "openai-compatible": _summarize_openai_compatible,
}


def summarize(
    text: str,
    backend: str = "ollama",
    model: str = "",
    prompt: str = "",
    output_path: str | Path | None = None,
    api_base: str = "",
    api_key: str = "",
    taxonomy: str = "",
    auto_tags: bool = True,
    meta: dict | None = None,
    num_ctx: int = DEFAULT_NUM_CTX,
    tags_backend: str = "llm",
    tags_api_base: str = "",
    tags_model: str = "",
    tags_api_key: str = "",
    tags_threshold: float = 0.5,
) -> SummaryInfo:
    """Summarize text using the specified LLM backend.

    tags_backend: "llm" asks the summarizer for a trailing Tags: line (parsed
    from free text); "decision" asks a Jev/Kev-compatible decision model for a
    calibrated probability per taxonomy tag and falls back to "llm" if the
    decision endpoint is unavailable.
    """
    if not text.strip():
        raise ValueError("No text to summarize")
    if backend not in BACKENDS:
        raise ValueError(f"Unknown backend: {backend}. Available: {', '.join(BACKENDS.keys())}")

    template = prompt or DEFAULT_PROMPT
    use_decision_tags = auto_tags and tags_backend == "decision" and bool(taxonomy)
    if auto_tags and not use_decision_tags:
        template += _tag_instruction(taxonomy)

    context = format_context(meta)
    rendered = render_prompt(template, text, context)
    num_ctx = _fit_num_ctx(rendered, num_ctx)

    fn = BACKENDS[backend]
    raw_summary = fn(prompt=rendered, model=model, api_base=api_base, api_key=api_key, num_ctx=num_ctx)

    tags: list[str] = []
    if auto_tags and not use_decision_tags:
        summary, tags = _parse_tags_from_summary(raw_summary)
    else:
        summary = raw_summary.strip()

    validate_summary(summary, len(text))

    if use_decision_tags:
        from grab.tags import DecisionError, decide_tags
        try:
            tags = decide_tags(
                text=text, taxonomy=taxonomy, api_base=tags_api_base, model=tags_model,
                api_key=tags_api_key, threshold=tags_threshold, max_tags=MAX_TAGS,
                context=context,
            )
        except DecisionError as e:
            log(f"warning: decision tagger unavailable ({e}); asking the summary model for tags instead")
            tags = _tags_from_summary(summary, taxonomy, backend, model=model, api_base=api_base, api_key=api_key)

    if output_path:
        output_path = Path(output_path)
        output_path.write_text(summary)
        log_file("summary saved", output_path)

    return SummaryInfo(
        summary=summary, source=backend, model=model or "(default)",
        input_chars=len(text), path=str(output_path) if output_path else None,
        tags=tags,
    )


def summarize_file(
    input_path: str | Path,
    backend: str = "ollama",
    model: str = "",
    prompt: str = "",
    api_base: str = "",
    api_key: str = "",
) -> SummaryInfo:
    """Read a transcript file and summarize it."""
    input_path = Path(input_path)
    if not input_path.exists():
        raise FileNotFoundError(f"Input file not found: {input_path}")

    content = input_path.read_text()
    if input_path.suffix == ".srt":
        text = parse_srt(content)
    elif input_path.suffix == ".json":
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            data = {}
        text = data.get("text", content)
        from grab import speakers
        if speakers.people(data.get("segments")):
            text = speakers.spoken(data["segments"])
            prompt = prompt or get_default_prompt(speakers=True)
    else:
        text = content

    return summarize(
        text=text, backend=backend, model=model, prompt=prompt,
        output_path=input_path.with_suffix(".summary.md"),
        api_base=api_base, api_key=api_key,
    )


# ---------------------------------------------------------------------------
# Standalone CLI
# ---------------------------------------------------------------------------

def main() -> None:
    import argparse

    from grab.config import load as load_config
    config = load_config()
    parser = argparse.ArgumentParser(prog="grab-summarize", description="Summarize a transcript file")
    parser.add_argument("input", help="Transcript file (.txt, .srt, .json)")
    parser.add_argument("--backend", default=config.get("summarize_backend", "ollama"), choices=list(BACKENDS.keys()), help="LLM backend")
    parser.add_argument("--model", default=config.get("summarize_model", ""), help="Model name")
    parser.add_argument("--prompt", default=config.get("summarize_prompt", ""), help="Custom prompt (use {text} placeholder)")
    parser.add_argument("--api-base", default=config.get("summarize_api_base", ""), help="API base URL (for openai-compatible)")
    parser.add_argument("--api-key", default=config.get("summarize_api_key", ""), help="API key (for openai-compatible)")
    args = parser.parse_args()

    result = summarize_file(
        input_path=args.input, backend=args.backend, model=args.model,
        prompt=args.prompt, api_base=args.api_base, api_key=args.api_key,
    )
    print(result.to_json())


if __name__ == "__main__":
    main()
