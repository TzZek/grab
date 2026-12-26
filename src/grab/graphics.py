"""Draw a video frame in the terminal, as sharp as the terminal allows.

kitty   real images, drawn wherever placeholder characters are (Ghostty, kitty)
sixel   real images, sent one text row at a time (foot, WezTerm, Konsole, ...)
blocks  2x3 coarse pixels per character, for terminals without images
"""

from __future__ import annotations

import base64
import math
import os
import re
import select
import sys
import time
import zlib
from dataclasses import dataclass, replace

KITTY, SIXEL, BLOCKS = "kitty", "sixel", "blocks"


@dataclass(frozen=True)
class Terminal:
    mode: str = BLOCKS
    cell: tuple[int, int] = (0, 0)  # width and height of a character in pixels


@dataclass(frozen=True)
class Box:
    """The area to fill, in terminal cells. background is 'rrggbb'."""
    cols: int
    rows: int
    background: str = "000000"
    mode: str = BLOCKS
    cell: tuple[int, int] = (0, 0)
    shrink: int = 1  # kitty only: send fewer pixels and let the terminal enlarge them

    @property
    def pixels(self) -> tuple[int, int]:
        w, h = (2, 3) if self.mode == BLOCKS else self.cell
        return self.cols * w // self.shrink, self.rows * h // self.shrink

    def for_playing(self) -> Box:
        """A box that can be redrawn many times a second."""
        if self.mode == BLOCKS:
            return self
        w, h = self.cell
        box = replace(self, cols=max(min(self.cols, self.rows * h * 16 // 9 // w), 1))
        if self.mode == KITTY:
            box = replace(box, shrink=math.ceil(math.sqrt(box.cols * w * box.rows * h / 400_000)))
        return box

    @property
    def pixel_aspect(self) -> float:
        """Width of one pixel relative to its height. A character is about
        twice as tall as wide, so its 2x3 blocks are 3:4."""
        return 0.75 if self.mode == BLOCKS else 1.0

    @property
    def frame_bytes(self) -> int:
        w, h = self.pixels
        # Sixel frames are one palette index per pixel, then 256 BGRA colours.
        return w * h + 1024 if self.mode == SIXEL else w * h * 3


# ---- what the terminal can do ------------------------------------------------

def _cell_size() -> tuple[int, int]:
    """Character size in pixels, or zeros if the terminal does not tell."""
    try:
        import fcntl
        import struct
        import termios
        rows, cols, width, height = struct.unpack(
            "HHHH", fcntl.ioctl(sys.__stderr__.fileno(), termios.TIOCGWINSZ, b"\0" * 8))
        return (width // cols, height // rows) if rows and cols else (0, 0)
    except (ImportError, OSError, ValueError, AttributeError):
        return 0, 0


def _ask(query: str, until: str, timeout: float) -> str:
    """Send a query to the terminal and return its reply."""
    import termios
    import tty
    fd = sys.__stdin__.fileno()
    before = termios.tcgetattr(fd)
    reply = b""
    try:
        tty.setcbreak(fd, termios.TCSANOW)
        os.write(sys.__stderr__.fileno(), query.encode())
        deadline = time.monotonic() + timeout
        while not re.search(until, reply.decode(errors="replace")):
            if not select.select([fd], [], [], max(deadline - time.monotonic(), 0))[0]:
                break
            reply += os.read(fd, 1024)
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, before)
    return reply.decode(errors="replace")


def detect() -> Terminal:
    """Find out how to draw. Must run before the UI starts reading the keyboard."""
    try:
        if not (sys.__stdin__.isatty() and sys.__stderr__.isatty()):
            return Terminal()
        # Name and image support first; every terminal answers the last one,
        # so its reply means there is nothing more to wait for.
        reply = _ask("\033[>q\033_Gi=1,s=1,v=1,a=q,t=d,f=24;AAAA\033\\\033[16t\033[c", r"\033\[\?[\d;]*c", 0.6)
    except (ImportError, OSError, ValueError, AttributeError):
        return Terminal()
    cell = _cell_size()
    if not all(cell) and (m := re.search(r"\033\[6;(\d+);(\d+)t", reply)):
        cell = int(m[2]), int(m[1])
    if not all(cell):
        return Terminal()
    # Others also answer the kitty query but cannot draw at placeholders.
    if "_Gi=1;OK" in reply and re.search(r"\033P>\|(ghostty|kitty)", reply, re.IGNORECASE):
        return Terminal(KITTY, cell)
    # tmux claims sixel support but drops an image as soon as anything else is
    # written on the same lines, and here there is always a border next to it.
    if "\033P>|tmux" in reply:
        return Terminal()
    features = re.search(r"\033\[\?([\d;]*)c", reply)
    if features and "4" in features[1].split(";")[1:]:
        return Terminal(SIXEL, cell)
    return Terminal()


def current_cell(terminal: Terminal) -> tuple[int, int]:
    """The character size now; zooming the font changes it."""
    cell = _cell_size()
    return cell if all(cell) else terminal.cell


# ---- blocks --------------------------------------------------------------------

def _sextant(bits: int) -> str:
    """Character for a 2x3 pattern; bit 0 is top left, bit 5 bottom right."""
    special = {0: " ", 21: "\u258c", 42: "\u2590", 63: "\u2588"}
    return special.get(bits) or chr(0x1FB00 + bits - 1 - (bits > 21) - (bits > 42))


_SEXTANTS = [_sextant(i) for i in range(64)]


def to_cells(frame: bytes, box: Box) -> list[list[tuple[str, int, int]]]:
    """Rows of (character, foreground, background), colours as 0xrrggbb."""
    import numpy as np
    px = np.frombuffer(frame, np.uint8).reshape(box.rows, 3, box.cols, 2, 3)
    px = px.transpose(0, 2, 1, 3, 4).reshape(-1, 6, 3).astype(np.int32)
    # Split each cell's six pixels in two along the channel that varies most.
    low, high = px.min(1), px.max(1)
    channel = (high - low).argmax(1)
    cell = np.arange(len(px))
    middle = (low[cell, channel] + high[cell, channel]) / 2
    on = px[cell, :, channel] > middle[:, None]
    count = on.sum(1)
    lit = (px * on[..., None]).sum(1)
    fg = lit // np.maximum(count, 1)[:, None]
    bg = (px.sum(1) - lit) // np.maximum(6 - count, 1)[:, None]
    shift = np.array([65536, 256, 1])
    bits = (on @ (1 << np.arange(6))).tolist()
    cells = [(_SEXTANTS[b], f, g) for b, f, g in zip(bits, (fg @ shift).tolist(), (bg @ shift).tolist())]
    return [cells[i:i + box.cols] for i in range(0, len(cells), box.cols)]


# ---- sixel ---------------------------------------------------------------------

def to_sixel(frame: bytes, box: Box) -> list[str]:
    """One self-contained sixel image per text row.

    Per row, so that redrawing part of the screen (a notification going away,
    say) also redraws the part of the picture it erased.
    """
    import numpy as np
    width, height = box.pixels
    cell_h = box.cell[1]
    index = np.frombuffer(frame, np.uint8, width * height).reshape(box.rows, cell_h, width)
    palette = np.frombuffer(frame, np.uint8, 1024, width * height).reshape(256, 4)
    colors = int(index.max()) + 1
    bands = -(-cell_h // 6)  # sixels are drawn in bands of six pixels
    # bits[row, band, color, x]: which of the six pixels have that colour.
    bits = np.zeros((box.rows * bands, colors, width), np.uint8)
    band_of, x = np.arange(box.rows)[:, None] * bands, np.arange(width)[None, :]
    for y in range(cell_h):
        bits[band_of + y // 6, index[:, y], x] |= 1 << (y % 6)
    band, color = np.nonzero(bits.any(2))
    lines = bits[band, color]

    # Run-length encode all lines at once: a run becomes "!<count><char>".
    starts = np.ones(lines.shape, bool)
    starts[:, 1:] = lines[:, 1:] != lines[:, :-1]
    line, begin = np.nonzero(starts)
    end = np.append(begin[1:], width)
    end[np.append(line[1:] != line[:-1], True)] = width
    count = end - begin
    char = (lines[line, begin] + 63).astype(np.uint8)
    out = np.zeros((len(line), 6), np.uint8)
    out[:, 5] = char
    short = count <= 3
    out[:, 4] = np.where(short & (count >= 2), char, 0)
    out[:, 3] = np.where(short & (count >= 3), char, 0)
    many = ~short
    out[many, 0] = ord("!")
    for column, unit in ((1, 1000), (2, 100), (3, 10), (4, 1)):
        digit = count[many] // unit
        out[many, column] = np.where(digit > 0, digit % 10 + 48, 0)
    # An empty stretch at the end of a line need not be written.
    out[(char == 63) & (end == width)] = 0
    ends = np.cumsum(np.count_nonzero(out, axis=1))
    data = out[out != 0].tobytes().decode("ascii")
    last_run = np.append(np.nonzero(line[1:] != line[:-1])[0], len(line) - 1)
    stops = ends[last_run].tolist()

    percent = (palette[:, 2::-1].astype(int) * 100 + 127) // 255
    define = [f"#{i};2;{r};{g};{b}" for i, (r, g, b) in enumerate(percent.tolist())]
    rows: list[list[str]] = [[] for _ in range(box.rows)]
    used: list[set[int]] = [set() for _ in range(box.rows)]
    at, previous = 0, (-1, -1)
    for b, c, stop in zip(band.tolist(), color.tolist(), stops):
        row, inner = divmod(b, bands)
        if row != previous[0]:
            rows[row].append("-" * inner)
        else:
            rows[row].append("-" * (inner - previous[1]) or "$")
        rows[row].append(f"#{c}{data[at:stop]}")
        used[row].add(c)
        at, previous = stop, (row, inner)
    return [f'\033P0;1q"1;1;{width};{cell_h}' + "".join(define[c] for c in sorted(used[r])) + "".join(rows[r]) + "\033\\"
            for r in range(box.rows)]


# ---- kitty ---------------------------------------------------------------------

_PLACEHOLDER = "\U0010eeee"
# The combining characters that stand for row 0, 1, 2, ... (kitty's
# rowcolumn-diacritics.txt). More rows than this are not drawn.
_ROW_MARKS = [chr(int(code, 16)) for code in """
0305 030D 030E 0310 0312 033D 033E 033F 0346 034A 034B 034C 0350 0351 0352 0357 035B 0363 0364 0365
0366 0367 0368 0369 036A 036B 036C 036D 036E 036F 0483 0484 0485 0486 0487 0592 0593 0594 0595 0597
0598 0599 059C 059D 059E 059F 05A0 05A1 05A8 05A9 05AB 05AC 05AF 05C4 0610 0611 0612 0613 0614 0615
0616 0617 0657 0658 0659 065A 065B 065D 065E 06D6 06D7 06D8 06D9 06DA 06DB 06DC 06DF 06E0 06E1 06E2
""".split()]


def to_kitty(frame: bytes, box: Box, image_id: int) -> str:
    """Escape codes that load the frame, to be shown where kitty_rows are."""
    width, height = box.pixels
    data = base64.b64encode(zlib.compress(frame, 1)).decode()
    chunks = [data[i:i + 4096] for i in range(0, len(data), 4096)]
    head = f"a=T,U=1,q=2,f=24,o=z,s={width},v={height},i={image_id},c={box.cols},r={box.rows},"
    return "".join(f"\033_G{head if i == 0 else ''}m={int(i < len(chunks) - 1)};{chunk}\033\\"
                   for i, chunk in enumerate(chunks))


def kitty_rows(box: Box) -> list[str]:
    """Placeholder text; the image to show is chosen by its text colour."""
    # Only the first cell names its row: the others count on from there.
    return [_PLACEHOLDER + _ROW_MARKS[row] + _PLACEHOLDER * (box.cols - 1) if row < len(_ROW_MARKS)
            else " " * box.cols for row in range(box.rows)]


def forget_kitty(image_id: int) -> str:
    return f"\033_Ga=d,d=I,q=2,i={image_id}\033\\"
