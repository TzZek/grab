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
import shlex
import shutil
import subprocess
import sys

from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    RichLog,
    Select,
    Static,
)

from grab.detect import ARTICLE, IMAGE, MEDIA, PDF, PODCAST, detect_from_url
from grab.presets import MB, PRESETS

QUALITIES = ["max", "2160", "1440", "1080", "720", "480", "360"]
CONVERTS = ["jpg", "png", "webp"]
CUSTOM = "__custom__"

# Which option groups make sense for which detected content type. Unknown
# URLs show everything; the CLI auto-detects at run time anyway.
_GROUPS_FOR = {
    MEDIA: {"size", "video", "gif", "speech"},
    PODCAST: {"video", "speech"},
    IMAGE: {"size", "image"},
    PDF: {"speech"},
    ARTICLE: {"article", "speech"},
}
_ALL_GROUPS = {"size", "video", "gif", "image", "article", "speech"}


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
    #url { width: 1fr; }
    #kind { width: 10; content-align: center middle; color: $warning; text-style: bold; }
    #selected { padding: 0 2; margin-top: 1; height: 1; color: $success; text-style: bold; }
    #preview { padding: 0 2; height: 1; color: $text-muted; }
    #buttons { height: 1; padding: 0 1; margin: 1 0; }
    #buttons > Button { border: none; height: 1; min-width: 14; margin-right: 1; }
    /* The log only earns screen space while a job is producing output.
       Idle it is a 3-line status strip; ctrl+l toggles it by hand. */
    #log { height: 5; border: round $primary-darken-2; margin: 0 1; border-title-color: $text-muted; }
    #log.expanded { height: 1fr; min-height: 8; }
    """
    BINDINGS = [
        Binding("ctrl+r", "run", "Run"),
        Binding("ctrl+y", "copy", "Copy command"),
        Binding("ctrl+x", "cancel", "Cancel job"),
        Binding("ctrl+l", "toggle_log", "Expand/collapse log"),
        Binding("ctrl+shift+l", "clear_log", "Clear log", show=False),
        Binding("ctrl+q", "quit", "Quit"),
    ]

    def __init__(self, url: str = "", profiles: dict | None = None, config: dict | None = None) -> None:
        super().__init__()
        self._initial_url = url
        self._profiles = profiles or {}
        self._config = config or {}
        self._proc: asyncio.subprocess.Process | None = None

    # ---- layout --------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header()
        with Vertical(id="form"):
            with Horizontal(classes="row"):
                yield Label("URL")
                yield Input(placeholder="paste a URL (the clipboard is read automatically)", id="url")
                yield Static("auto", id="kind")
            if self._profiles:
                with Horizontal(classes="row"):
                    yield Label("Profile")
                    yield Select([(name, name) for name in self._profiles], prompt="none", id="profile")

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
        with Horizontal(id="buttons"):
            yield Button("▶ Run  ctrl+r", id="run", variant="success")
            yield Button("Copy command  ctrl+y", id="copy")
            yield Button("Quit  ctrl+q", id="quit")
        yield RichLog(id="log", wrap=True, markup=False, highlight=False)
        yield Footer()

    def on_mount(self) -> None:
        url = self._initial_url
        if not url:
            clip = clipboard_text()
            if _looks_like_url(clip):
                url = clip
        self.query_one("#url", Input).value = url
        self.query_one("#preset-custom").display = False
        self._apply_kind(url)
        self._refresh_preview()
        self.query_one("#url").focus()
        log = self.query_one("#log", RichLog)
        log.border_title = "output"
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

    def _inp(self, wid: str) -> str:
        return self.query_one(f"#{wid}", Input).value.strip()

    def _visible(self, group: str) -> bool:
        return self.query_one(f"#g-{group}").display

    def build_argv(self) -> list[str]:
        argv: list[str] = []
        profile = self._sel("profile")
        if profile:
            argv += ["--profile", profile]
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
        if (o := self._inp("output")):
            argv += ["-o", o]
        url = self._inp("url")
        if url:
            argv.append(url)
        return argv

    def command_line(self) -> str:
        return "grab " + " ".join(shlex.quote(a) for a in self.build_argv())

    def selected_summary(self) -> str:
        """The current choices in plain words, so the state is readable
        without decoding flags."""
        parts: list[str] = []
        if (p := self._sel("profile")):
            parts.append(f"profile {p}")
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
        kind = detect_from_url(url) if url else None
        self.query_one("#kind", Static).update(kind or "auto")
        wanted = _GROUPS_FOR.get(kind, _ALL_GROUPS) if kind else _ALL_GROUPS
        for group in _ALL_GROUPS:
            self.query_one(f"#g-{group}").display = group in wanted
        visible_rows = [row for row in self.query(".row") if row.display]
        for i, row in enumerate(visible_rows):
            row.set_class(i % 2 == 1, "alt")

    # ---- events -----------------------------------------------------------

    @on(Input.Changed, "#url")
    def _url_changed(self, event: Input.Changed) -> None:
        self._apply_kind(event.value.strip())
        self._refresh_preview()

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

    @on(Input.Changed)
    @on(Select.Changed)
    @on(Toggle.Changed)
    def _any_changed(self) -> None:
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

    @on(Button.Pressed, "#quit")
    def _quit_pressed(self) -> None:
        self.exit()

    # ---- actions ----------------------------------------------------------

    def log_line(self, text: str) -> None:
        self.query_one("#log", RichLog).write(text)

    def action_clear_log(self) -> None:
        self.query_one("#log", RichLog).clear()

    def _set_log_expanded(self, expanded: bool) -> None:
        log = self.query_one("#log", RichLog)
        log.set_class(expanded, "expanded")
        log.border_title = "output (ctrl+l to collapse)" if expanded else "output (ctrl+l to expand)"
        log.scroll_end(animate=False)

    def action_toggle_log(self) -> None:
        self._set_log_expanded(not self.query_one("#log").has_class("expanded"))

    def action_copy(self) -> None:
        cmd = self.command_line()
        self.copy_to_clipboard(cmd)
        ok = copy_to_clipboard(cmd)
        self.notify("command copied" if ok else "copied via terminal (OSC 52)", timeout=2)

    def action_run(self) -> None:
        if self._proc is not None:
            self.notify("a job is already running (ctrl+x cancels)", severity="warning")
            return
        if not self._inp("url"):
            self.notify("paste a URL first", severity="error")
            self.query_one("#url").focus()
            return
        self._execute(self.build_argv())

    def action_cancel(self) -> None:
        if self._proc is None:
            self.notify("nothing is running")
            return
        self._proc.terminate()
        self.log_line("[cancelled]")

    @work(exclusive=True)
    async def _execute(self, argv: list[str]) -> None:
        run_btn = self.query_one("#run", Button)
        run_btn.disabled = True
        self._set_log_expanded(True)
        self.query_one("#log").scroll_visible()
        self.log_line("")
        self.log_line("$ " + "grab " + " ".join(shlex.quote(a) for a in argv))
        env = dict(os.environ, NO_COLOR="1", PYTHONUNBUFFERED="1")
        try:
            self._proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "grab.cli", *argv,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=env,
            )
            assert self._proc.stdout is not None
            while True:
                line = await self._proc.stdout.readline()
                if not line:
                    break
                # The CLI redraws progress with carriage returns; keep the last state.
                text = line.decode(errors="replace").rstrip("\n").split("\r")[-1]
                if text.strip():
                    self.log_line(text)
            rc = await self._proc.wait()
            self.log_line(f"[done, exit {rc}]" if rc else "[done]")
            self.notify("finished" if rc == 0 else f"failed (exit {rc})",
                        severity="information" if rc == 0 else "error")
        except Exception as e:  # noqa: BLE001 - surface anything in the log pane
            self.log_line(f"[error] {e}")
        finally:
            self._proc = None
            run_btn.disabled = False


def main() -> None:
    from grab.config import load as load_config
    from grab.config import load_profiles
    parser = argparse.ArgumentParser(prog="grab ui", description="Interactive UI for grab")
    parser.add_argument("url", nargs="?", default="", help="URL to prefill")
    args = parser.parse_args()
    GrabApp(url=args.url, profiles=load_profiles(), config=load_config()).run()


if __name__ == "__main__":
    main()
