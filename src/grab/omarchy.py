"""The colors of the current Omarchy theme, for the pictures of posts.

A theme travels through grab as a short text made of its three main colors,
such as "omarchy-141d2b-a4b1cd-9fef00". That way a picture is known by the
colors it was drawn in, also after the desktop has moved on to another theme.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

NAME = "omarchy"
_FOLDERS = (".local/state/omarchy/current/theme", ".config/omarchy/current/theme")  # the second until Omarchy 3
# Themes come from anywhere and end up in a web page, so nothing but this is taken from them.
_COLOR = re.compile(r"(?:#|0x)?([0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?")
_WHITE, _BLACK = "ffffff", "000000"


def current() -> str | None:
    """The theme the desktop has now, or None without Omarchy."""
    for folder in _FOLDERS:
        try:
            found = tomllib.loads((Path.home() / folder / "colors.toml").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue

        def color(*names: str, colors: dict = found) -> str | None:
            matches = (_COLOR.fullmatch(str(colors.get(name, ""))) for name in names)
            return next((m[1].lower() for m in matches if m), None)

        back, text = color("background"), color("foreground")
        if back and text:
            return f"{NAME}-{back}-{text}-{color('accent', 'blue', 'color4') or text}"
    return None


def _mix(color: str, other: str, amount: float) -> str:
    """color with that part (0 to 1) of other in it."""
    pairs = ((int(c[i:i + 2], 16) for c in (color, other)) for i in (0, 2, 4))
    return "".join(f"{round(a + (b - a) * amount):02x}" for a, b in pairs)


def _light(color: str) -> float:
    parts = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    """From 1 (the same) to 21 (black on white)."""
    low, high = sorted((_light(a), _light(b)))
    return (high + 0.05) / (low + 0.05)


def _best_on(back: str) -> str:
    return max(_WHITE, _BLACK, key=lambda c: contrast(c, back))


def _readable(color: str, back: str, least: float) -> str:
    """color, moved towards white or black only as far as reading it on back takes."""
    steps = (_mix(color, _best_on(back), i / 20) for i in range(21))
    return next((c for c in steps if contrast(c, back) >= least), _best_on(back))


def css(theme: str) -> str:
    """The colors of the card for a text made by current()."""
    _, back, text, accent = theme.split("-")
    text = _readable(text, back, 7)
    colors = {
        "page": _mix(back, text, 0.1),
        "edge": accent,  # like the border of the active window
        "card": back,
        "text": text,
        "soft": _readable(_mix(text, back, 0.35), back, 4.5),
        "line": _mix(back, text, 0.2),
        "link": _readable(accent, back, 4.5),
        "fill": _mix(back, text, 0.09),
        "play": accent,
        "on-play": _best_on(accent),
    }
    return ":root { " + " ".join(f"--{name}: #{color};" for name, color in colors.items()) + " }"
