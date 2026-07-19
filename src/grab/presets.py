"""Target presets for compression.

Each preset defines a max file size and optional encoding hints.
Run directly to list all presets: grab presets
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, asdict

MB = 1_048_576


@dataclass
class Preset:
    name: str
    max_bytes: int
    max_width: int = 1920
    max_height: int = 1080
    audio_bitrate_kbps: int = 128
    description: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


PRESETS: dict[str, Preset] = {
    "discord": Preset(
        name="discord",
        max_bytes=10 * MB,
        description="Discord free tier (10 MB)",
    ),
    "discord-nitro": Preset(
        name="discord-nitro",
        max_bytes=50 * MB,
        description="Discord Nitro (50 MB)",
    ),
    "telegram": Preset(
        name="telegram",
        max_bytes=50 * MB,
        description="Telegram (50 MB)",
    ),
    "email": Preset(
        name="email",
        max_bytes=25 * MB,
        description="Email attachment (25 MB)",
    ),
    "twitter": Preset(
        name="twitter",
        max_bytes=512 * MB,
        max_width=1920,
        max_height=1200,
        description="Twitter/X video upload (512 MB)",
    ),
}


# "8", "9.5", "25MB", "500KB", "1.5gb", with optional whitespace before the unit
_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(kb?|mb?|gb?)?\s*$", re.IGNORECASE)


def parse_size(text: str) -> int | None:
    """Parse a human file size into bytes. A bare number means megabytes.

    Accepts '8', '9.5', '25MB', '25M', '500KB', '1.5gb'. Returns None when
    the text is not a size (or is zero).
    """
    m = _SIZE_RE.match(str(text))
    if not m:
        return None
    value = float(m.group(1))
    unit = (m.group(2) or "m").lower()[0]
    factor = {"k": 1024, "m": MB, "g": 1024 * MB}[unit]
    return int(value * factor) or None


def resolve_preset(name_or_size: str) -> Preset:
    """Resolve a preset by name (case-insensitive) or parse as a file size."""
    key = str(name_or_size).strip().lower()
    if key in PRESETS:
        return PRESETS[key]

    size = parse_size(key)
    if size:
        from grab.util import human_size
        label = re.sub(r"\s+", "", key)
        if re.fullmatch(r"\d+(\.\d+)?", label):
            label += "mb"
        return Preset(
            name=f"custom-{label}",
            max_bytes=size,
            description=f"Custom target ({human_size(size)})",
        )

    import difflib
    close = difflib.get_close_matches(key, PRESETS.keys(), n=1)
    hint = f" Did you mean '{close[0]}'?" if close else ""
    raise ValueError(
        f"Unknown preset or size '{name_or_size}'.{hint}\n"
        f"  presets: {', '.join(PRESETS)}   (run 'grab presets' for sizes)\n"
        f"  sizes:   a number in MB or with a unit: -p 8, -p 25MB, -p 500KB"
    )


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="List compression size targets")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    args = parser.parse_args()

    if args.json:
        print(json.dumps({name: p.to_dict() for name, p in PRESETS.items()}, indent=2))
        return

    from grab.util import human_size
    width = max(len(name) for name in PRESETS)
    for name, p in PRESETS.items():
        print(f"  {name:<{width}}  {human_size(p.max_bytes):>8}  {p.description}")
    print()
    print("Use with:      grab <url> -p <preset>")
    print("Custom sizes:  grab <url> -p 8        (bare number = MB)")
    print("               grab <url> -p 25MB     (units: KB, MB, GB, e.g. 500KB, 1.5GB)")


if __name__ == "__main__":
    main()
