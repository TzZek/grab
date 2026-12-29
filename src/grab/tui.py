"""Interactive terminal UI. Every control maps to one CLI flag; the command
line it builds is shown live and executed through the regular CLI, so the
TUI can never do anything `grab <url> <flags>` cannot.

    grab            (bare, in a terminal)
    grab ui [url]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import shlex
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from contextlib import aclosing
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlparse

from rich.color import Color
from rich.segment import ControlType, Segment
from rich.style import Style
from rich.text import Text
from textual import events, on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.content import Content
from textual.message import Message
from textual.reactive import reactive
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    RichLog,
    Select,
    SelectionList,
    Static,
)
from textual.widgets.selection_list import Selection

from grab import graphics, omarchy, opener, preview
from grab.browser import BrowserError
from grab.clip import ClipRange, clock, parse_range, parse_time
from grab.detect import ARTICLE, IMAGE, MEDIA, PDF, PODCAST, detect_from_url
from grab.playlist import items_text
from grab.post import post_id
from grab.postcard import Drawings
from grab.presets import MB, PRESETS
from grab.progress import MARK

QUALITIES = ["max", "2160", "1440", "1080", "720", "480", "360"]
CONVERTS = ["jpg", "png", "webp"]
CUSTOM = "__custom__"

# Which option groups make sense for which detected content type. Unknown
# URLs show everything; the CLI auto-detects at run time anyway.
_GROUPS_FOR = {
    MEDIA: {"size", "video", "clip", "shape", "gif", "speech"},
    PODCAST: {"video", "speech"},
    IMAGE: {"size", "image"},
    PDF: {"speech"},
    ARTICLE: {"article", "speech"},
}
_ALL_GROUPS = {"size", "video", "clip", "shape", "gif", "image", "article", "speech"}


def clipboard_text() -> str:
    # The clipboard may hold an image or other binary (a screenshot, say);
    # ask for text where the tool allows it and never let decoding raise.
    for cmd in (["wl-paste", "--no-newline", "--type", "text/plain"],
                ["xclip", "-selection", "clipboard", "-o"], ["xsel", "-b"], ["pbpaste"]):
        if not shutil.which(cmd[0]):
            continue
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if out.returncode == 0:
            text = out.stdout.decode("utf-8", errors="replace").strip()
            if text and "\ufffd" not in text:
                return text
    return ""


def copy_to_clipboard(text: str) -> bool:
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "-b", "-i"], ["pbcopy"]):
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.run(cmd, input=text, text=True, timeout=2, check=True)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def _looks_like_url(text: str) -> bool:
    return "://" in text and " " not in text


def links_in(text: str) -> list[str]:
    """The links in a text that is nothing but links, else []."""
    parts = text.split()
    return parts if all("://" in part for part in parts) else []


def _local_file(uri: str) -> Path | None:
    parts = urlparse(uri)
    return Path(unquote(parts.path)) if parts.scheme == "file" else None


def clickable(line: str) -> tuple[Text, Path | None]:
    """Turn the links in a line of job output into things to click.

    Returns the text and the file it links to, if any. Only files and Obsidian
    notes are followed: other text in the output comes from the web.
    """
    parsed = Text.from_ansi(line)
    text, file = Text(parsed.plain), None
    for start, end, style in parsed.spans:
        uri = style.link if isinstance(style, Style) else None
        if not uri or not uri.startswith(("file://", "obsidian://")):
            continue
        text.stylize(Style(underline=True, meta={"@click": ("app.open", (uri,))}), start, end)
        file = _local_file(uri) or file
    if file:
        text.append("  ")
        text.append("[show in folder]", Style(underline=True, meta={"@click": ("app.show_in_folder", (str(file),))}))
    return text, file


class Toggle(Static, can_focus=True):
    """A one-line on/off control that is unambiguous at a glance:
    `[✓] audio only` in green when on, `[ ] audio only` dimmed when off.
    (The stock checkbox shows an X in both states, only dimmer when off.)"""

    DEFAULT_CSS = """
    Toggle { width: auto; height: 1; padding: 0 1; color: $text-muted; }
    Toggle.-on { color: $success; text-style: bold; }
    Toggle:focus { background: $accent 30%; }
    Toggle:hover { background: $boost; }
    """
    BINDINGS = [Binding("enter,space", "toggle", "Toggle", show=False)]
    value = reactive(False)

    class Changed(Message):
        def __init__(self, toggle: Toggle, value: bool) -> None:
            super().__init__()
            self.toggle = toggle
            self.value = value

        @property
        def control(self) -> Toggle:
            return self.toggle

    def __init__(self, label: str, value: bool = False, id: str | None = None) -> None:
        super().__init__(id=id)
        self.label = label
        self.value = value

    def render(self) -> str:
        return f"[{'✓' if self.value else ' '}] {self.label}"

    def watch_value(self, value: bool) -> None:
        self.set_class(value, "-on")
        self.post_message(self.Changed(self, value))

    def action_toggle(self) -> None:
        self.value = not self.value

    def on_click(self) -> None:
        self.value = not self.value


class UrlInput(Input):
    """The address field. Several links pasted at once all go in."""

    def _on_paste(self, event: events.Paste) -> None:
        links = links_in(event.text)
        if len(links) > 1:
            self.value = " ".join(links)
            self.cursor_position = len(self.value)
            event.stop()
            event.prevent_default()  # which would insert only the first line


class VideoList(SelectionList[int]):
    """The videos of a playlist, to pick from."""

    BINDINGS = [Binding("a", "all", "Pick all")]

    def action_all(self) -> None:
        if len(self.selected) == self.option_count:
            self.deselect_all()
        else:
            self.select_all()


@dataclass
class Job:
    """One run of the command line program."""
    argv: list[str]
    label: str
    number: int  # to tell jobs in the queue apart


class TimeInput(Input):
    """A time field whose value can be nudged with the arrow keys."""

    BINDINGS = [
        Binding("up", "step(1)", "1s later", show=False),
        Binding("down", "step(-1)", "1s earlier", show=False),
        Binding("shift+up", "step(10)", "10s later", show=False),
        Binding("shift+down", "step(-10)", "10s earlier", show=False),
    ]
    longest: float | None = None  # the video's length, once known
    when_empty = 0.0

    def action_step(self, seconds: int) -> None:
        try:
            now = parse_time(self.value) if self.value.strip() else self.when_empty
        except ValueError:
            return
        now = max(now + seconds, 0)
        self.value = clock(min(now, self.longest) if self.longest else now)
        self.cursor_position = len(self.value)


@lru_cache(65536)
def _cell_style(fg: int, bg: int) -> Style:
    return Style(color=Color.from_rgb(fg >> 16, fg >> 8 & 255, fg & 255),
                 bgcolor=Color.from_rgb(bg >> 16, bg >> 8 & 255, bg & 255))


class Picture(Widget):
    """Shows one video frame, or a line of text while there is none."""

    DEFAULT_CSS = """
    Picture { width: 1fr; height: 1fr; border: round $primary-darken-2; border-title-color: $text;
              border-subtitle-color: $text-muted; color: $text-muted; }
    """

    def __init__(self, id: str) -> None:
        super().__init__(id=id)
        self._lines: list[Strip] = []
        self.text = ""
        self.shown: object = None  # what the current picture is of, to not fetch it again
        # Two ids: the next picture loads while the current one stays visible.
        self._image_ids = [random.randrange(1 << 16, 1 << 24) for _ in range(2)]

    @property
    def box(self) -> graphics.Box:
        color = self.background_colors[1]
        terminal = self.app.terminal
        return graphics.Box(self.size.width, self.size.height, f"{color.r:02x}{color.g:02x}{color.b:02x}",
                            terminal.mode, graphics.current_cell(terminal))

    def _draw(self, frame: bytes, box: graphics.Box, indent: int) -> tuple[str, list[Strip]]:
        """Returns codes to send first, and the lines that make up the picture."""
        setup, blank = "", self.rich_style
        if box.mode == graphics.SIXEL:
            # Clear the cells, go back to where they start, draw over them.
            rows = [[Segment(" " * box.cols, blank),
                     Segment(f"\0337\033[{box.cols}D{sixel}\0338", None, [(ControlType.HOME,)])]
                    for sixel in graphics.to_sixel(frame, box)]
        elif box.mode == graphics.KITTY:
            self._image_ids.reverse()
            setup = graphics.to_kitty(frame, box, self._image_ids[0])
            style = blank + Style(color=Color.from_rgb(*self._image_ids[0].to_bytes(3, "big")))
            rows = [[Segment(row, style)] for row in graphics.kitty_rows(box)]
        else:
            rows = [[Segment(char, _cell_style(fg, bg)) for char, fg, bg in row]
                    for row in graphics.to_cells(frame, box)]
        margin = [Segment(" " * indent, blank)] if indent else []
        return setup, [Strip(margin + row, indent + box.cols) for row in rows]

    async def show(self, frame: bytes, box: graphics.Box, shown: object = None) -> None:
        indent = max((self.size.width - box.cols) // 2, 0)
        # In a thread: a large picture takes a few hundredths of a second.
        setup, self._lines = await asyncio.to_thread(self._draw, frame, box, indent)
        if setup and self.app._driver:
            self.app._driver.write(setup)
        self.text, self.shown = "", shown
        self.refresh()

    def say(self, text: str) -> None:
        self._lines, self.text, self.shown = [], text, None
        self.refresh()

    def on_unmount(self) -> None:
        if self.app.terminal.mode == graphics.KITTY and self.app._driver:
            self.app._driver.write("".join(map(graphics.forget_kitty, self._image_ids)))

    def render_line(self, y: int) -> Strip:
        if y < len(self._lines):
            return self._lines[y].extend_cell_length(self.size.width, self.rich_style)
        width = self.size.width
        text = textwrap.wrap(self.text, max(width - 2, 1))
        row = y - max((self.size.height - len(text)) // 2, 0)
        line = text[row] if 0 <= row < len(text) else ""
        return Strip([Segment(line.center(width), self.rich_style)])


class Card(Picture):
    """The post as it would be saved. A click opens it in full size."""

    DEFAULT_CSS = """
    Card { width: 2fr; }
    Card.-alone { width: 1fr; }
    """
    file: Path | None = None

    def on_click(self) -> None:
        if self.file:
            self.app.action_open(self.file.as_uri())


class GrabApp(App):
    TITLE = "grab"
    SUB_TITLE = "download, compress, transcribe, summarize"
    CSS = """
    Screen { layout: vertical; }
    #form { height: auto; padding: 1 1 0 1; }
    /* Striped rows with the focused row lit up: the eye can follow one
       setting across the line and always knows where the cursor is. */
    .row { height: 1; padding: 0 1; }
    .row.alt { background: $primary 12%; }
    .row:focus-within { background: $primary 35%; }
    .row > Label { width: 10; color: $text-muted; }
    .row > Label.sub { width: auto; margin-left: 2; }
    .row > * { margin-right: 1; }
    Input, Select { border: none; height: 1; padding: 0 1; background: $panel; }
    Input:focus, Select:focus { background: $accent 40%; }
    Select > SelectCurrent { border: none; padding: 0; height: 1; }
    Select.-set > SelectCurrent { color: $success; text-style: bold; }
    Select > SelectOverlay { width: 100%; }
    Input.short { width: 12; }
    Input.tiny { width: 6; }
    Input.path { width: 1fr; }
    Select { width: 30; }
    /* Room for every choice in a terminal of 80 columns. */
    .-narrow .row > * { margin-right: 0; }
    .-narrow .row > Label { width: 9; }
    .-narrow .row > Label.sub { width: auto; margin-left: 1; }
    .-narrow Select { width: 20; }
    .-narrow Input.short { width: 10; }
    #url { width: 1fr; }
    #kind { width: 10; content-align: center middle; color: $warning; text-style: bold; }
    #info { padding: 0 1 0 13; height: auto; max-height: 2; color: $text; display: none; }
    #info.-problem { color: $text-muted; }
    /* Written out in full, so that nothing has to be opened to see where it leads. */
    #links { padding: 0 1 0 13; height: auto; max-height: 5; overflow-y: auto; color: $warning; display: none; }
    #g-chapters { display: none; }
    #chapter { width: 1fr; max-width: 90; }
    #selected { padding: 0 2; margin-top: 1; height: 1; color: $success; text-style: bold; }
    #preview { padding: 0 2; height: 1; color: $text-muted; }
    /* The running job and the ones waiting behind it. */
    #status, #queue { padding: 0 2; height: auto; display: none; }
    #status { color: $warning; }
    #queue { max-height: 6; overflow-y: auto; color: $text-muted; }
    #videos { height: 1fr; min-height: 9; margin: 0 1; border: round $primary-darken-2; border-title-color: $text; display: none; }
    /* The mark is an X in both states; hide it on the videos that are not picked. */
    #videos > .selection-list--button { color: $panel; background: $panel; }
    #videos > .selection-list--button-highlighted { color: $panel; background: $panel; }
    #videos > .selection-list--button-selected, #videos > .selection-list--button-selected-highlighted {
        color: $success; background: $panel; text-style: bold; }
    #buttons { height: 1; padding: 0 1; margin: 1 0; }
    #buttons > Button { border: none; height: 1; min-width: 14; margin-right: 1; }
    /* Only there once a job has saved something. */
    #open, #folder { display: none; }
    #buttons.-saved > #open, #buttons.-saved > #folder { display: block; }
    /* The log only earns screen space while a job is producing output.
       Idle it is a 3-line status strip; ctrl+l toggles it by hand. */
    #log { height: 5; border: round $primary-darken-2; margin: 0 1; border-title-color: $text-muted; }
    #log.expanded { height: 1fr; min-height: 8; }
    /* Takes the log's place while open. */
    #frames { height: 1fr; min-height: 9; margin: 0 1; display: none; }
    #frame-pair { width: 3fr; }
    #frame-post, #frame-play { display: none; }
    /* At the top, so that messages do not cover the pictures. */
    ToastRack { dock: top; align: right top; }
    """
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (104, "-wide")]
    BINDINGS = [
        Binding("ctrl+r", "run", "Run"),
        Binding("ctrl+y", "copy", "Copy command"),
        # Priority: text fields use the same key for "cut" and would swallow it.
        Binding("ctrl+x", "cancel", "Cancel job", priority=True),
        Binding("ctrl+o", "open", "Open result", show=False),
        Binding("ctrl+t", "toggle_frames", "Preview"),
        Binding("ctrl+g", "play", "Play/stop"),
        Binding("ctrl+l", "toggle_log", "Log"),
        Binding("ctrl+shift+l", "clear_log", "Clear log", show=False),
        Binding("ctrl+q", "quit", "Quit"),
    ]

    def __init__(self, url: str = "", profiles: dict | None = None, config: dict | None = None,
                 terminal: graphics.Terminal | None = None) -> None:
        super().__init__()
        self.terminal = terminal or graphics.Terminal()
        self._initial_url = url
        self._profiles = profiles or {}
        self._config = config or {}
        self._proc: asyncio.subprocess.Process | None = None
        # The video last looked up for the preview: (target, lookup or result).
        self._lookup: tuple[str, asyncio.Task[preview.Source]] | None = None
        self._playing = False
        self._last_url = ""
        self._chapters: tuple[preview.Chapter, ...] = ()
        self._frames_dismissed = False
        self._saved: Path | None = None  # the last file a job reported
        self._list: preview.Playlist | None = None  # what the link turned out to be
        self._queue: list[Job] = []
        self._job: Job | None = None
        self._job_count = 0
        self._job_started = 0.0
        self._step = ""  # what the job last said about its progress
        self._cancelled = False
        self._quit_asked = False
        self._drawings = Drawings()
        self._desktop = omarchy.current()  # the colors of the desktop, None without Omarchy
        # The look of a post without anyone choosing one.
        usual = self._config.get("post_theme")
        self._usual_theme = usual if usual == "dark" or usual == omarchy.NAME and self._desktop else "light"
        self._may_have_video = True  # False once a post turned out to have none

    def format_title(self, title: str, sub_title: str) -> Content:
        return Content.assemble(title, (f"  {sub_title}", "dim"))

    # ---- layout --------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header()
        with Vertical(id="form"):
            with Horizontal(classes="row"):
                yield Label("URL")
                yield UrlInput(placeholder="paste one or more URLs (the clipboard is read automatically), or a file path to clip", id="url")
                yield Static("auto", id="kind")
            yield Static("", id="info", markup=False)
            yield Static("", id="links", markup=False)
            if self._profiles:
                with Horizontal(classes="row"):
                    yield Label("Profile")
                    yield Select([(name, name) for name in self._profiles], prompt="none", id="profile")

            with Horizontal(classes="row", id="g-post"):
                yield Label("Post")
                yield Toggle("preview", id="post-preview",
                             value=str(self._config.get("post_preview", "false")).lower() == "true")
                yield Toggle("picture", id="post")
                yield Toggle("GIF of the video", id="post-gif")
                yield Label("seconds", classes="sub", id="post-seconds-label")
                yield Input(placeholder="3", id="post-seconds", classes="tiny", type="number")

            with Horizontal(classes="row", id="g-post-look"):
                yield Label("")
                yield Toggle("dark mode", id="post-dark", value=self._config.get("post_theme") == "dark")
                yield Toggle("Omarchy theme", id="post-omarchy",
                             value=self._config.get("post_theme") == omarchy.NAME and self._desktop is not None)
                yield Toggle("full links", id="full-links")
                yield Toggle("save media", id="post-media")

            with Horizontal(classes="row", id="g-post-hide"):
                yield Label("Hide")
                yield Toggle("name and @", id="hide-name")
                yield Toggle("likes, shares and date", id="hide-stats")

            with Horizontal(classes="row", id="g-size"):
                yield Label("Size")
                yield Select(
                    [(f"{name}  {p.max_bytes // MB} MB", name) for name, p in PRESETS.items()]
                    + [("custom size", CUSTOM)],
                    prompt="no limit", id="preset",
                )
                yield Input(placeholder="25MB", id="preset-custom", classes="short")
                yield Toggle("keep original", id="keep")
                yield Toggle("never compress", id="no-compress")

            with Horizontal(classes="row", id="g-video"):
                yield Label("Video")
                yield Select([(q if q == "max" else f"{q}p", q) for q in QUALITIES], prompt="default quality", id="quality")
                yield Toggle("audio only (mp3)", id="audio-only")
                yield Toggle("download again", id="again")

            with Horizontal(classes="row", id="g-clip"):
                yield Label("Clip")
                yield Label("from", classes="sub")
                yield TimeInput(placeholder="12:30", id="clip-start", classes="short")
                yield Label("to", classes="sub")
                yield TimeInput(placeholder="13:45", id="clip-end", classes="short")
                yield Toggle("burn in captions", id="captions")

            with Horizontal(classes="row", id="g-chapters"):
                yield Label("Chapter")
                yield Select([], prompt="pick one to fill in the times", id="chapter")

            with Horizontal(classes="row", id="g-shape"):
                yield Label("Shape")
                yield Toggle("vertical, for Shorts and TikTok", id="vertical")
                yield Toggle("cut off the sides", id="vertical-crop")

            with Horizontal(classes="row", id="g-gif"):
                yield Label("GIF")
                yield Toggle("convert to GIF", id="gif")
                yield Label("fps", classes="sub")
                yield Input(placeholder="15", id="gif-fps", classes="tiny", type="integer")
                yield Label("width", classes="sub")
                yield Input(placeholder="480", id="gif-width", classes="tiny", type="integer")

            with Horizontal(classes="row", id="g-speech"):
                yield Label("Speech")
                yield Toggle("transcribe", id="transcribe")
                yield Toggle("summarize", id="summarize")
                yield Toggle("Obsidian note", id="vault")
                yield Label("language", classes="sub")
                yield Input(placeholder="auto", id="language", classes="tiny")

            with Horizontal(classes="row", id="g-article"):
                yield Label("Article")
                yield Toggle("archive.today", id="archive")
                yield Toggle("PDF snapshot", id="pdf")

            with Horizontal(classes="row", id="g-image"):
                yield Label("Image")
                yield Select([(c, c) for c in CONVERTS], prompt="keep format", id="convert")

            with Horizontal(classes="row", id="g-output"):
                yield Label("Save to")
                yield Input(placeholder=f"directory (default: {self._config.get('output_dir', '')})", id="dir", classes="path")
                yield Input(placeholder="exact file name (optional)", id="output", classes="path")

        # Both echo user input, where "[...]" is text and not markup.
        yield Static("", id="selected", markup=False)
        yield Static("", id="preview", markup=False)
        yield Static("", id="status", markup=False)
        yield Static("", id="queue", markup=False)
        with Horizontal(id="buttons"):
            yield Button("▶ Run  ctrl+r", id="run", variant="success")
            yield Button("Copy command  ctrl+y", id="copy")
            yield Button("Open  ctrl+o", id="open", variant="primary")
            yield Button("Show in folder", id="folder", variant="primary")
            yield Button("Quit  ctrl+q", id="quit")
        with Horizontal(id="frames"):
            yield Card(id="frame-post")
            with Horizontal(id="frame-pair"):
                yield Picture(id="frame-start")
                yield Picture(id="frame-end")
                yield Picture(id="frame-play")
        yield VideoList(id="videos")
        yield RichLog(id="log", wrap=True, markup=False, highlight=False)
        yield Footer()

    def on_mount(self) -> None:
        url = self._initial_url
        if not url:
            url = " ".join(links_in(clipboard_text()))
        self.query_one("#url", Input).value = url
        self.query_one("#preset-custom").display = False
        self._apply_kind(url)
        self._refresh_preview()
        self.query_one("#url").focus()
        for select in self.query(Select):
            self.watch(select, "expanded", self._redraw_pictures, init=False)
        log = self.query_one("#log", RichLog)
        log.border_title = "output"
        self.set_interval(1, self._show_status)
        self.query_one("#post-omarchy").display = self._desktop is not None
        if self._desktop:
            self.set_interval(1, self._follow_desktop)
        for number in (signal.SIGTERM, signal.SIGHUP):
            asyncio.get_running_loop().add_signal_handler(number, self._closed_from_outside)
        self.log_line("Ready. Tab moves between fields, space toggles, Enter or ctrl+r runs. Job output appears here.")

    # ---- state -> argv --------------------------------------------------

    def _sel(self, wid: str) -> str | None:
        try:
            select = self.query_one(f"#{wid}", Select)
        except Exception:
            return None
        return None if select.is_blank() else str(select.value)

    def _chk(self, wid: str) -> bool:
        return self.query_one(f"#{wid}", Toggle).value

    def _post_theme(self) -> str:
        return omarchy.NAME if self._chk("post-omarchy") else "dark" if self._chk("post-dark") else "light"

    def _chk_post(self, wid: str) -> bool:
        """A choice that is only there for posts on X, and for the GIF only if there is a video."""
        return self._visible("post") and self.query_one(f"#{wid}").display and self._chk(wid)

    def _inp(self, wid: str) -> str:
        return self.query_one(f"#{wid}", Input).value.strip()

    def _links(self) -> list[str]:
        """What is in the address field: one link or path, or several links."""
        text = self._inp("url")
        links = links_in(text)
        return links if len(links) > 1 else [text] if text else []

    def _items(self) -> str:
        """The videos picked from a playlist as an --items value, or ''."""
        if not self._list:
            return ""
        picked, known = self.query_one("#videos", VideoList).selected, len(self._list.entries)
        complete = known >= (self._list.total or known) and known < preview.LIST_LIMIT
        return "all" if complete and len(picked) == known else items_text(picked)

    def _clip_text(self) -> str:
        """The two time fields as a --clip value, or '' when both are empty."""
        start, end = self._inp("clip-start"), self._inp("clip-end")
        return f"{start or 0}-{end}" if start or end else ""

    def _clip(self) -> ClipRange | None:
        """The chosen range. Raises ValueError while it is incomplete or wrong."""
        text = self._clip_text() if self._visible("clip") else ""
        return parse_range(text) if text else None

    def _visible(self, group: str) -> bool:
        return self.query_one(f"#g-{group}").display

    def build_argv(self) -> list[str]:
        argv: list[str] = []
        profile = self._sel("profile")
        if profile:
            argv += ["--profile", profile]
        if self._chk_post("post-gif"):
            argv.append("--post-gif")
            if (seconds := self._inp("post-seconds")):
                argv += ["--post-gif-seconds", seconds]
        elif self._chk_post("post"):
            argv.append("--post")
        if self._chk_post("post"):
            if self._chk("full-links"):
                argv.append("--full-links")
            argv += [f"--{wid}" for wid in ("hide-name", "hide-stats") if self._chk(wid)]
            if self._chk("post-media"):
                argv.append("--post-media")
            if self._post_theme() != (self._config.get("post_theme") or "light"):
                argv += ["--post-theme", self._post_theme()]
        if self._visible("size"):
            preset = self._sel("preset")
            if preset == CUSTOM:
                preset = self._inp("preset-custom") or None
            if preset:
                argv += ["-p", preset]
            if self._chk("keep"):
                argv.append("--keep")
            if self._chk("no-compress"):
                argv.append("--no-compress")
        if self._visible("video"):
            if (q := self._sel("quality")):
                argv += ["-q", q]
            if self._chk("audio-only"):
                argv.append("-a")
            if self._chk("again"):
                argv.append("--again")
        if (items := self._items()):
            argv += ["--items", items]
        if self._visible("clip"):
            if (clip := self._clip_text()):
                argv.append(f"--clip={clip}")
            if self._chk("captions"):
                argv.append("--captions")
        if self._visible("shape") and (self._chk("vertical") or self._chk("vertical-crop")):
            argv.append("--vertical-crop" if self._chk("vertical-crop") else "--vertical")
        if self._visible("gif") and self._chk("gif"):
            argv.append("--gif")
            if (fps := self._inp("gif-fps")):
                argv += ["--gif-fps", fps]
            if (w := self._inp("gif-width")):
                argv += ["--gif-width", w]
        if self._visible("image") and (c := self._sel("convert")):
            argv += ["--convert", c]
        if self._visible("article"):
            if self._chk("archive"):
                argv.append("--archive")
            if self._chk("pdf"):
                argv.append("--pdf")
        if self._visible("speech"):
            if self._chk("vault"):
                argv.append("--vault")
            elif self._chk("summarize"):
                argv.append("--summarize")
            elif self._chk("transcribe"):
                argv.append("--transcribe")
            if (lang := self._inp("language")):
                argv += ["--language", lang]
        if (d := self._inp("dir")):
            argv += ["-d", d]
        if (o := self._inp("output")) and self.query_one("#output").display:
            argv += ["-o", o]
        return argv + self._links()

    def command_line(self) -> str:
        return "grab " + " ".join(shlex.quote(a) for a in self.build_argv())

    def selected_summary(self) -> str:
        """The current choices in plain words, so the state is readable
        without decoding flags."""
        parts: list[str] = []
        if (p := self._sel("profile")):
            parts.append(f"profile {p}")
        if self._chk_post("post"):
            parts.append({"dark": "dark ", omarchy.NAME: "Omarchy themed "}.get(self._post_theme(), "") + "picture of the post"
                         + (" with full links" if self._chk("full-links") else "")
                         + {(True, True): " without name, likes and date", (True, False): " without the name",
                            (False, True): " without likes and date"}.get((self._chk("hide-name"), self._chk("hide-stats")), ""))
            if self._chk_post("post-gif"):
                parts.append("GIF of the clip" if self._clip_text() else f"GIF of {self._inp('post-seconds') or 3} s")
            if self._chk("post-media"):
                parts.append("its video/photos")
        elif (self._visible("post") and not self._is_only_text()
              and not any(self._chk(wid) for wid in ("transcribe", "summarize", "vault"))):
            parts.append("only the video or photos of the post, without its text")
        if self._visible("size"):
            preset = self._sel("preset")
            if preset == CUSTOM:
                preset = self._inp("preset-custom")
            if preset:
                parts.append(f"max {PRESETS[preset].max_bytes // MB} MB" if preset in PRESETS else f"max {preset}")
            if self._chk("keep"):
                parts.append("keep original")
            if self._chk("no-compress"):
                parts.append("no compression")
        if self._visible("video"):
            if (q := self._sel("quality")):
                parts.append("max quality" if q == "max" else f"{q}p")
            if self._chk("audio-only"):
                parts.append("audio only")
            if self._chk("again"):
                parts.append("download again")
        if self._list:
            parts.append(f"{len(self.query_one('#videos', VideoList).selected)} of {len(self._list.entries)} videos")
        if self._visible("clip"):
            try:
                if (clip := self._clip()):
                    parts.append(f"only {clip.label}")
            except ValueError as e:
                parts.append(f"clip: {e}")
            if self._chk("captions"):
                parts.append("captions")
        if self._visible("shape") and (self._chk("vertical") or self._chk("vertical-crop")):
            parts.append("vertical, sides cut off" if self._chk("vertical-crop") else "vertical")
        if self._visible("gif") and self._chk("gif"):
            parts.append("GIF")
        if self._visible("image") and (c := self._sel("convert")):
            parts.append(f"convert to {c}")
        if self._visible("article"):
            if self._chk("archive"):
                parts.append("archive.today")
            if self._chk("pdf"):
                parts.append("PDF snapshot")
        if self._visible("speech"):
            if self._chk("vault"):
                parts.append("transcribe + summarize + Obsidian note")
            elif self._chk("summarize"):
                parts.append("transcribe + summarize")
            elif self._chk("transcribe"):
                parts.append("transcribe")
            if (lang := self._inp("language")):
                parts.append(f"language {lang}")
        if (d := self._inp("dir")):
            parts.append(f"into {d}")
        return "Selected: " + (", ".join(parts) if parts else "plain download (defaults)")

    def _refresh_preview(self) -> None:
        self.query_one("#selected", Static).update(self.selected_summary())
        self.query_one("#preview", Static).update("$ " + self.command_line())
        for select in self.query(Select):
            select.set_class(not select.is_blank(), "-set")

    def _apply_kind(self, url: str) -> None:
        links = links_in(url)
        kinds = {detect_from_url(link) for link in links or [url]} if url else set()
        kind = kinds.pop() if len(kinds) == 1 else None
        self.query_one("#kind", Static).update(f"{len(links)} links" if len(links) > 1 else kind or "auto")
        wanted = _GROUPS_FOR.get(kind, _ALL_GROUPS) if kind else _ALL_GROUPS
        # One clip time or file name does not fit several videos.
        single = len(links) < 2 and not self._list
        if not single:
            wanted = wanted - {"clip"}
        if not self._may_have_video:
            wanted = wanted - {"clip", "shape", "gif", "speech"}
        self.query_one("#output").display = single
        for group in _ALL_GROUPS:
            self.query_one(f"#g-{group}").display = group in wanted
        self.query_one("#g-post").display = bool(url) and all(map(post_id, links or [url]))
        self._show_post_options()

    def _is_only_text(self) -> bool:
        """Whether the link was looked up and leads to a post without video or photos."""
        task = self._lookup[1] if self._lookup else None
        found = task.result().post if task and task.done() and not task.cancelled() and not task.exception() else None
        return found is not None and not found.media

    def _show_post_options(self) -> None:
        for wid in ("#post-gif", "#post-seconds", "#post-seconds-label"):
            self.query_one(wid).display = self._may_have_video
        for wid in ("#g-post-look", "#g-post-hide"):
            self.query_one(wid).display = self._visible("post") and (self._chk("post") or self._chk("post-preview"))
        self.query_one("#post-media").display = self._chk("post")  # says nothing about the look
        self.query_one("#frame-post", Card).border_title = \
            "the post" if self._chk("post") or self._is_only_text() else 'only a preview: tick "picture" to save it'
        self._stripe_rows()

    def _stripe_rows(self) -> None:
        visible_rows = [row for row in self.query(".row") if row.display]
        for i, row in enumerate(visible_rows):
            row.set_class(i % 2 == 1, "alt")

    # ---- events -----------------------------------------------------------

    @on(Input.Changed, "#url")
    def _url_changed(self, event: Input.Changed) -> None:
        self._show_list(None)
        self._refresh_preview()
        self._show_details(None)
        url = event.value.strip()
        # Only links that are certainly to a video: anything else would be a
        # visit to a website just because its address was on the clipboard.
        auto = (str(self._config.get("auto_preview", "true")).lower() != "false"
                and detect_from_url(url) == MEDIA)
        # A paste arrives in one go, typing does not.
        pasted = abs(len(url) - len(self._last_url)) > 1
        if pasted and self._last_url:
            # Another video: the times and pictures were for the previous one.
            # Quietly, or the change would restart the preview below.
            with self.prevent(Input.Changed):
                self.query_one("#clip-start", TimeInput).value = ""
                self.query_one("#clip-end", TimeInput).value = ""
            self._refresh_preview()
            if not auto and self._frames_open:
                self._close_frames()
        self._last_url = url
        self._update_frames(settle=0 if pasted else 0.8, auto=auto)

    @on(Select.Changed, "#preset")
    def _preset_changed(self, event: Select.Changed) -> None:
        self.query_one("#preset-custom").display = event.value == CUSTOM
        self._refresh_preview()

    @on(Toggle.Changed, "#vault")
    def _vault_changed(self, event: Toggle.Changed) -> None:
        if event.value:
            self.query_one("#summarize", Toggle).value = True
        self._refresh_preview()

    @on(Toggle.Changed, "#summarize")
    def _summarize_changed(self, event: Toggle.Changed) -> None:
        if event.value:
            self.query_one("#transcribe", Toggle).value = True
        elif self.query_one("#vault", Toggle).value:
            self.query_one("#vault", Toggle).value = False
        self._refresh_preview()

    @on(Toggle.Changed, "#transcribe")
    def _transcribe_changed(self, event: Toggle.Changed) -> None:
        if not event.value and self.query_one("#summarize", Toggle).value:
            self.query_one("#summarize", Toggle).value = False
        self._refresh_preview()

    @on(Toggle.Changed, "#post-gif")
    def _post_gif_changed(self, event: Toggle.Changed) -> None:
        if event.value:
            self.query_one("#post", Toggle).value = True

    @on(Toggle.Changed, "#post")
    def _post_changed(self, event: Toggle.Changed) -> None:
        if not event.value:
            self.query_one("#post-gif", Toggle).value = False
        self._show_post_options()

    @on(Toggle.Changed, "#post-preview")
    def _post_preview_changed(self, event: Toggle.Changed) -> None:
        self._show_post_options()
        if not self._visible("post"):
            return
        if event.value:
            self._frames_dismissed = False
            self._open_frames()
            self._update_frames(settle=0)
        elif self._frames_open and self._may_have_video:
            self._update_frames(settle=0)  # the start and end of the video stay
        elif self._frames_open:
            self._close_frames()

    @on(Toggle.Changed, "#full-links")
    @on(Toggle.Changed, "#hide-name")
    @on(Toggle.Changed, "#hide-stats")
    @on(Toggle.Changed, "#post-dark")
    @on(Toggle.Changed, "#post-omarchy")
    def _post_look_changed(self, event: Toggle.Changed) -> None:
        other = {"post-dark": "#post-omarchy", "post-omarchy": "#post-dark"}.get(event.toggle.id or "")
        if other and event.value:
            self.query_one(other, Toggle).value = False  # one look at a time
        # Choosing how the picture looks means wanting it. Without this, what
        # is on the screen would not be what gets saved.
        if (self._post_theme() != self._usual_theme) if other else event.value:
            self.query_one("#post", Toggle).value = True
        if self.query_one("#frame-post").display:
            self._show_card()

    @on(Input.Changed, "#clip-start")
    @on(Input.Changed, "#clip-end")
    def _clip_changed(self) -> None:
        # Typing a time is a clear sign that seeing it would help. Opening
        # earlier would contact the site for every URL on the clipboard.
        if not self._frames_dismissed and self._clip_text():
            self._open_frames()
        chosen = self._sel("chapter")
        if chosen and self._chapter_times(int(chosen)) != (self._inp("clip-start"), self._inp("clip-end")):
            self.query_one("#chapter", Select).clear()  # changed by hand since
        self._update_frames()

    def _chapter_times(self, number: int) -> tuple[str, str]:
        chapter = self._chapters[number]
        return clock(chapter.start), clock(chapter.end)

    @on(Select.Changed, "#chapter")
    def _chapter_changed(self) -> None:
        if (chosen := self._sel("chapter")):
            start, end = self._chapter_times(int(chosen))
            self.query_one("#clip-start", TimeInput).value = start
            self.query_one("#clip-end", TimeInput).value = end

    @on(Input.Changed)
    @on(Select.Changed)
    @on(Toggle.Changed)
    def _any_changed(self) -> None:
        self._refresh_preview()

    @on(SelectionList.SelectedChanged, "#videos")
    def _videos_changed(self) -> None:
        self._refresh_preview()

    @on(Input.Submitted, "#url")
    def _url_submitted(self) -> None:
        self.action_run()

    @on(Button.Pressed, "#run")
    def _run_pressed(self) -> None:
        self.action_run()

    @on(Button.Pressed, "#copy")
    def _copy_pressed(self) -> None:
        self.action_copy()

    @on(Button.Pressed, "#open")
    def _open_pressed(self) -> None:
        self.action_open()

    @on(Button.Pressed, "#folder")
    def _folder_pressed(self) -> None:
        if self._saved:
            self.action_show_in_folder(str(self._saved))

    @on(Button.Pressed, "#quit")
    async def _quit_pressed(self) -> None:
        await self.action_quit()

    # ---- live preview -------------------------------------------------------

    @property
    def _frames_open(self) -> bool:
        return bool(self.query_one("#frames").display)

    def _show_pane(self, wanted: str) -> None:
        """The log, the pictures and the playlist take turns in the same place."""
        for name in ("log", "frames", "videos"):
            self.query_one(f"#{name}").display = name == wanted

    def _open_frames(self) -> None:
        self._show_pane("frames")

    def _close_frames(self) -> None:
        self.workers.cancel_group(self, "frames")
        self.workers.cancel_group(self, "card")
        self._show_pane("log")

    def _show_list(self, found: preview.Playlist | None) -> None:
        """Offer the videos of a playlist, or put the form back to one video."""
        videos = self.query_one("#videos", VideoList)
        if found or self._list:
            videos.clear_options()
        if self._list and not found and videos.display:
            self._show_pane("log")
        self._list = found
        self._apply_kind(self._inp("url"))
        if not found:
            return
        width = len(str(len(found.entries)))
        # Content, because a title may contain [brackets].
        videos.add_options([
            Selection(Content(f"{e.number:>{width}}  {clock(int(e.duration)) if e.duration else '':>7}  {e.title}"), e.number)
            for e in found.entries])
        videos.highlighted = 0
        videos.border_title = "space picks, a picks all, then ctrl+r"
        count = found.total or len(found.entries)
        shown = f"the first {len(found.entries)} are listed" if count > len(found.entries) else ""
        self._show_info("  \u00b7  ".join(filter(None, [found.title, f"{count} videos", shown])))
        self._show_pane("videos")
        if self.focused is self.query_one("#url"):
            videos.focus()
        self._refresh_preview()

    def _swap_pictures(self, playing: bool) -> None:
        self._playing = playing
        self.query_one("#frame-start").display = not playing
        self.query_one("#frame-end").display = not playing
        self.query_one("#frame-play").display = playing

    def _arrange(self, aspect: float) -> None:
        """Pictures side by side or stacked, whichever makes them larger."""
        pane = self.query_one("#frame-pair")
        width, height = pane.size
        # In character widths; a character is about twice as tall as wide.
        beside = min(width / 2 - 2, (height - 2) * 2 * aspect)
        stacked = min(width - 2, (height / 2 - 2) * 2 * aspect)
        pane.styles.layout = "vertical" if stacked > beside * 1.05 else "horizontal"

    def _target(self) -> str:
        """What to preview, or '' if there is nothing sensible yet."""
        url = self._inp("url")
        if not url or not (self._visible("clip") or self._visible("post")):
            return ""
        return url if _looks_like_url(url) or Path(url).expanduser().is_file() else ""

    async def _source(self, target: str) -> preview.Source:
        """Look the video up once and keep the answer, also when it is an error."""
        if self._lookup and self._lookup[0] != target:
            self._lookup[1].cancel()
            self._lookup = None
        if self._lookup is None:
            cookies = self._config.get("cookies_from_browser") or ""
            task = asyncio.create_task(preview.find_source(target, cookies))
            # Mark a failure as seen even if nobody waits for it any more.
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
            self._lookup = (target, task)
        # Shielded: another keystroke restarts the caller, not the lookup.
        return await asyncio.shield(self._lookup[1])

    def _show_info(self, text: str, problem: bool = False) -> None:
        info = self.query_one("#info", Static)
        info.update(text)
        info.display = bool(text)
        info.set_class(problem, "-problem")

    def _show_details(self, source: preview.Source | None) -> None:
        """Put what is known about the video in the form, or clear it."""
        length = source.duration if source else None
        start, end = self.query_one("#clip-start", TimeInput), self.query_one("#clip-end", TimeInput)
        start.longest = end.longest = length
        end.when_empty = length or 0.0
        start.placeholder, end.placeholder = ("0:00", clock(int(length))) if length else ("12:30", "13:45")

        chapters = source.chapters if source else ()
        if chapters != self._chapters:
            self._chapters = chapters
            width = len(clock(chapters[-1].start)) if chapters else 0
            # Content, because a title may contain [brackets].
            self.query_one("#chapter", Select).set_options(
                (Content(f"{clock(c.start):>{width}}  {c.title}  ({clock(round(c.end - c.start))})"), str(i))
                for i, c in enumerate(chapters))
            self.query_one("#g-chapters").display = bool(chapters)
            self._stripe_rows()
        self._show_info("  \u00b7  ".join(filter(None, [
            source.title, source.uploader, clock(int(length)) if length else "", source.date,
            f"up to {source.lines}p" if source.lines else "",
            source.extra, f"{len(chapters)} chapters" if chapters else ""])) if source else "")
        links = self.query_one("#links", Static)
        found = source.post.links if source and source.post else ()
        links.update("\n".join(f"link: {link.full}" + (f"  ({link.warning})" if link.warning else "") for link in found))
        links.display = bool(found)
        # Of sound there may still be something to cut or transcribe.
        self._may_have_video = not source or bool(source.location or source.duration)
        self._apply_kind(self._inp("url"))
        self._refresh_preview()
        card, only = self.query_one("#frame-post", Card), bool(source and source.post and not source.location)
        card.display = bool(source and source.post) and self._chk("post-preview")
        card.set_class(only, "-alone")
        self.query_one("#frame-pair").display = not only

    def _follow_desktop(self) -> None:
        """Redraw the post when the desktop gets another theme."""
        now = omarchy.current()  # nothing for a moment while Omarchy swaps them
        if now and now != self._desktop:
            self._desktop = now
            if any(t.value for t in self.query("#post-omarchy").results(Toggle)) and self.query_one("#frame-post").display:
                self._show_card()

    @work(exclusive=True, group="card")
    async def _show_card(self) -> None:
        """Show the post as it would be saved with the current choices."""
        source = self._lookup[1].result() if self._lookup and self._lookup[1].done() \
            and not self._lookup[1].cancelled() and not self._lookup[1].exception() else None
        card = self.query_one("#frame-post", Card)
        if not source or not source.post or not self._frames_open or not card.display:
            return
        theme = self._post_theme()
        look = (self._desktop or "light" if theme == omarchy.NAME else theme,
                *map(self._chk, ("full-links", "hide-name", "hide-stats")))
        await self._after_layout()
        box = card.box
        if box.cols < 1 or box.rows < 1 or card.shown == (source.post, look, box):
            return
        if not card._lines:
            card.say("drawing the post...")
        card.border_subtitle = "click: full size"
        try:
            card.file = await asyncio.to_thread(self._drawings.get, source.post, *look)
            await card.show(await preview.still(preview.Source(str(card.file)), 0, box), box, (source.post, look, box))
        except (BrowserError, preview.PreviewError, OSError) as e:
            card.file = None
            card.say(str(e))

    def _redraw_pictures(self) -> None:
        # Sixel rows are only drawn whole, so the part of a picture that was
        # under a menu does not come back by itself.
        for picture in self.query(Picture):
            self.call_after_refresh(picture.refresh)

    async def on_unmount(self) -> None:
        self.workers.cancel_group(self, "frames")
        await preview.cleaned_up()
        await asyncio.to_thread(self._drawings.remove)
        proc = self._proc
        self._signal_job(signal.SIGTERM)
        for _ in range(50):  # time to remove its temporary files
            if proc is None or proc.returncode is not None:
                return
            await asyncio.sleep(0.1)
        self._signal_job(signal.SIGKILL)

    def _closed_from_outside(self) -> None:
        # The terminal window is gone, so there may not be a regular exit.
        self._signal_job(signal.SIGTERM)
        self.exit()

    async def _after_layout(self) -> None:
        """Wait until pictures that were just shown know their size."""
        ready = asyncio.Event()
        self.call_after_refresh(ready.set)
        await ready.wait()

    @work(exclusive=True, group="frames")
    async def _update_frames(self, settle: float = 0.25, auto: bool = False) -> None:
        """Show the first and last picture of the chosen range.

        auto: look the video up even if the preview is closed, and open it.
        """
        if not self._frames_open and not auto:
            return
        self._swap_pictures(playing=False)
        first, last = self.query_one("#frame-start", Picture), self.query_one("#frame-end", Picture)
        await asyncio.sleep(settle)
        if auto and not await self._open_for_link():
            if self._frames_open:
                self._close_frames()
            return
        await self._after_layout()

        def say(text: str) -> None:
            first.border_title, last.border_title = "start", "end"
            first.say(text)
            last.say("")

        target = self._target()
        if not target:
            say("paste a video link or a file path first" if self._visible("clip") else "nothing to preview")
            return
        try:
            clip = self._clip() or ClipRange(0)
        except ValueError:
            return  # half-typed; the Selected line explains it
        try:
            if self._lookup is None or self._lookup[0] != target:
                say("looking up the video...")
            source = await self._source(target)
            self._show_details(source)
            if source.post:
                self._show_card()
            if not source.location:
                say(source.without_picture)
                return
            await self._after_layout()
            self._arrange(source.aspect)
            await self._after_layout()
            clip = clip.within(source.duration)
            end = preview.end_time(source, clip.end)
            first.border_title = f"start  {clock(clip.start)}"
            last.border_title = f"end  {clock(clip.end)}" if clip.end is not None else "end"
            first.border_subtitle = "arrows: 1s, with shift: 10s"
            last.border_subtitle = "ctrl+g plays"
            if end is None:
                last.say("this site does not say how long the video is")
            pictures = [(first, clip.start)] + ([(last, end)] if end is not None else [])
            await asyncio.gather(*(self._show_still(p, source, at) for p, at in pictures))
            if source.sharper and self.terminal.mode != graphics.BLOCKS:
                await asyncio.sleep(0.3)  # not while the times are still being changed
                await asyncio.gather(*(self._sharpen(p, source.sharper, at) for p, at in pictures))
        except preview.IsList as e:
            self._show_details(None)
            self._show_list(e.playlist)
        except preview.PreviewError as e:
            self._show_details(None)
            say(str(e))
        except ValueError as e:  # the times do not fit this video
            say(str(e))

    async def _open_for_link(self) -> bool:
        """Look up a link that was just entered. True if the preview is open for it."""
        if not self._target():
            return False
        for picture in self.query(Picture):
            picture.say("")
        self._show_info("looking up the video...", problem=True)
        try:
            source = await self._source(self._target())
        except preview.IsList as e:
            self._show_list(e.playlist)
            return False
        except preview.PreviewError as e:
            self._show_info(f"no preview: {e}", problem=True)
            return False
        self._show_details(source)
        if not (source.location or source.post and self._chk("post-preview")) or self._frames_dismissed:
            return False
        self._open_frames()
        return True

    async def _show_still(self, picture: Picture, source: preview.Source, at: float) -> None:
        box = picture.box
        if box.cols < 1 or box.rows < 1 or picture.shown == (source.found_at, at, box):
            return
        if not picture._lines:
            picture.say("the site releases this video in a few seconds..." if source.wait > 0.5 else "loading...")
        try:
            await picture.show(await preview.still(source, at, box), box)
        except preview.PreviewError as e:
            # Links to the video itself expire after a few hours.
            if source.is_expired:
                self._lookup = None
            picture.say(str(e))

    async def _sharpen(self, picture: Picture, source: preview.Source, at: float) -> None:
        """Replace a picture by a more detailed one. The first is good enough if that fails."""
        box, found_at = picture.box, self._lookup and self._lookup[1].result().found_at
        shown = (found_at, at, box)
        if picture.shown == shown or picture.text:
            return
        try:
            await picture.show(await preview.still(source, at, box), box, shown)
        except preview.PreviewError:
            pass

    @work(exclusive=True, group="frames")
    async def _play_frames(self) -> None:
        picture = self.query_one("#frame-play", Picture)
        self._swap_pictures(playing=True)
        picture.border_title, picture.border_subtitle = "loading...", "ctrl+g stops"
        picture.say("")
        await self._after_layout()
        try:
            clip = self._clip() or ClipRange(0)
            source = await self._source(self._target())
            self._show_details(source)
            if not source.location:
                raise preview.PreviewError(source.without_picture)
            clip = clip.within(source.duration)
            until = f" / {clock(clip.end)}" if clip.end is not None else ""
            box = picture.box.for_playing()
            async with aclosing(preview.play(source, clip.start, clip.end, box)) as frames:
                async for at, frame in frames:
                    picture.border_title = f"{clock(int(at))}{until}  (no sound)"
                    await picture.show(frame, box)
        except (preview.PreviewError, ValueError) as e:
            picture.border_title = "preview"
            picture.say(str(e))
            return
        self._update_frames(settle=0)

    def on_resize(self, event: events.Resize) -> None:
        if self.is_mounted and self._frames_open:
            self._update_frames()

    def action_toggle_frames(self) -> None:
        if self._list:
            self._show_pane("log" if self.query_one("#videos").display else "videos")
            return
        if self._visible("post") and not self._may_have_video:
            # The post itself is all there is to see here.
            self.query_one("#post-preview", Toggle).value = not self._frames_open
            return
        self._frames_dismissed = self._frames_open
        if self._frames_open:
            self._close_frames()
        else:
            if self._lookup and self._lookup[1].done() and self._lookup[1].exception():
                self._lookup = None  # reopening is a way to try again
            self._open_frames()
            self._update_frames(settle=0)

    def action_play(self) -> None:
        if self._playing and self._frames_open:
            self._update_frames(settle=0)
            return
        if not self._target():
            self.notify("paste a video link or a file path first", severity="error")
            return
        if not self._may_have_video:
            self.notify("there is no video in this post")
            return
        try:
            self._clip()
        except ValueError as e:
            self.notify(str(e), severity="error", markup=False)
            return
        self._frames_dismissed = False
        self._open_frames()
        self._play_frames()

    # ---- actions ----------------------------------------------------------

    def log_line(self, text: str | Text) -> None:
        self.query_one("#log", RichLog).write(text)

    def _log_output(self, line: str) -> None:
        text, file = clickable(line)
        if file and text.plain.startswith("saved"):
            self._saved = file
            self.query_one("#buttons").add_class("-saved")
        self.log_line(text)

    def action_open(self, uri: str = "") -> None:
        """Open a link from the log, or the last saved file."""
        target = (_local_file(uri) or uri) if uri else self._saved
        if target:
            self._hand_over(opener.open_target, target)
        else:
            self.notify("nothing has been saved yet")

    def action_show_in_folder(self, path: str) -> None:
        self._hand_over(opener.show_in_folder, Path(path))

    @work(thread=True)
    def _hand_over(self, action, target) -> None:
        # In a thread: starting the file manager can take a moment.
        try:
            action(target)
        except (opener.OpenError, OSError) as e:
            self.call_from_thread(self.notify, str(e), severity="error", markup=False)

    def action_clear_log(self) -> None:
        self.query_one("#log", RichLog).clear()

    def _set_log_expanded(self, expanded: bool) -> None:
        log = self.query_one("#log", RichLog)
        log.set_class(expanded, "expanded")
        log.border_title = "output (ctrl+l to collapse)" if expanded else "output (ctrl+l to expand)"
        log.scroll_end(animate=False)

    def action_toggle_log(self) -> None:
        if self.query_one("#videos").display:
            self._show_pane("log")
            self._set_log_expanded(True)
            return
        if self._frames_open:
            self._frames_dismissed = True
            self._close_frames()
            self._set_log_expanded(True)
            return
        self._set_log_expanded(not self.query_one("#log").has_class("expanded"))

    def action_copy(self) -> None:
        cmd = self.command_line()
        self.copy_to_clipboard(cmd)
        ok = copy_to_clipboard(cmd)
        self.notify("command copied" if ok else "copied via terminal (OSC 52)", timeout=2)

    def action_run(self) -> None:
        links = self._links()
        if not links:
            self.notify("paste a URL first", severity="error")
            self.query_one("#url").focus()
            return
        try:
            self._clip()
        except ValueError as e:
            self.notify(str(e), severity="error", markup=False)
            self.query_one("#clip-start").focus()
            return
        if self._list and not self._items():
            self.notify("pick the videos first (space picks one, a picks all)", severity="error")
            self._show_pane("videos")
            self.query_one("#videos").focus()
            return
        flags = self.build_argv()[:-len(links)]
        for link in links:
            self._job_count += 1
            self._queue.append(Job([*flags, link], self._label_for(link), self._job_count))
        if self._job is None:
            self._close_frames()
            self._set_log_expanded(True)
            self.query_one("#log").scroll_visible()
            self._work_through_queue()
        else:
            self._show_queue()
            self.notify(f"added to the queue ({len(self._queue)} waiting)")

    def _label_for(self, link: str) -> str:
        """The title behind a link if it has been looked up, else the link itself."""
        if self._list:
            return f"{self._list.title} ({self._items()})"
        if self._lookup and self._lookup[0] == link and (task := self._lookup[1]).done() \
                and not task.cancelled() and not task.exception() and task.result().title:
            return task.result().title
        return link.split("://")[-1].removeprefix("www.")

    def _signal_job(self, number: int) -> None:
        """Signal the running job and every program it started."""
        if self._proc is not None and self._proc.returncode is None:
            try:
                os.killpg(self._proc.pid, number)
            except ProcessLookupError:
                pass

    def action_cancel(self) -> None:
        if self._proc is None:
            if isinstance(self.focused, Input):
                self.focused.action_cut()
            else:
                self.notify("nothing is running")
            return
        if self._cancelled:
            return
        self._cancelled = True
        self._step = "stopping..."
        self._show_status()
        self._signal_job(signal.SIGTERM)
        proc = self._proc
        # It cleans up after itself, but must not be able to hang.
        self.set_timer(20, lambda: self._proc is proc and self._signal_job(signal.SIGKILL))

    async def action_quit(self) -> None:
        if self._job is not None and not self._quit_asked:
            self._quit_asked = True
            self.set_timer(5, lambda: setattr(self, "_quit_asked", False))
            self.notify("a job is still running. Quit again to stop it and leave", severity="warning")
            return
        self.exit()

    def action_unqueue(self, number: int) -> None:
        self._queue = [job for job in self._queue if job.number != number]
        self._show_queue()

    def action_clear_queue(self) -> None:
        self._queue.clear()
        self._show_queue()

    def _show_queue(self) -> None:
        def button(label: str, action: str, *args) -> tuple[str, Style]:
            return f"[{label}]", Style(underline=True, meta={"@click": (f"app.{action}", args)})
        text = Text(no_wrap=True, overflow="ellipsis")
        for i, job in enumerate(self._queue):
            text.append("\n" if i else "")
            text.append(*button("remove", "unqueue", job.number))
            text.append(f"  next: {job.label}" if i == 0 else f"        {job.label}")
        if len(self._queue) > 1:
            text.append("\n")
            text.append(*button("remove all", "clear_queue"))
        queue = self.query_one("#queue", Static)
        queue.update(text)
        queue.display = bool(self._queue)
        run = self.query_one("#run", Button)
        run.label = "\u25b6 Add to queue  ctrl+r" if self._job else "\u25b6 Run  ctrl+r"
        run.refresh(layout=True)  # a new label alone does not change the width

    def _show_status(self) -> None:
        status = next(iter(self.query("#status").results(Static)), None)
        if status is None:
            return  # the timer can go off once more while the UI is closing
        status.display = self._job is not None
        if self._job:
            running = clock(int(time.monotonic() - self._job_started))
            name = textwrap.shorten(self._job.label, 60, placeholder="...") or self._job.label[:60]
            status.update("   ".join(filter(None, [f"\u25b6 {name}", running, self._step])))

    @work(group="jobs")
    async def _work_through_queue(self) -> None:
        try:
            while self._queue:
                self._job = self._queue.pop(0)
                self._job_started, self._step, self._cancelled = time.monotonic(), "", False
                self._show_queue()
                self._show_status()
                await self._execute(self._job.argv)
        finally:
            self._job = None
            if self.is_running:
                self._show_queue()
                self._show_status()

    async def _execute(self, argv: list[str]) -> None:
        self.log_line("")
        self.log_line("$ " + "grab " + " ".join(shlex.quote(a) for a in argv))
        env = dict(os.environ, NO_COLOR="1", GRAB_LINKS="1", GRAB_PROGRESS="1", PYTHONUNBUFFERED="1")
        try:
            self._proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "grab.cli", *argv,
                # Its regular output is a description of the result for scripts.
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                env=env, limit=2 ** 20,
                process_group=0,  # so that cancelling reaches the programs it starts
            )
            assert self._proc.stderr is not None
            while True:
                line = await self._proc.stderr.readline()
                if not line:
                    break
                text = line.decode(errors="replace").rstrip("\n").split("\r")[-1]
                if text.startswith(MARK):
                    if not self._cancelled:
                        self._step = text[1:]
                        self._show_status()
                elif text.strip():
                    self._log_output(text)
            rc = await self._proc.wait()
            if self._cancelled:
                self.log_line("[cancelled]")
                self.notify("cancelled" + (", going on with the next one" if self._queue else ""))
            else:
                self.log_line(f"[done, exit {rc}]" if rc else "[done]")
                self.notify("finished" if rc == 0 else f"failed (exit {rc})",
                            severity="information" if rc == 0 else "error")
        except Exception as e:  # noqa: BLE001 - surface anything in the log pane
            self._signal_job(signal.SIGTERM)
            self.log_line(f"[error] {e}")
        finally:
            if self.is_running:
                self._proc = None


def main() -> None:
    from grab.config import load as load_config
    from grab.config import load_profiles
    parser = argparse.ArgumentParser(prog="grab ui", description="Interactive UI for grab")
    parser.add_argument("url", nargs="?", default="", help="URL to prefill")
    args = parser.parse_args()
    GrabApp(url=args.url, profiles=load_profiles(), config=load_config(), terminal=graphics.detect()).run()


if __name__ == "__main__":
    main()
