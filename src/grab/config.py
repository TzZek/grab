"""Configuration management for grab.

Config file: ~/.config/grab/config.toml
Run directly: python -m grab.config show
              python -m grab.config set output_dir ~/Pictures/content
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import tomllib
from pathlib import Path

CONFIG_DIR = Path.home() / ".config" / "grab"
CONFIG_FILE = CONFIG_DIR / "config.toml"

DEFAULTS = {
    "output_dir": str(Path.home() / "Pictures" / "content"),
    "cobalt_api": "",
    "default_preset": "",
    "default_quality": "1080",
    "filename_template": "{source}_{title}_{date}",
    "cookies_from_browser": "",
    "transcribe_backend": "faster-whisper",
    "transcribe_model": "base",
    "transcribe_language": "",
    # Say who is speaking, if NeMo-Speech is installed (docs/new-machine.md).
    "speaker_names": "true",
    "summarize_backend": "ollama",
    "summarize_model": "",
    "summarize_prompt": "",
    "summarize_api_base": "http://localhost:8080/v1",
    "summarize_api_key": "",
    "obsidian_vault": "",
    "obsidian_folder": "reference/videos",
    "obsidian_pdf_folder": "reference/documents",
    "obsidian_article_folder": "reference/articles",
    "obsidian_podcast_folder": "reference/podcasts",
    # Replace clickbait video/podcast titles with a descriptive one generated
    # from the summary. The original stays in frontmatter and as an alias.
    "retitle_videos": "false",
    # Where transcript notes go; empty = same folder as the summary note.
    "obsidian_transcript_folder": "",
    # Start each paragraph of a transcript note with its time, linked to that
    # moment in the video where the site supports it.
    "transcript_timestamps": "true",
    # Vault note filenames: "<prefix> <title cut to note_title_max chars>".
    "note_summary_prefix": "SUM",
    "note_transcript_prefix": "TRAN",
    "note_title_max": "60",
    "auto_tags": "true",
    "auto_tags_taxonomy": "",
    "summarize_num_ctx": "32768",
    "tags_backend": "llm",
    "tags_api_base": "http://localhost:11434",
    "tags_model": "kev:9b-q8_0",
    "tags_api_key": "",
    "tags_threshold": "0.5",
    "archive_articles": "false",
    "pdf_articles": "false",
    # Look of the pictures of X posts: light, dark or omarchy (the current theme).
    "post_theme": "light",
    # Start the UI with the preview of X posts switched on.
    "post_preview": "false",
    "organize_by_type": "true",
    # Look up a video link as soon as it is in the UI. "false" waits until a
    # clip time is entered or the preview is opened.
    "auto_preview": "true",
}


def _read_raw() -> dict:
    """Read the raw TOML file (returns {} if missing)."""
    if not CONFIG_FILE.exists():
        return {}
    with open(CONFIG_FILE, "rb") as f:
        return tomllib.load(f)


def load() -> dict:
    """Load flat-scalar config from file, merged with defaults.

    Nested tables like [profiles.NAME] are excluded; use load_profiles().
    """
    config = dict(DEFAULTS)
    raw = _read_raw()
    for key, value in raw.items():
        if isinstance(value, dict):
            continue  # nested tables (e.g. [profiles]) handled separately
        config[key] = value
    # Expand ~ so the same config file works on machines with different homes.
    for key in ("output_dir", "obsidian_vault"):
        value = config.get(key)
        if isinstance(value, str) and value.startswith("~"):
            config[key] = str(Path(value).expanduser())
    return config


def output_subdir(config: dict, subfolder: str | None = None) -> Path:
    """output_dir, plus the per-type subfolder unless organize_by_type is off."""
    d = Path(config["output_dir"])
    if subfolder and str(config.get("organize_by_type", "true")).lower() != "false":
        d = d / subfolder
    return d


def default_output_dir(subfolder: str) -> Path:
    """Where the standalone subcommands save when no directory is given."""
    return output_subdir(load(), subfolder)


def _toml_value(value: object) -> str:
    """Render a value as TOML. JSON's string escapes are a subset of TOML's."""
    if isinstance(value, (bool, int, float)):
        return str(value).lower()
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return json.dumps(str(value), ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_key(key: str) -> str:
    bare = key.isascii() and key.replace("-", "").replace("_", "").isalnum()
    return key if bare else _toml_value(key)


def load_profiles() -> dict:
    """Load the [profiles.*] table from the config file.

    Returns a dict mapping profile name → dict of CLI flag values.
    Empty dict if no profiles defined.
    """
    raw = _read_raw()
    profiles = raw.get("profiles", {})
    return profiles if isinstance(profiles, dict) else {}


def _dump(values: dict, table: str = "") -> str:
    """Render a whole config file."""
    lines = [f"[{table}]"] if table else []
    lines += [f"{_toml_key(k)} = {_toml_value(v)}" for k, v in values.items() if not isinstance(v, dict)]
    text = "\n".join(lines) + "\n"
    for name, inner in values.items():
        if isinstance(inner, dict):
            text += "\n" + _dump(inner, f"{table}.{_toml_key(name)}" if table else _toml_key(name))
    return text


def _with_value(text: str, key: str, value: str) -> str:
    """The config file's text with one setting changed and the rest untouched."""
    lines = text.splitlines()
    end = next((i for i, line in enumerate(lines) if line.lstrip().startswith("[")), len(lines))
    setting = f"{key} = {_toml_value(value)}"
    for i, line in enumerate(lines[:end]):
        if re.match(rf"\s*{re.escape(key)}\s*=", line):
            comment = re.match(r"""[^=]*=\s*(?:"(?:[^"\\]|\\.)*"|'[^']*'|[^"'#\s]+)(\s*#.*)$""", line)
            lines[i] = setting + (comment[1] if comment else "")
            break
    else:
        while end and not lines[end - 1].strip():
            end -= 1
        lines.insert(end, setting)
    return "\n".join(lines) + "\n"


def _write(text: str) -> None:
    """Replace the config file in one step, readable only by the user: it can hold API keys."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    target = CONFIG_FILE.resolve()  # it may be a link into a dotfiles folder
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".config-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def get(key: str) -> str:
    """Get a single config value."""
    config = load()
    if key not in config:
        raise KeyError(f"Unknown config key: {key}. Valid keys: {', '.join(DEFAULTS.keys())}")
    return config[key]


def set_value(key: str, value: str) -> None:
    """Set a single config value, leaving the rest of the file as it is."""
    if key not in DEFAULTS:
        raise KeyError(f"Unknown config key: {key}. Valid keys: {', '.join(DEFAULTS.keys())}")
    wanted = {**_read_raw(), key: value}
    text = _with_value(CONFIG_FILE.read_text(encoding="utf-8") if CONFIG_FILE.exists() else "", key, value)
    try:
        understood = tomllib.loads(text) == wanted
    except tomllib.TOMLDecodeError:
        understood = False
    # A value spread over several lines cannot be replaced in place.
    _write(text if understood else _dump(wanted))


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: python -m grab.config show|set|get", file=sys.stderr)
        sys.exit(1)

    cmd = sys.argv[1]

    if cmd == "show":
        config = load()
        for key, value in config.items():
            print(f"{key} = {'(set)' if value and key.endswith('_api_key') else value}")
    elif cmd == "get" and len(sys.argv) == 3:
        print(get(sys.argv[2]))
    elif cmd == "set" and len(sys.argv) == 4:
        key, value = sys.argv[2], sys.argv[3]
        set_value(key, value)
        print(f"{key} = {value}")
    else:
        print("usage: python -m grab.config show|get <key>|set <key> <value>", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
