import asyncio
import unittest
from unittest.mock import patch

from helpers import until
from textual import events
from textual.widgets import Select

from grab.playlist import Entry, Playlist
from grab.preview import IsList
from grab.tui import CUSTOM, GrabApp, Toggle

MANUAL = {"auto_preview": "false"}


class Preview(unittest.IsolatedAsyncioTestCase):
    async def test_brackets_in_a_url_are_plain_text(self):
        app = GrabApp(url="https://e.com/x[/b]")
        async with app.run_test() as pilot:
            await pilot.pause()
            self.assertIn("[/b]", str(app.query_one("#preview").render()))


class Clip(unittest.IsolatedAsyncioTestCase):
    async def test_clip_row_builds_the_flags(self):
        app = GrabApp(url="https://youtube.com/watch?v=a", config={"auto_preview": "false"})
        async with app.run_test(size=(130, 45)) as pilot:
            app.query_one("#clip-end").value = "0:30"
            app.query_one("#captions").value = True
            await pilot.pause()
            self.assertEqual(app.build_argv()[:2], ["--clip=0-0:30", "--captions"])
            self.assertIn("only 0m00s-0m30s, captions", app.selected_summary())
            app.query_one("#vertical").value = True
            await pilot.pause()
            self.assertIn("--vertical", app.build_argv())
            app.query_one("#vertical-crop").value = True
            await pilot.pause()
            self.assertEqual(app.build_argv()[2], "--vertical-crop")
            self.assertIn("vertical, sides cut off", app.selected_summary())

    async def test_bad_range_is_explained_and_not_run(self):
        app = GrabApp(url="https://youtube.com/watch?v=a", config={"auto_preview": "false"})
        async with app.run_test(size=(130, 45)) as pilot:
            app.query_one("#clip-start").value = "2:00"
            app.query_one("#clip-end").value = "1:00"
            await pilot.pause()
            self.assertIn("must end after it starts", app.selected_summary())
            with patch.object(app, "_execute") as execute:
                app.action_run()
            execute.assert_not_called()

    async def test_clip_row_is_hidden_for_documents(self):
        app = GrabApp(url="https://youtube.com/watch?v=a", config={"auto_preview": "false"})
        async with app.run_test(size=(130, 45)) as pilot:
            app.query_one("#clip-start").value = "1:00"
            app.query_one("#url").value = "https://e.com/a.pdf"
            await pilot.pause()
            self.assertFalse(app.query_one("#g-clip").display)
            self.assertNotIn("--clip", " ".join(app.build_argv()))


class Narrow(unittest.IsolatedAsyncioTestCase):
    async def test_every_choice_fits_in_80_columns(self):
        for url in ("https://x.com/a/status/11", "https://youtu.be/a", "https://e.com/article"):
            with patch("grab.tui.clipboard_text", return_value=""), patch("grab.omarchy.current", return_value="omarchy-0-0-0"):
                app = GrabApp(url=url, config={"auto_preview": "false"})
                async with app.run_test(size=(80, 24)) as pilot:
                    app.query_one("#post", Toggle).value = True
                    app.query_one("#preset", Select).value = CUSTOM
                    await pilot.pause()
                    rows = [w for row in app.query(".row") if row.display for w in row.children if w.display]
                    self.assertGreater(len(rows), 15)
                    self.assertEqual([w.id for w in rows if w.region.right > 80 or not w.region.width], [])


class Closing(unittest.IsolatedAsyncioTestCase):
    async def test_the_status_timer_may_outlive_the_widgets(self):
        app = GrabApp(url="", config=MANUAL)
        async with app.run_test() as pilot:
            await pilot.pause()
            await app.query_one("#status").remove()
            app._show_status()


@patch("grab.tui.clipboard_text", return_value="")
class Queue(unittest.IsolatedAsyncioTestCase):
    async def test_pasted_links_run_one_after_the_other(self, _):
        app, ran, go = GrabApp(config=MANUAL), [], asyncio.Event()

        async def execute(argv):
            ran.append(argv)
            await go.wait()
        with patch.object(app, "_execute", execute):
            async with app.run_test(size=(130, 45)) as pilot:
                app.query_one("#url").post_message(events.Paste("https://youtu.be/1\nhttps://youtu.be/2\n"))
                await pilot.pause()
                self.assertEqual(app.build_argv(), ["https://youtu.be/1", "https://youtu.be/2"])
                self.assertFalse(app.query_one("#g-clip").display or app.query_one("#output").display)
                app.query_one("#audio-only").value = True
                await pilot.press("ctrl+r")
                app.query_one("#url").value = "https://youtu.be/3"
                await pilot.press("ctrl+r")
                await pilot.pause()
                queue = app.query_one("#queue")
                self.assertEqual(ran, [["-a", "https://youtu.be/1"]])
                self.assertIn("youtu.be/3", str(queue.render()))
                self.assertIn("Add to queue", str(app.query_one("#run").label))
                await pilot.click("#queue", offset=(4, 0))  # [remove] in front of the second link
                await pilot.pause()
                self.assertNotIn("youtu.be/2", str(queue.render()))
                go.set()
                await until(pilot, lambda: not app._job)
                self.assertEqual(ran[1:], [["-a", "https://youtu.be/3"]])
                self.assertFalse(queue.display or app.query_one("#status").display)

    async def test_videos_are_picked_from_a_playlist(self, _):
        entries = tuple(Entry(n, f"https://youtu.be/{n}", f"Video [/b] {n}", 60.0) for n in range(1, 6))
        app = GrabApp()
        with patch("grab.preview.find_source", side_effect=IsList(Playlist("My list", entries, 5))), \
             patch.object(app, "_execute") as execute:
            async with app.run_test(size=(130, 45)) as pilot:
                app.query_one("#url").value = "https://youtube.com/playlist?list=PL"
                await until(pilot, lambda: app.query_one("#videos").display)
                self.assertIn("My list  \u00b7  5 videos", str(app.query_one("#info").render()))
                await pilot.press("ctrl+r")
                execute.assert_not_called()
                await pilot.press("space", "down", "space", "down", "down", "space")
                await pilot.pause()
                self.assertIn("1-2,4", app.build_argv())
                self.assertIn("3 of 5 videos", app.selected_summary())
                await pilot.press("a")
                await pilot.pause()
                self.assertEqual(app.build_argv(), ["--items", "all", "https://youtube.com/playlist?list=PL"])
                app.query_one("#url").value = "https://e.com/a.pdf"
                await pilot.pause()
                self.assertFalse(app.query_one("#videos").display)
                self.assertEqual(app.build_argv(), ["https://e.com/a.pdf"])

    async def test_progress_and_cancel(self, _):
        script = "import sys,time; print('\x1evideo  45%', flush=True, file=sys.stderr); time.sleep(30)"
        app = GrabApp(url="https://youtu.be/1", config=MANUAL)
        real = asyncio.create_subprocess_exec

        async def start(python, *_, **kwargs):
            return await real(python, "-c", script, **kwargs)
        with patch("grab.tui.asyncio.create_subprocess_exec", start):
            async with app.run_test(size=(130, 45)) as pilot:
                await pilot.press("ctrl+r")
                await until(pilot, lambda: "45%" in str(app.query_one("#status").render()))
                self.assertIn("youtu.be/1", str(app.query_one("#status").render()))
                await pilot.press("ctrl+q")
                self.assertTrue(app.is_running)  # asks first
                await pilot.press("ctrl+x")
                await until(pilot, lambda: not app._job)
                lines = [line.text.strip() for line in app.query_one("#log").lines]
                self.assertEqual(lines[-1], "[cancelled]")
                self.assertNotIn("45%", " ".join(lines))
