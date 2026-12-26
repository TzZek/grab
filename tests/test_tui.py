import unittest

from grab.tui import GrabApp


class Preview(unittest.IsolatedAsyncioTestCase):
    async def test_brackets_in_a_url_are_plain_text(self):
        app = GrabApp(url="https://e.com/x[/b]")
        async with app.run_test() as pilot:
            await pilot.pause()
            self.assertIn("[/b]", str(app.query_one("#preview").render()))
