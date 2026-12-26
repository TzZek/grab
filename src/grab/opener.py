"""Open a file in its default app, or show it in the file manager.

Run directly: python -m grab.opener [--folder] <file>
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


class OpenError(Exception):
    """Carries a message meant for the user."""


def _launch(*cmd: str) -> None:
    """Start a program that outlives grab and cannot write into its screen."""
    if not shutil.which(cmd[0]):
        raise OpenError(f"cannot open this here: {cmd[0]} is not installed")
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def _need_desktop() -> None:
    if sys.platform != "darwin" and not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        raise OpenError("there is no desktop to open this on")


def open_target(target: str | Path) -> None:
    """Open a file, folder, or URI with the default app."""
    if "://" not in str(target) and not Path(target).exists():
        raise OpenError(f"{Path(target).name} is no longer there")
    _need_desktop()
    _launch("open" if sys.platform == "darwin" else "xdg-open", str(target))


def show_in_folder(path: Path) -> None:
    """Open the file manager with the file selected, or just its folder."""
    if not path.exists():
        # Moved or deleted: the folder is still the place to look.
        open_target(path.parent)
        return
    _need_desktop()
    if sys.platform == "darwin":
        _launch("open", "-R", str(path))
        return
    if shutil.which("gdbus"):
        try:
            shown = subprocess.run(
                ["gdbus", "call", "--session", "--timeout", "5", "--dest", "org.freedesktop.FileManager1",
                 "--object-path", "/org/freedesktop/FileManager1",
                 "--method", "org.freedesktop.FileManager1.ShowItems", f"['{path.resolve().as_uri()}']", ""],
                capture_output=True, stdin=subprocess.DEVNULL, timeout=8)
            if shown.returncode == 0:
                return
        except (OSError, subprocess.TimeoutExpired):
            pass
    open_target(path.parent)


def main() -> None:
    args = sys.argv[1:]
    folder = "--folder" in args
    files = [a for a in args if a != "--folder"]
    if len(files) != 1:
        print("usage: python -m grab.opener [--folder] <file>", file=sys.stderr)
        sys.exit(1)
    try:
        (show_in_folder if folder else open_target)(Path(files[0]))
    except OpenError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
