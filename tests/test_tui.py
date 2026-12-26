import unittest
from unittest.mock import patch

from grab.tui import GrabApp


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
