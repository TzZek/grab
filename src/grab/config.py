"""Configuration management for grab.

Config file: ~/.config/grab/config.toml
Run directly: python -m grab.config show
              python -m grab.config set output_dir ~/Pictures/content
"""

from __future__ import annotations

import json
import sys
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
    # Vault note filenames: "<prefix> <title cut to note_title_max chars>".
    "note_summary_prefix": "SUM",
    "note_transcript_prefix": "TRAN",
    "note_title_max": "60",
    "auto_tags": "true",
    "auto_tags_taxonomy": "",
    "summarize_num_ctx": "32768",
    "tags_backend": "llm",
    "tags_api_base": "http://localhost:8009",
    "tags_model": "kev-latest",
    "tags_api_key": "",
    "tags_threshold": "0.5",
    "archive_articles": "false",
    "pdf_articles": "false",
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


def save(config: dict) -> None:
    """Write config dict to TOML, preserving any existing [profiles] tables."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    lines = []
    for key, value in config.items():
        if isinstance(value, dict):
            continue  # nested tables are emitted at the bottom
        lines.append(f"{_toml_key(key)} = {_toml_value(value)}")
    # Preserve [profiles] tables verbatim (we don't manage them via 'config set')
    profiles = load_profiles()
    for name, entries in profiles.items():
        if not isinstance(entries, dict):
            continue
        lines.append("")
        lines.append(f"[profiles.{_toml_key(name)}]")
        lines += [f"{_toml_key(k)} = {_toml_value(v)}" for k, v in entries.items()]
    CONFIG_FILE.write_text("\n".join(lines) + "\n")


def get(key: str) -> str:
    """Get a single config value."""
    config = load()
    if key not in config:
        raise KeyError(f"Unknown config key: {key}. Valid keys: {', '.join(DEFAULTS.keys())}")
    return config[key]


def set_value(key: str, value: str) -> None:
    """Set a single config value."""
    if key not in DEFAULTS:
        raise KeyError(f"Unknown config key: {key}. Valid keys: {', '.join(DEFAULTS.keys())}")
    config = load()
    config[key] = value
    save(config)


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: python -m grab.config show|set|get", file=sys.stderr)
        sys.exit(1)

    cmd = sys.argv[1]

    if cmd == "show":
        config = load()
        for key, value in config.items():
            print(f"{key} = {value}")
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
