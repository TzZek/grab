"""Check that everything grab's configured pipeline depends on is present.

Run: grab doctor

Reads the current config and checks only what that config actually uses, so a
machine set up for download-only is not told to install a summarizer. Exits
non-zero when a required piece is missing. Ollama is the default summarizer, but
downloads work without it, so a missing one is only a warning.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from grab import config as grab_config

OK, WARN, FAIL = "ok", "warn", "FAIL"


def _http_json(url: str, timeout: float = 4.0) -> dict | list | None:
    import httpx
    try:
        r = httpx.get(url, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception:  # noqa: BLE001 - any failure means "not reachable"
        return None


def _http_up(url: str, timeout: float = 4.0) -> bool:
    import httpx
    try:
        httpx.get(url, timeout=timeout)
        return True
    except Exception:  # noqa: BLE001
        return False


def _youtube_login(cfg: dict) -> tuple[str, str, str]:
    """Look a public video up with the saved login and see if YouTube takes it."""
    import subprocess

    from grab.download import cookies_for, expired_cookies
    from grab.util import ytdlp_cmd
    url = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
    browser = cfg.get("cookies_from_browser") or ""
    try:
        with cookies_for(url, browser) as cookies:
            result = subprocess.run([*ytdlp_cmd(), "--simulate", "--no-playlist", *cookies, url],
                                    capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return WARN, "youtube login", "could not be checked: YouTube did not answer in time"
    if expired_cookies(result.stderr):
        return WARN, "youtube login", ("expired; public videos still work. "
                                       f"Log in to YouTube in {browser or 'your browser'}, "
                                       f"then run: grab cobalt cookies {browser or '<browser>'}")
    if result.returncode:
        reason = (result.stderr.strip().splitlines() or ["unknown error"])[-1]
        return WARN, "youtube login", f"could not be checked: {reason}"
    return OK, "youtube login", "accepted"


def _cobalt(cfg: dict) -> tuple[str, str, str]:
    """cobalt is started when a download needs it, so what counts is whether it could be."""
    api = cfg.get("cobalt_api") or os.environ.get("GRAB_COBALT_API")
    if api:
        return (OK, "cobalt", api) if _http_up(api) else (WARN, "cobalt", f"not reachable at {api}")
    without = "posts with photos on Instagram and X may come without some of them"
    if not shutil.which("docker"):
        return WARN, "cobalt", f"needs Docker, which is not installed; {without}"
    try:
        result = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"],
                                capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        return WARN, "cobalt", f"Docker does not answer; {without}"
    if result.returncode:
        reason = (result.stderr.strip().splitlines() or ["unknown error"])[-1]
        return WARN, "cobalt", f"Docker cannot be used ({reason}); {without}"
    return OK, "cobalt", "starts in Docker when a download needs it"


def _speakers() -> tuple[str, str, str]:
    from grab.speakers import find_program, model_path
    program, model = find_program(), model_path()
    if not program:
        return WARN, "speaker names", "NeMo-Speech not installed; transcripts will not say who is speaking (see docs/new-machine.md)"
    if not model.exists():
        return WARN, "speaker names", f"{model} missing (see docs/new-machine.md)"
    try:
        result = subprocess.run([program, "--version"], capture_output=True, text=True, timeout=10)
        problem = (result.stderr.strip().splitlines() or ["unknown error"])[-1] if result.returncode else ""
    except (OSError, subprocess.TimeoutExpired) as e:
        problem = str(e)
    return (WARN, "speaker names", f"{program} does not run: {problem}") if problem else (OK, "speaker names", program)


def run_checks(cfg: dict) -> list[tuple[str, str, str]]:
    """Return (status, name, detail) rows."""
    rows: list[tuple[str, str, str]] = []

    def add(status: str, name: str, detail: str) -> None:
        rows.append((status, name, detail))

    # --- download ---
    for tool, why in (("ffmpeg", "merging and compression"), ("ffprobe", "media probing")):
        path = shutil.which(tool)
        add(OK if path else FAIL, tool, path or f"not on PATH (needed for {why})")

    try:
        import yt_dlp.version
        add(OK, "yt-dlp", f"{yt_dlp.version.__version__} (bundled)")
    except ImportError:
        add(FAIL, "yt-dlp", "not importable; run: uv sync")

    runtime = next((rt for rt in ("deno", "node", "bun") if shutil.which(rt)), None)
    add(OK if runtime else WARN, "JS runtime",
        f"{runtime} (YouTube challenge solver)" if runtime
        else "none of deno/node/bun on PATH; YouTube formats may be missing")

    from grab.archive import find_chromium
    browser = find_chromium()
    add(OK if browser else WARN, "browser",
        browser or "no Chromium, Chrome or Brave; needed for pictures of X posts and PDF snapshots")

    out = Path(str(cfg.get("output_dir", ""))).expanduser()
    add(OK if out.is_dir() else WARN, "output_dir", f"{out}" + ("" if out.is_dir() else " (will be created on first use)"))

    add(*_cobalt(cfg))

    from grab.cobalt import COOKIES_PATH, has_login
    if COOKIES_PATH.exists():
        import json
        try:
            saved = json.loads(COOKIES_PATH.read_text())
            services = ", ".join(s for s in saved if has_login(s, saved[s]))
            age = int((time.time() - COOKIES_PATH.stat().st_mtime) / 86400)
            add(OK, "cookies.json", f"logins for {services or 'no site'} (saved {age} days ago)")
            if "youtube" in services:
                add(*_youtube_login(cfg))
        except ValueError:
            add(WARN, "cookies.json", "present but not valid JSON")
    else:
        add(WARN, "cookies.json", f"{COOKIES_PATH} missing; only public content will download")

    # --- transcription ---
    t_backend = cfg.get("transcribe_backend", "")
    t_model = cfg.get("transcribe_model", "")
    if t_backend == "whisper.cpp":
        binary = os.environ.get("WHISPER_CPP_BIN") or next(
            (shutil.which(n) for n in ("whisper-cli", "whisper-cpp", "whisper") if shutil.which(n)), None)
        add(OK if binary else FAIL, "whisper.cpp", binary or "whisper-cli not on PATH (see docs/new-machine.md)")
        model = Path(os.environ.get("WHISPER_CPP_MODEL",
                                    str(Path.home() / ".local/share/whisper.cpp" / f"ggml-{t_model}.bin")))
        add(OK if model.exists() else FAIL, "whisper model",
            str(model) if model.exists() else f"{model} missing; download ggml-{t_model}.bin")
    elif t_backend:
        add(OK, "transcription", f"{t_backend} ({t_model})")

    if str(cfg.get("speaker_names", "true")).lower() != "false":
        add(*_speakers())

    # --- summarization ---
    s_backend = cfg.get("summarize_backend", "")
    s_model = cfg.get("summarize_model", "")
    if s_backend == "ollama":
        host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        if not host.startswith("http"):
            host = f"http://{host}"
        tags = _http_json(f"{host}/api/tags")
        if tags is None:
            add(WARN, "ollama", f"not reachable at {host}; only summaries and notes need it. "
                                "Install it from https://ollama.com, or start it: systemctl start ollama")
        else:
            from grab.summarize import DEFAULT_OLLAMA_MODEL
            model = s_model or DEFAULT_OLLAMA_MODEL
            names = [m.get("name", "") for m in tags.get("models", [])]
            has = model in names or f"{model}:latest" in names
            add(OK if has else WARN, "ollama model",
                model if has else f"{model} not pulled; only summaries and notes need it. Run: ollama pull {model}")
    elif s_backend:
        add(OK, "summarization", f"{s_backend} ({s_model or 'default model'})")

    # --- tagging ---
    if str(cfg.get("auto_tags", "true")).lower() == "true" and cfg.get("tags_backend") == "decision":
        base = cfg.get("tags_api_base", "")
        model = cfg.get("tags_model", "")
        pulled = _http_json(f"{base.rstrip('/')}/api/tags") if base else None  # only Ollama has this
        if isinstance(pulled, dict):
            names = [m.get("name", "") for m in pulled.get("models", [])]
            has = model in names or f"{model}:latest" in names
            add(OK if has else WARN, "decision tagger",
                model if has else f"{model} not pulled, so the summary model picks the tags; run: ollama pull {model}")
        else:
            up = _http_up(base) if base else False
            add(OK if up else WARN, "decision tagger",
                base if up else f"not reachable at {base or '(unset)'}; the summary model picks the tags")

    # --- vault ---
    vault = cfg.get("obsidian_vault", "")
    if vault:
        vp = Path(str(vault)).expanduser()
        add(OK if vp.is_dir() else FAIL, "obsidian_vault", str(vp) if vp.is_dir() else f"{vp} does not exist")
    else:
        add(WARN, "obsidian_vault", "not set; --vault will not write notes")

    return rows


def main() -> None:
    cfg = grab_config.load()
    exists = grab_config.CONFIG_FILE.exists()
    print(f"config: {grab_config.CONFIG_FILE}" + ("" if exists else " (missing, using defaults)"))
    rows = run_checks(cfg)
    width = max(len(name) for _, name, _ in rows)
    for status, name, detail in rows:
        print(f"  [{status:^4}] {name:<{width}}  {detail}")
    failed = sum(1 for s, _, _ in rows if s == FAIL)
    warned = sum(1 for s, _, _ in rows if s == WARN)
    print(f"\n{len(rows) - failed - warned} ok, {warned} warnings, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
