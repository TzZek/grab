"""Check that everything grab's configured pipeline depends on is present.

Run: grab doctor

Reads the current config and checks only what that config actually uses, so a
machine set up for download-only is not told to install a summarizer. Exits
non-zero when a required piece is missing.
"""

from __future__ import annotations

import os
import shutil
import sys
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

    out = Path(str(cfg.get("output_dir", ""))).expanduser()
    add(OK if out.is_dir() else WARN, "output_dir", f"{out}" + ("" if out.is_dir() else " (will be created on first use)"))

    from grab.cobalt import COOKIES_PATH
    if COOKIES_PATH.exists():
        import json
        try:
            services = ", ".join(json.loads(COOKIES_PATH.read_text()).keys())
            add(OK, "cookies.json", services or "empty")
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
        add(OK if binary else FAIL, "whisper.cpp", binary or "whisper-cli not on PATH (see README: whisper.cpp)")
        model = Path(os.environ.get("WHISPER_CPP_MODEL",
                                    str(Path.home() / ".local/share/whisper.cpp" / f"ggml-{t_model}.bin")))
        add(OK if model.exists() else FAIL, "whisper model",
            str(model) if model.exists() else f"{model} missing; download ggml-{t_model}.bin")
    elif t_backend:
        add(OK, "transcription", f"{t_backend} ({t_model})")

    # --- summarization ---
    s_backend = cfg.get("summarize_backend", "")
    s_model = cfg.get("summarize_model", "")
    if s_backend == "ollama":
        host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        if not host.startswith("http"):
            host = f"http://{host}"
        tags = _http_json(f"{host}/api/tags")
        if tags is None:
            add(FAIL, "ollama", f"not reachable at {host}; start it: systemctl start ollama")
        else:
            names = [m.get("name", "") for m in tags.get("models", [])]
            has = (not s_model) or s_model in names or f"{s_model}:latest" in names
            add(OK if has else FAIL, "ollama model",
                s_model if has else f"{s_model} not pulled; run: ollama pull {s_model}")
    elif s_backend:
        add(OK, "summarization", f"{s_backend} ({s_model or 'default model'})")

    # --- tagging ---
    if str(cfg.get("auto_tags", "true")).lower() == "true" and cfg.get("tags_backend") == "decision":
        base = cfg.get("tags_api_base", "")
        up = _http_up(base) if base else False
        add(OK if up else WARN, "decision tagger",
            base if up else f"not reachable at {base or '(unset)'}; tags will be skipped (see contrib/kev.service)")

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
