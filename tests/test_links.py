import contextlib
import io
import os
import unittest
from unittest.mock import patch

from helpers import TempDirCase, ffmpeg, until

import grab
from grab import opener
from grab.tui import GrabApp, clickable


def logged(func, *args, **env) -> str:
    out = io.StringIO()
    with patch.dict(os.environ, env), contextlib.redirect_stderr(out):
        func(*args)
    return out.getvalue().rstrip("\n")


class Output(TempDirCase):
    def setUp(self):
        super().setUp()
        self.file = self.dir / "it's 100% [a] b.mp4"
        self.file.write_bytes(b"x" * 2048)

    def test_piped_output_is_plain(self):
        self.assertEqual(logged(grab.log_file, "saved", self.file), f"saved: {self.file} (2.0 KB)")

    def test_link_survives_the_trip_into_the_ui(self):
        line = logged(grab.log_file, "saved", self.file, GRAB_LINKS="1")
        self.assertIn(self.file.as_uri(), line)
        text, file = clickable(line)
        self.assertEqual(text.plain, f"saved: {self.file} (2.0 KB)  [show in folder]")
        self.assertEqual(file, self.file)

    def test_links_to_other_places_are_not_followed(self):
        for uri in ("https://e.com", "javascript:alert(1)", "smb://host/x"):
            text, file = clickable(f"extracted: \033]8;;{uri}\033\\title\033]8;;\033\\")
            self.assertEqual((text.plain, text.spans, file), ("extracted: title", [], None))


@patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-9"})
@patch("grab.opener.sys.platform", "linux")
@patch("grab.opener.shutil.which", return_value="/bin/x")
@patch("grab.opener.subprocess.Popen")
@patch("grab.opener.subprocess.run")
class Opener(TempDirCase):
    def test_file_is_selected_in_the_file_manager(self, run, popen, which):
        run.return_value.returncode = 0
        file = self.dir / "it's.mp4"
        file.touch()
        opener.show_in_folder(file)
        self.assertIn(f"['{file.as_uri()}']", run.call_args[0][0])
        self.assertNotIn("'", file.as_uri())
        popen.assert_not_called()

    def test_folder_opens_when_selecting_is_not_supported_or_the_file_is_gone(self, run, popen, which):
        run.return_value.returncode = 1
        file = self.dir / "a.mp4"
        file.touch()
        opener.show_in_folder(file)
        opener.show_in_folder(self.dir / "gone.mp4")
        self.assertEqual([c[0][0] for c in popen.call_args_list], [("xdg-open", str(self.dir))] * 2)

    def test_problems_are_explained(self, run, popen, which):
        with self.assertRaisesRegex(opener.OpenError, "no longer there"):
            opener.open_target(self.dir / "gone.mp4")
        with patch.dict(os.environ, clear=True), self.assertRaisesRegex(opener.OpenError, "no desktop"):
            opener.open_target(self.dir)


class InTheUI(TempDirCase, unittest.IsolatedAsyncioTestCase):
    async def test_a_finished_job_can_be_clicked(self):
        video = self.dir / "v.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x64:d=2", "-pix_fmt", "yuv420p", video)
        app = GrabApp(url=str(video))
        opened, shown = [], []
        with patch("grab.opener.open_target", opened.append), patch("grab.opener.show_in_folder", shown.append):
            async with app.run_test(size=(180, 50)) as pilot:
                self.assertFalse(app.query_one("#open").display)
                await app.workers.wait_for_complete()
                app.query_one("#clip-end").value = "0:01"
                await pilot.pause()
                await pilot.press("ctrl+r")
                await until(pilot, lambda: app._saved and not app._job)
                await pilot.pause()
                saved = app._saved
                self.assertEqual((saved.parent, saved.exists()), (self.dir, True))

                log = app.query_one("#log")
                row = next(i for i, line in enumerate(log.lines) if line.text.startswith("saved:"))
                text = log.lines[row].text
                y = row - log.scroll_offset.y + 1  # the border
                for label in (str(saved), "[show in folder]"):
                    await pilot.click("#log", offset=(text.index(label) + 2 + 1, y))
                await pilot.press("ctrl+o")
                await pilot.click("#folder")
                await app.workers.wait_for_complete()
        self.assertEqual(opened, [saved, saved])
        self.assertEqual(shown, [saved, saved])

    async def test_nothing_saved_yet(self):
        app = GrabApp(url="https://youtube.com/watch?v=a", config={"auto_preview": "false"})
        with patch("grab.opener.open_target") as open_target:
            async with app.run_test(size=(130, 45)) as pilot:
                await pilot.press("ctrl+o")
        open_target.assert_not_called()


if __name__ == "__main__":
    unittest.main()
