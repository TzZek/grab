"""Posts on X: reading them, drawing them, and the choices for them in the UI."""

import contextlib
import io
import json
import re
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from helpers import TempDirCase, ffmpeg, magick, until

from grab import cli, history, omarchy, post, postcard, preview
from grab.archive import find_chromium
from grab.browser import Browser, BrowserError
from grab.post import Link, PostError, parse, post_id
from grab.probe import probe
from grab.tui import GrabApp, Toggle

URL = "https://x.com/ann/status/11"


def described(text="hello", number="11", handle="ann", **more) -> dict:
    """A post the way X describes it."""
    legacy = {"full_text": text, "created_at": "Mon Dec 22 16:15:00 +0000 2025", "lang": "en", "reply_count": 7,
              "retweet_count": 1200, "quote_count": 34, "favorite_count": 5, "bookmark_count": 0,
              "entities": {}, **more.pop("legacy", {})}
    person = {"legacy": {"name": "Ann <b>", "screen_name": handle, "profile_image_url_https": ""}, "is_blue_verified": True}
    return {"__typename": "Tweet", "rest_id": number, "legacy": legacy, "views": {"count": "1234567"},
            "core": {"user_results": {"result": person}}, **more}


def link(short, shown, full) -> dict:
    return {"url": f"https://t.co/{short}", "display_url": shown, "expanded_url": full}


def media(kind="photo", width=400, height=300, url="https://pbs.twimg.com/media/a.jpg", files=(), length=None) -> dict:
    variants = [{"content_type": "video/mp4", "bitrate": i, "url": f} for i, f in enumerate(files)]
    return {"type": kind, "media_url_https": url, "url": "https://t.co/own", "original_info": {"width": width, "height": height},
            "video_info": {"variants": variants, "duration_millis": length}}


class Reading(unittest.TestCase):
    def test_links_to_posts(self):
        for url in ("https://x.com/a/status/12", "https://twitter.com/a/status/12?s=20", "http://mobile.twitter.com/a/statuses/12/",
                    "https://x.com/i/web/status/12", "https://www.x.com/i/status/12/photo/1"):
            self.assertEqual(post_id(url), "12", url)
        for url in ("https://x.com/a", "https://notx.com/a/status/12", "https://x.com.evil.io/a/status/12",
                    "https://x.com/i/broadcasts/12", "https://youtube.com/watch?v=status/12", ""):
            self.assertIsNone(post_id(url), url)

    def test_links_are_written_out_and_the_posts_own_media_link_is_not(self):
        found = parse(described("Tom &amp; Jo: https://t.co/a and @jo #tag https://t.co/own", legacy={
            "entities": {"urls": [link("a", "example.com/some/lon\u2026", "https://example.com/some/long/page?x=1")],
                         "media": [media()]}, "extended_entities": {"media": [media()]}}))
        self.assertEqual(found.text, "Tom & Jo: https://example.com/some/long/page?x=1 and @jo #tag")
        self.assertEqual([p.text for p in found.parts if p.is_tag], ["@jo", "#tag"])
        self.assertEqual([x.full for x in found.links], ["https://example.com/some/long/page?x=1"])
        self.assertEqual(len(found.media), 1)

    def test_a_long_post_is_complete_and_its_text_is_taken_literally(self):
        found = parse(described("The beginning", note_tweet={"note_tweet_results": {"result": {
            "text": "The beginning, and &amp; the rest https://t.co/z",
            "entity_set": {"urls": [link("z", "e.com", "https://e.com/")]}}}}))
        self.assertEqual(found.text, "The beginning, and &amp; the rest https://e.com/")

    def test_the_chapters_listed_under_a_video(self):
        self.assertEqual(post.chapters("My talk:\n\n0:00 Hello\n(2:13) - Second, at 5:00\n\u2022 1:02:03 \u2013 \"End\""), [
            {"start_time": 0, "title": "Hello"}, {"start_time": 133, "title": "Second, at 5:00"},
            {"start_time": 3723, "title": '"End"'}])
        for text in ("10:30 doors open\n11:00 talk", "9:00 a\n8:00 b\n10:00 c", "we meet at\n10:30", ""):
            self.assertEqual(post.chapters(text), [], text)

    def test_quotes_and_reposts(self):
        inner = {"result": described("the original", "22", "bob")}
        found = parse(described("look https://t.co/q", quoted_status_result=inner, legacy={
            "entities": {"urls": [link("q", "x.com/bob/status/22", "https://x.com/bob/status/22")]}}))
        self.assertEqual((found.text, found.quoted.text, found.quoted.handle), ("look", "the original", "bob"))
        found = parse(described("RT @bob: the ori\u2026", legacy={"retweeted_status_result": inner}))
        self.assertEqual((found.text, found.handle, found.reposted_by), ("the original", "bob", "Ann <b>"))

    def test_deleted_posts_are_explained(self):
        for answer in ({}, {"__typename": "TweetTombstone"}):
            with self.assertRaisesRegex(PostError, "does not exist"):
                parse(answer)

    def test_suspicious_links_get_a_note(self):
        def warning(full):
            return Link("", "", full).warning
        for full in ("https://youtu.be/dQw4w9WgXcQ", "https://example.com/a/b", "https://vimeo.com/551578322",
                     "https://github.com/TzZek"):
            self.assertEqual(warning(full), "", full)
        for full in ("https://bit.ly/abc", "http://www.tinyurl.com/x", "https://go.nasa.gov/3y2vLlZ"):
            self.assertIn("hidden", warning(full), full)
        self.assertIn("does not say", warning("https://t.co/abc"))
        self.assertIn("xn--", warning("https://\u0440aypal.com/login"))

    def test_an_address_cannot_disguise_itself_with_invisible_characters(self):
        found = parse(described("https://t.co/a", legacy={"entities": {"urls": [
            link("a", "good.com", "https://evil.com/\u202emoc.doog\u200b\n")]}}))
        self.assertEqual(found.links[0].full, "https://evil.com/moc.doog")

    def test_guests_first_and_the_login_only_if_needed(self):
        asked = []

        def request(number, cookie_args):
            asked.append(cookie_args)
            return described() if cookie_args else {}

        @contextlib.contextmanager
        def cookies(url, browser):
            yield ["--cookies", "x"]
        with patch("grab.post._request", request), patch("grab.download.cookies_for", cookies):
            self.assertTrue(post.fetch(URL).needed_login)
            self.assertEqual(asked, [[], ["--cookies", "x"]])
        with patch("grab.post._request", side_effect=post.Unreachable("busy")) as request, \
                patch("grab.download.cookies_for", cookies), self.assertRaisesRegex(PostError, "busy"):
            post.fetch(URL)
        self.assertEqual(request.call_count, 1)

    def test_errors_are_put_plainly(self):
        self.assertIn("try again", str(post._explained("ERROR: [twitter] 1: HTTP Error 429: Too Many Requests")))
        self.assertIsInstance(post._explained("[twitter] 1: Unable to download JSON metadata: resolving failed"), post.Unreachable)
        self.assertIn("logged in", str(post._explained("[twitter] 1: NSFW tweet requires authentication. Use --cookies")))

    def test_the_file_fits_the_place_it_is_for(self):
        files = [f"https://video.twimg.com/{s}/v.mp4" for s in ("320x180", "640x360", "1280x720")]
        video = parse(described(legacy={"extended_entities": {"media": [media("video", files=files)]}})).videos[0]
        self.assertEqual([video.file_for(n) for n in (100, 300, 720, 2000)], [files[0], files[1], files[2], files[2]])


class Page(unittest.TestCase):
    def test_text_from_x_cannot_become_part_of_the_page(self):
        nasty = '<script>alert(1)</script><img src="http://e.com/x">'
        html = postcard.page(parse(described(nasty, legacy={"lang": '"><script>'})), {})
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertIn("Ann &lt;b&gt;", html)
        self.assertIn("default-src 'none'", html)

    def test_links_are_cut_off_or_in_full(self):
        found = parse(described("https://t.co/a", legacy={"entities": {"urls": [link("a", "e.com/lo\u2026", "https://e.com/long")]}}))
        self.assertIn("e.com/lo\u2026", postcard.page(found, {}))
        self.assertIn("https://e.com/long", postcard.page(found, {}, full_links=True))

    def test_the_name_and_the_numbers_can_be_left_out(self):
        quote = {"quoted_status_result": {"result": described("quoted words", "9", "bob")}}
        found = replace(parse(described("my words", legacy={"in_reply_to_screen_name": "cat"}, **quote)), reposted_by="Dan")

        def shown(**look):
            html = postcard.page(found, {}, **look).split("<body>")[1]
            self.assertIn("my words", html)
            self.assertIn("quoted words", html)
            return [word in html for word in ("Ann", "@ann", "@bob", "@cat", "Dan", "avatar", "logo")], \
                [word in html for word in ("2025", "Views", 'class="counts"')]
        self.assertEqual(shown(), ([True] * 7, [True] * 3))
        self.assertEqual(shown(hide_name=True), ([False] * 7, [True] * 3))
        self.assertEqual(shown(hide_stats=True), ([True] * 7, [False] * 3))
        self.assertEqual(shown(hide_name=True, hide_stats=True), ([False] * 7, [False] * 3))

    def test_pictures_only_come_from_x(self):
        self.assertTrue(postcard._from_x("https://pbs.twimg.com/a.jpg"))
        for url in ("http://pbs.twimg.com/a", "https://twimg.com.evil.io/a", "https://eviltwimg.com/a", "file:///etc/passwd", ""):
            self.assertFalse(postcard._from_x(url), url)

    def test_numbers(self):
        self.assertEqual([postcard.short_number(n) for n in (0, 999, 1000, 1299, 99_999, 466_123, 34_497_558)],
                         ["0", "999", "1K", "1.2K", "99.9K", "466K", "34.4M"])


class Omarchy(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("grab.omarchy.Path.home", return_value=self.home))

    def theme(self, text, folder=".local/state/omarchy/current/theme"):
        path = self.home / folder / "colors.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_the_current_theme(self):
        self.assertIsNone(omarchy.current())
        self.theme('background = "#111111"\nforeground = "#eeeeee"\ncolor4 = "#0000ff"', ".config/omarchy/current/theme")
        self.assertEqual(omarchy.current(), "omarchy-111111-eeeeee-0000ff")
        self.theme('background = "#141D2B"\nforeground = "#A4B1CD"\naccent = "#9FEF00"')
        self.assertEqual(omarchy.current(), "omarchy-141d2b-a4b1cd-9fef00")

    def test_only_colors_are_taken_from_a_theme(self):
        for bad in ('background = "red; } body { display: none"\nforeground = "#eeeeee"', "background = 3", "][", ""):
            self.theme(bad)
            self.assertIsNone(omarchy.current(), bad)
        self.theme('background = "#111111"\nforeground = "#eeeeee"\naccent = "</style><script>"')
        self.assertEqual(omarchy.current(), "omarchy-111111-eeeeee-eeeeee")

    def test_every_theme_can_be_read(self):
        for back, text, accent in (("141d2b", "a4b1cd", "9fef00"), ("ffffff", "eeeeee", "ffff00"), ("000000", "111111", "000033"),
                                   ("777777", "777777", "777777"), ("faf4ed", "575279", "56949f")):
            colors = dict(re.findall(r"--([\w-]+): #(\w{6});", omarchy.css(f"omarchy-{back}-{text}-{accent}")))
            most = max(omarchy.contrast(back, c) for c in ("ffffff", "000000"))
            for name, least in (("text", 7), ("soft", 4.5), ("link", 4.5)):
                self.assertGreaterEqual(omarchy.contrast(colors[name], back), min(least, most), (name, back))
        self.assertIn("--card: #141d2b;", postcard.page(parse(described()), {}, "omarchy-141d2b-a4b1cd-9fef00"))
        self.assertNotIn("#141d2b", postcard.page(parse(described()), {}, "dark"))


class Preview(unittest.TestCase):
    def test_nothing_is_drawn_once_the_preview_is_closed(self):
        drawings = postcard.Drawings()
        drawings.remove()
        with patch("grab.postcard.tempfile.mkdtemp") as folder, self.assertRaises(BrowserError):
            drawings.get(parse(described()), "dark", False)
        folder.assert_not_called()

    def test_a_cleaned_up_temporary_folder_is_no_problem(self):
        drawings = postcard.Drawings()
        self.addCleanup(drawings.remove)
        with patch("grab.postcard.Browser"), patch("grab.postcard._picture", return_value=(b"png", 1)):
            first = drawings.get(parse(described()), "dark", False)
            shutil.rmtree(first.parent)
            self.assertEqual(drawings.get(parse(described()), "dark", False).read_bytes(), b"png")


def run(url, folder, *flags) -> tuple[dict, str]:
    args = cli.build_parser().parse_args([url, "-d", str(folder), *flags])
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        cli.run_single(url, args, {})
    return json.loads(out.getvalue() or "{}"), err.getvalue()


@unittest.skipUnless(find_chromium(), "needs a Chromium-family browser")
class Drawing(TempDirCase):
    def test_the_page_has_no_network_and_nothing_stays_behind(self):
        with Browser() as browser:
            browser.load("<body style='margin:0;background:#f00'>", 300)
            (self.dir / "a.png").write_bytes(browser.picture(300, 100, 2))
            self.assertEqual(browser.run("fetch('https://example.com').then(() => 1, () => 0)"), 0)
            profile = Path(browser._profile)
        info = probe(self.dir / "a.png")
        self.assertEqual((info.width, info.height), (600, 200))
        self.assertFalse(profile.exists())
        self.assertIsNotNone(browser._proc.returncode)

    def test_picture_and_gif_with_the_video_in_its_place(self):
        # Red for a second, then blue, so that the moment can be told apart.
        video = self.dir / "320x240" / "v.mp4"
        video.parent.mkdir()
        ffmpeg("-f", "lavfi", "-i", "color=red:s=320x240:d=1:r=15", "-f", "lavfi", "-i", "color=blue:s=320x240:d=3:r=15",
               "-filter_complex", "concat=n=2", video)
        found = parse(described(legacy={"extended_entities": {"media": [media("video", 321, 241, files=[str(video)], length=4000)]}}))
        with patch("grab.post.fetch", return_value=found), patch("grab.postcard._from_x", lambda url: url == str(video)):
            result, log = run(URL, self.dir / "out", "--post-gif", "--post-gif-seconds", "2")
            again, second_log = run(URL, self.dir / "out", "--post-gif", "--post-gif-seconds", "2")
            later, _ = run(URL, self.dir / "late", "--post-gif", "--clip", "2-3")
        self.assertEqual((again["path"], again["gif_path"]), (result["path"], result["gif_path"]))
        self.assertIn("already have", second_log)
        self.assertEqual(probe(result["path"]).width, 1320)
        gif = probe(result["gif_path"])
        self.assertEqual((gif.media_type, gif.width, round(gif.duration_seconds)), ("gif", 720, 2))
        self.assertEqual(round(probe(later["gif_path"]).duration_seconds), 1)

        def color(path, second):
            frame, still = self.dir / "frame.png", self.dir / "still.txt"
            ffmpeg("-ss", second, "-i", path, "-frames:v", "1", frame)
            magick(frame, "-gravity", "center", "-crop", "20x20+0+0", "-scale", "1x1!", "-depth", "8", f"txt:{still}")
            red, _, blue = (int(float(c)) for c in still.read_text().split("(")[1].split(")")[0].split(",")[:3])
            return "red" if red > 150 > blue else "blue" if blue > 150 > red else (red, blue)
        self.assertEqual([color(result["gif_path"], 0), color(result["gif_path"], 1.6), color(later["gif_path"], 0)],
                         ["red", "blue", "blue"])


class Command(TempDirCase):
    def setUp(self):
        super().setUp()
        self.drawn = []

        def draw(found, picture, gif=None, **look):
            self.drawn.append((gif is not None, look))
            magick("-size", "20x20", "xc:white", picture)
            if gif:
                magick("-size", "20x20", "xc:white", "xc:black", gif)
        for target in (patch("grab.postcard.draw", draw),):
            target.start()
            self.addCleanup(target.stop)

    def _post(self, *args, **more):
        self.enterContext(patch("grab.post.fetch", return_value=parse(described(*args, **more))))

    def test_only_text_is_saved_as_a_picture_and_its_link_is_not_visited(self):
        self._post("see https://t.co/a", legacy={"entities": {"urls": [link("a", "odd.example/p\u2026", "https://odd.example/page")]}})
        with patch("grab.cli.download") as download:
            result, log = run(URL, self.dir)
        download.assert_not_called()
        self.assertTrue(result["path"].endswith("_post.png"))
        self.assertEqual(result["post"]["links"], ["https://odd.example/page"])
        self.assertIn("  https://odd.example/page\n", log)

    def test_a_video_is_still_downloaded_without_flags_and_named_after_the_post(self):
        self._post("my title", legacy={"extended_entities": {"media": [media()]}})
        with patch("grab.cli.download", side_effect=RuntimeError("stop here")) as download, self.assertRaises(RuntimeError):
            run(URL, self.dir)
        self.assertEqual(download.call_args.kwargs["title"], "my title")
        self.assertEqual(self.drawn, [])

    def test_the_notes_get_all_of_a_long_post(self):
        text = "The talk\n0:00 One\n0:01 Two\n0:02 Three"
        self._post("The talk", note_tweet={"note_tweet_results": {"result": {"text": text}}},
                   legacy={"extended_entities": {"media": [media("video", files=["https://video.twimg.com/a.mp4"])]}})
        for flags, times in ((), [0, 1, 2]), (("--clip", "0-1"), None):
            source = self.dir / "in" / "talk.mp4"
            source.parent.mkdir(exist_ok=True)
            ffmpeg("-f", "lavfi", "-i", "testsrc=s=160x90:d=1", source)
            known = {"title": "Ann - The t...", "description": "The t...", **({"clip": {"start": 0, "end": 1}} if flags else {})}
            source.with_suffix(".info.json").write_text(json.dumps(known))
            with patch("grab.cli.download", return_value=probe(source)):
                result, _ = run(URL, self.dir / "out", "--again", *flags)
            saved = json.loads(Path(result["path"]).with_suffix(".info.json").read_text())
            self.assertEqual(saved["description"], text)
            self.assertEqual("chapters" in saved and [c["start_time"] for c in saved["chapters"]] or None, times)

    def test_a_link_to_a_known_video_site_still_works(self):
        self._post("https://t.co/a", legacy={"entities": {"urls": [link("a", "youtu.be/x", "https://youtu.be/x")]}})
        with patch("grab.cli.download", side_effect=RuntimeError("stop here")), self.assertRaisesRegex(RuntimeError, "stop here"):
            run(URL, self.dir)

    def test_a_gif_without_a_video_is_only_a_picture(self):
        self._post()
        result, log = run(URL, self.dir, "--post-gif", "--full-links", "--post-theme", "dark")
        self.assertNotIn("gif_path", result)
        self.assertIn("no video", log)
        self.assertEqual((self.drawn[0][0], self.drawn[0][1]["theme"], self.drawn[0][1]["full_links"]), (False, "dark", True))

    def test_a_hidden_name_is_not_in_the_file_name_either(self):
        for text, named in (("my words", "x_my-words_"), ("", "x_post_")):
            with patch("grab.post.fetch", return_value=parse(described(text))):
                result, _ = run(URL, self.dir, "--hide-name", "--again")
            self.assertRegex(Path(result["path"]).name, rf"^{named}\d+_post\.png$")
        self._post("my words")
        both, _ = run(URL, self.dir, "--hide-name", "--hide-stats")
        plain, _ = run(URL, self.dir, "--post")
        self.assertEqual([(look["hide_name"], look["hide_stats"]) for _, look in self.drawn],
                         [(True, False), (True, False), (True, True), (False, False)])
        self.assertNotEqual(both["path"], plain["path"])
        self.assertIn("_ann_", plain["path"])

    def test_the_omarchy_theme_is_looked_up_when_saving(self):
        self._post()
        with patch("grab.omarchy.current", side_effect=["omarchy-1", "omarchy-1", "omarchy-2", None]):
            for _ in range(3):  # the second is the same picture again
                run(URL, self.dir, "--post", "--post-theme", "omarchy")
            self.assertEqual([look["theme"] for _, look in self.drawn], ["omarchy-1", "omarchy-2"])
            with self.assertRaisesRegex(ValueError, "no Omarchy theme"):
                run(URL, self.dir, "--post", "--post-theme", "omarchy")

    def test_output_name_and_media_go_together(self):
        self._post(legacy={"extended_entities": {"media": [media("video", files=["https://video.twimg.com/v.mp4"], length=9000)]}})
        with patch("grab.cli.download", side_effect=RuntimeError("stop here")), \
                patch("grab.cli.history.add", wraps=history.add) as add, self.assertRaisesRegex(RuntimeError, "stop here"):
            run(URL, self.dir, "--post-gif", "--post-media", "-o", str(self.dir / "mine.gif"))
        self.assertEqual([p.name for p in add.call_args.args[2]], ["mine.png", "mine.gif"])

    def test_what_does_not_fit_is_refused(self):
        with self.assertRaisesRegex(ValueError, "post on X"):
            run("https://youtube.com/watch?v=a", self.dir, "--post")
        with self.assertRaisesRegex(ValueError, "1 to 60"):
            run(URL, self.dir, "--post-gif", "--clip", "0-300")


class InTheUI(TempDirCase, unittest.IsolatedAsyncioTestCase):
    async def test_choices_for_posts(self):
        with patch("grab.tui.clipboard_text", return_value=""):
            app = GrabApp(url=URL, config={"auto_preview": "false"})
            async with app.run_test(size=(140, 50)) as pilot:
                await pilot.pause()
                self.assertFalse(app.query_one("#g-post-look").display)
                app.query_one("#post-gif", Toggle).value = True
                await until(pilot, lambda: app.query_one("#g-post-look").display)
                app.query_one("#post-seconds").value = "5"
                app.query_one("#full-links", Toggle).value = True
                await pilot.pause()
                self.assertEqual(app.build_argv(), ["--post-gif", "--post-gif-seconds", "5", "--full-links", URL])
                self.assertIn("GIF of 5 s", app.selected_summary())
                app.query_one("#post", Toggle).value = False
                await until(pilot, lambda: not app.query_one("#post-gif", Toggle).value)
                self.assertEqual(app.build_argv(), [URL])
                app.query_one("#post", Toggle).value = True
                app.query_one("#url").value = "https://youtu.be/a"
                await until(pilot, lambda: not app.query_one("#g-post").display)
                self.assertEqual(app.build_argv(), ["https://youtu.be/a"])

    async def test_dark_mode(self):
        for default, flags in (("light", ["--post-theme", "dark"]), ("dark", ["--post-theme", "light"])):
            with patch("grab.tui.clipboard_text", return_value=""), \
                    patch("grab.preview.fetch", side_effect=PostError("offline")):
                app = GrabApp(url=URL, config={"auto_preview": "false", "post_theme": default})
                async with app.run_test(size=(140, 50)) as pilot:
                    await pilot.pause()
                    look, dark = app.query_one("#g-post-look"), app.query_one("#post-dark", Toggle)
                    self.assertFalse(look.display)
                    app.query_one("#post-preview", Toggle).value = True
                    await until(pilot, lambda: look.display)  # the preview has a look too
                    self.assertFalse(app.query_one("#post", Toggle).value)  # nobody chose this look
                    app.query_one("#post", Toggle).value = True
                    self.assertEqual((dark.value, app.build_argv()), (default == "dark", ["--post", URL]))
                    dark.value = not dark.value
                    self.assertEqual(app.build_argv(), ["--post", *flags, URL])

    async def test_the_omarchy_theme(self):
        theme, drawn = "omarchy-141d2b-a4b1cd-9fef00", []
        picture = self.dir / "a.png"
        magick("-size", "40x60", "xc:white", picture)
        with patch("grab.tui.clipboard_text", return_value=""), patch("grab.omarchy.current", return_value=theme) as current, \
                patch("grab.preview.fetch", return_value=parse(described())), \
                patch("grab.tui.Drawings.get", side_effect=lambda *look: drawn.append(look[1:3]) or picture):
            app = GrabApp(url="", config={"post_preview": "true", "post_theme": "dark"})
            async with app.run_test(size=(140, 50)) as pilot:
                app.query_one("#url").value = URL
                await until(pilot, lambda: drawn)
                dark, own = app.query_one("#post-dark", Toggle), app.query_one("#post-omarchy", Toggle)
                self.assertEqual((dark.value, own.display, own.value), (True, True, False))
                app.query_one("#post", Toggle).value = own.value = True
                await until(pilot, lambda: drawn[-1] == (theme, False) and not dark.value)
                self.assertEqual(app.build_argv(), ["--post", "--post-theme", "omarchy", URL])
                current.return_value = None  # while Omarchy swaps the themes
                app._follow_desktop()
                current.return_value = "omarchy-ffffff-000000-0000ff"
                app._follow_desktop()
                await until(pilot, lambda: drawn[-1] == (current.return_value, False))
                dark.value = True
                await until(pilot, lambda: not own.value and drawn[-1] == ("dark", False))
        with patch("grab.tui.clipboard_text", return_value=""), patch("grab.omarchy.current", return_value=None):
            app = GrabApp(url="", config={"post_theme": "omarchy"})
            async with app.run_test(size=(140, 50)) as pilot:
                own = app.query_one("#post-omarchy", Toggle)
                await pilot.pause()
                self.assertEqual((own.display, own.value, app._post_theme()), (False, False, "light"))
                self.assertFalse(app.query_one("#post", Toggle).value)

    async def test_what_the_preview_shows_is_what_gets_saved(self):
        drawn, picture = [], self.dir / "a.png"
        magick("-size", "40x60", "xc:white", picture)
        found = parse(described(legacy={"extended_entities": {"media": [media()]}}))
        with patch("grab.tui.clipboard_text", return_value=""), patch("grab.preview.fetch", return_value=found), \
                patch("grab.tui.Drawings.get", side_effect=lambda *look: drawn.append(look[2:]) or picture):
            app = GrabApp(url="", config={"post_preview": "true"})
            async with app.run_test(size=(80, 50)) as pilot:
                app.query_one("#url").value = URL
                await until(pilot, lambda: drawn == [(False, False, False)])
                name, stats = app.query_one("#hide-name", Toggle), app.query_one("#hide-stats", Toggle)
                self.assertLessEqual(stats.region.right, 80)
                card, wanted = app.query_one("#frame-post"), app.query_one("#post", Toggle)
                self.assertIn("only a preview", str(card.border_title))
                self.assertIn("without its text", app.selected_summary())
                app.query_one("#vault", Toggle).value = True
                self.assertNotIn("without its text", app.selected_summary())
                app.query_one("#vault", Toggle).value = False
                self.assertEqual(app.build_argv(), [URL])
                name.value = True  # choosing how it looks means wanting it
                await until(pilot, lambda: drawn[-1] == (False, True, False) and wanted.value)
                await until(pilot, lambda: str(card.border_title) == "the post")
                self.assertEqual(app.build_argv(), ["--post", "--hide-name", URL])
                stats.value = True
                await until(pilot, lambda: drawn[-1] == (False, True, True))
                self.assertEqual(app.build_argv(), ["--post", "--hide-name", "--hide-stats", URL])
                self.assertIn("without name, likes and date", app.selected_summary())
                wanted.value = False  # only the photo after all
                await until(pilot, lambda: "only a preview" in str(card.border_title))
                self.assertEqual(app.build_argv(), [URL])

    async def test_links_are_shown_in_full_and_a_gif_needs_a_video(self):
        plain = parse(described("[x] https://t.co/a", legacy={"entities": {"urls": [link("a", "e.com/lo\u2026", "https://e.com/long")]}}))
        with patch("grab.tui.clipboard_text", return_value=""), patch("grab.preview.fetch", return_value=plain), \
                patch("grab.preview._run") as ytdlp:
            app = GrabApp(url="", config={})
            async with app.run_test(size=(140, 50)) as pilot:
                app.query_one("#post-gif", Toggle).value = True
                await until(pilot, lambda: app.query_one("#post", Toggle).value)
                app.query_one("#url").value = URL
                await until(pilot, lambda: app.query_one("#links").display and URL in str(app.query_one("#preview").render()))
                self.assertIn("https://e.com/long", str(app.query_one("#links").render()))
                self.assertFalse(app.query_one("#post-gif").display)
                self.assertFalse(app.query_one("#g-clip").display)
                self.assertEqual(app.build_argv(), ["--post", URL])
                self.assertIn("--post " + URL, str(app.query_one("#preview").render()))
                app.query_one("#url").value = ""
                await until(pilot, lambda: not app.query_one("#links").display and app.query_one("#g-clip").display)
        ytdlp.assert_not_called()  # it would visit the link

    @unittest.skipUnless(find_chromium(), "needs a Chromium-family browser")
    async def test_the_post_is_shown_before_it_is_saved(self):
        found = parse(described("[x] https://t.co/a", legacy={"entities": {"urls": [link("a", "e.com/lo\u2026", "https://e.com/long")]}}))
        with patch("grab.tui.clipboard_text", return_value=""), patch("grab.preview.fetch", return_value=found), \
                patch("grab.tui.opener.open_target") as opened:
            app = GrabApp(url="", config={"post_theme": "dark", "post_preview": "true"})
            async with app.run_test(size=(140, 50)) as pilot:
                app.query_one("#url").value = URL
                card = app.query_one("#frame-post")
                await until(pilot, lambda: card._lines)
                self.assertFalse(app.query_one("#frame-pair").display)  # there is no video
                self.assertEqual(card.file.name, "11_dark.png")
                self.assertTrue(app.query_one("#g-post-look").display)
                first = card._lines
                app.query_one("#post", Toggle).value = True
                app.query_one("#full-links", Toggle).value = True
                await until(pilot, lambda: card._lines is not first)
                self.assertEqual(card.file.name, "11_dark_links.png")
                shown = card.file.read_bytes()
                await pilot.click("#frame-post")
                await until(pilot, lambda: opened.called)
                self.assertEqual(opened.call_args.args[0], card.file)
                folder = card.file.parent
                app.query_one("#url").value = "https://example.com/"
                await until(pilot, lambda: not card.display)
        self.assertFalse(folder.exists())
        with patch("grab.post.fetch", return_value=found):
            result, _ = run(URL, self.dir, "--full-links", "--post-theme", "dark")
        self.assertEqual(Path(result["path"]).read_bytes(), shown)

    async def test_the_preview_is_a_choice(self):
        drawn = self.dir / "a.png"
        magick("-size", "40x60", "xc:white", drawn)
        with patch("grab.tui.clipboard_text", return_value=""), patch("grab.preview.fetch", return_value=parse(described())), \
                patch("grab.tui.Drawings.get", return_value=drawn) as get:
            app = GrabApp(url="", config={})
            async with app.run_test(size=(140, 50)) as pilot:
                app.query_one("#url").value = URL
                await until(pilot, lambda: app.query_one("#info").display and not app._may_have_video)
                await pilot.pause(0.3)
                self.assertFalse(app._frames_open)
                get.assert_not_called()
                card, choice = app.query_one("#frame-post"), app.query_one("#post-preview", Toggle)
                choice.value = True
                await until(pilot, lambda: app._frames_open and card._lines)
                self.assertEqual(app.build_argv(), [URL])  # only a view, not an option of the command
                choice.value = False
                await until(pilot, lambda: not app._frames_open)
                await pilot.press("ctrl+t")
                await until(pilot, lambda: app._frames_open and choice.value)
                await pilot.press("ctrl+t")
                await until(pilot, lambda: not app._frames_open and not choice.value)

    async def test_without_a_browser_the_preview_says_so(self):
        with patch("grab.tui.clipboard_text", return_value=""), patch("grab.preview.fetch", return_value=parse(described())), \
                patch("grab.browser.find_chromium", return_value=None):
            app = GrabApp(url="", config={"post_preview": "true"})
            async with app.run_test(size=(140, 50)) as pilot:
                app.query_one("#url").value = URL
                await until(pilot, lambda: "Chromium" in app.query_one("#frame-post").text)

    async def test_the_video_can_be_previewed(self):
        files = [f"https://video.twimg.com/{s}/v.mp4" for s in ("640x360", "1280x720")]
        found = parse(described(legacy={"extended_entities": {"media": [media("video", 1280, 720, files=files, length=9000)]}}))
        with patch("grab.preview.fetch", return_value=found):
            source = await preview.find_source(URL)
        self.assertEqual((source.location, source.sharper.location, source.duration, source.lines), (*files, 9.0, 720))


if __name__ == "__main__":
    unittest.main()
