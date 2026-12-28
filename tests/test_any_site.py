"""Video and photos from any site, one lookup per download, and vertical video."""

import contextlib
import io
import json
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from helpers import ServerCase, TempDirCase, ffmpeg
from test_cli import CliCase
from test_clip import MediaCase

from grab import cli, cobalt, detect, download, vertical
from grab.captions import burn
from grab.compress import compress
from grab.presets import resolve_preset

TED = "https://www.ted.com/talks/some_talk"
TIKTOK = "https://www.tiktok.com/@a/video/1"
TEXT = b"<html><body><article>" + b"<p>Real article sentence here. </p>" * 60 + b"</article></body></html>"


def page(kind="", body=b""):
    tag = f'<meta data-x content="{kind}" property="og:type"/>' if kind else ""
    return 200, {"content-type": "text/html; charset=utf-8"}, f"<html><head>{tag}</head>".encode() + body


class Kinds(ServerCase):
    def test_what_a_page_is_for(self):
        for url, says, kind in (
                (TED, "video.other", detect.MEDIA), (TED, "", detect.MEDIA), (TED, "website", detect.MEDIA),
                # News sites are known for their videos, but a story is there to be read.
                ("https://www.bbc.com/news/articles/c1", "article", detect.ARTICLE),
                ("https://www.theverge.com/2024/1/8/2/x", "website", detect.ARTICLE),
                ("https://www.nytimes.com/2024/01/03/x.html", "", detect.ARTICLE),
                ("https://www.artstation.com/artwork/4XPbdd", "", detect.MEDIA),
                ("https://example.com/a", "video.movie", detect.MEDIA), ("https://example.com/a", "", detect.ARTICLE)):
            html = f'<meta property="og:type" content="{says}">' if says else ""
            self.assertEqual(detect._kind_of_page(url, html), kind, (url, says))

    def test_collections_of_a_whole_user_are_not_fetched(self):
        self.assertTrue(detect.knows_photos("https://imgur.com/gallery/abcde12"))
        for url in ("https://www.artstation.com/someone", "https://www.deviantart.com/someone/gallery/",
                    "https://archiveofourown.org/works/12345", "https://example.com/a"):
            self.assertFalse(detect.knows_photos(url), url)

    def test_what_the_server_sends(self):
        feed = b"<?xml version='1.0'?><rss><channel></channel></rss>"
        self.routes.update({
            "/video": page("video.other"), "/text": page("article"),
            "/doc": (200, {"content-type": "application/pdf"}, b"%PDF"),
            "/pic": (200, {"content-type": "image/png"}, b"x"),
            "/film": (200, {"content-type": "video/mp4"}, b"x" * 3_000_000),
            "/feed.xml": (200, {"content-type": "text/xml"}, feed), "/map.xml": (200, {"content-type": "text/xml"}, b"<urlset/>")})
        for path, kind in {"/video": "media", "/text": "article", "/doc": "pdf", "/pic": "image", "/film": "media",
                           "/feed.xml": "podcast", "/map.xml": "article"}.items():
            self.assertEqual(detect.detect(self.base + path), kind, path)
        with self.assertRaises(detect.DetectionError):
            detect.detect("http://127.0.0.1:1/x")


class Guessing(CliCase, ServerCase):
    """A page on a site that is known for video, where that turns out to be wrong."""

    def attempt(self, path, error, *argv):
        args = cli.build_parser().parse_args([*argv, self.base + path])
        with patch.object(cli, "download", side_effect=error) as self.download, patch.object(detect, "knows_video", return_value=True), \
             contextlib.redirect_stdout(io.StringIO()) as out:
            cli.run_single(args.urls[0], args, self.config)
        return json.loads(out.getvalue())

    def test_the_text_is_saved_instead(self):
        self.routes["/a"] = page(body=TEXT)
        self.assertGreater(self.attempt("/a", RuntimeError("no video"))["text_chars"], 1000)

    def test_the_first_problem_is_reported_if_there_is_no_text_either(self):
        self.routes["/a"] = page(body=b"<body><p>Please sign in</p></body>")
        with self.assertRaisesRegex(RuntimeError, "no video"):
            self.attempt("/a", RuntimeError("no video"))
        self.assertEqual(self.saved(), [])

    def test_no_text_for_a_list_or_when_video_was_asked_for(self):
        self.routes["/a"] = page(body=TEXT)
        with self.assertRaisesRegex(RuntimeError, "a list"):
            self.attempt("/a", download.NotOneVideo("a list"))
        with self.assertRaisesRegex(RuntimeError, "no video"):
            self.attempt("/a", RuntimeError("no video"), "--vertical")

    def test_video_can_be_asked_for_on_any_page(self):
        self.routes["/a"] = page("article", TEXT)
        with self.assertRaisesRegex(RuntimeError, "no video"):
            self.attempt("/a", RuntimeError("no video"), "--video")
        self.download.assert_called_once()


class OneLookup(TempDirCase):
    FOUND = {"title": "T", "uploader": "U", "webpage_url": TIKTOK, "extractor": "TikTok",
             "formats": [{"url": "https://e.com/v.mp4", "vcodec": "h264"}]}

    def get(self, url, meta, **options):
        def fetch(cmd):
            self.cmd = cmd
            self.lookup = None
            if "--load-info-json" in cmd:
                self.lookup = Path(cmd[cmd.index("--load-info-json") + 1])
                self.sent, self.mode = json.loads(self.lookup.read_text()), self.lookup.stat().st_mode & 0o777
            name = Path(cmd[cmd.index("-o") + 1]).name
            ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x64:d=0.2", self.dir / name.replace("%(title).60s", "T").replace("%(ext)s", "mp4").replace("%%", "%"))
            return CompletedProcess(cmd, 0, "", "")
        with patch.object(download, "fetch_metadata", return_value=meta), patch.object(download, "run_ytdlp", side_effect=fetch), \
             patch.object(download, "_ytdlp_cookie_args", return_value=([], None)), \
             patch.object(cobalt, "ensure_running", side_effect=RuntimeError("no Docker")) as self.docker:
            return download.download(url, self.dir, **options)

    def test_the_download_goes_on_from_the_lookup(self):
        self.get("https://e.com/v", self.FOUND)
        self.assertNotIn("https://e.com/v", self.cmd)
        self.assertEqual((self.sent["title"], self.mode), ("T", 0o600))
        self.assertFalse(self.lookup.exists())
        for meta in (None, {"title": "T"}, {**self.FOUND, "formats": [{"url": "x", "vcodec": "none"}]}):
            self.get("https://e.com/v", meta)
            self.assertEqual((self.lookup, self.cmd[-1]), (None, "https://e.com/v"))

    def test_an_expired_login_is_mentioned_once(self):
        download._say_login_expired.cache_clear()
        self.addCleanup(download._say_login_expired.cache_clear)
        stderr = "WARNING: The provided YouTube account cookies are no longer valid."
        with patch.object(download.subprocess, "run", return_value=CompletedProcess([], 0, json.dumps(self.FOUND), stderr)), \
             patch.object(download, "_ytdlp_cookie_args", return_value=([], None)), patch.object(download, "log") as log:
            for _ in range(2):
                self.assertEqual(download.fetch_metadata("https://youtu.be/a", "brave")["title"], "T")
        log.assert_called_once()
        self.assertIn("grab cobalt cookies brave", log.call_args.args[0])

    def test_docker_is_only_used_where_there_may_be_photos(self):
        for url in (TIKTOK, "https://www.instagram.com/reel/abc/", "https://www.facebook.com/watch/?v=1"):
            self.get(url, self.FOUND)
            self.docker.assert_not_called()
            self.assertTrue(self.cmd[self.cmd.index("-S") + 1].startswith("vcodec:h264"))
        post = {**self.FOUND, "webpage_url": "https://x.com/a/status/1"}
        self.get("https://x.com/a/status/1", post, only_video=True, title="100% mine/yours")
        self.docker.assert_not_called()
        self.assertTrue((self.dir / "100% mineyours.mp4").exists())
        for url in ("https://x.com/a/status/1", "https://www.instagram.com/p/abc/"):
            self.get(url, post)
            self.docker.assert_called_once()

    def test_photo_pages_need_no_lookup(self):
        picture = self.dir / "a.png"
        ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x64", "-frames:v", "1", picture)
        with patch.object(download, "download_gallery_dl", return_value=[picture]), \
             patch.object(download, "fetch_metadata") as lookup:
            [found] = download.download("https://www.artstation.com/artwork/4XPbdd", self.dir)
        lookup.assert_not_called()
        self.assertEqual(found.media_type, "image")

    def test_docker_is_stopped_without_waiting(self):
        with patch.object(cobalt, "_has_docker", return_value=True), patch.object(cobalt, "_container_exists", return_value=True), \
             patch.object(cobalt, "_run") as run:
            cobalt.stop()
        run.assert_called_once_with(["docker", "rm", "-f", cobalt.CONTAINER_NAME], check=False)


class Vertical(MediaCase):
    def corner(self, video):
        """The color at the top left: of the picture itself, or of the blurred background."""
        ffmpeg("-i", video, "-frames:v", "1", "-vf", "crop=200:200:0:0,scale=1:1", self.dir / "f.ppm")
        return (self.dir / "f.ppm").read_bytes()[-3:]

    def test_both_ways(self):
        looks = []
        for flag in ("--vertical", "--vertical-crop"):
            info = self.run_cli(str(self.source), "--clip", "2-3", flag)
            self.assertEqual((info["width"], info["height"]), (1080, 1920))
            self.assertAlmostEqual(info["duration_seconds"], 1, delta=0.15)
            looks.append(self.corner(info["path"]))
        self.assertNotEqual(*looks)
        self.assertEqual(Path(self.run_cli(str(self.source), "--vertical")["path"]).name, "talk v1.5_vertical.mp4")

    def test_a_vertical_video_is_left_alone(self):
        tall = self.dir / "tall.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc=s=360x640:d=1", tall)
        with patch.object(vertical, "reshape") as reshape:
            info = self.run_cli(str(tall), "--vertical")
        reshape.assert_not_called()
        self.assertEqual((info["width"], info["height"]), (360, 640))

    def test_captions_are_added_in_the_same_step(self):
        with patch("grab.captions.run_ffmpeg", side_effect=RuntimeError("stop")) as run, self.assertRaises(RuntimeError):
            burn(self.source, [{"start": 0, "end": 1, "text": "hi"}], vertical.BLUR)
        chain = run.call_args.args[0][run.call_args.args[0].index("-vf") + 1]
        self.assertLess(chain.index("overlay"), chain.index("subtitles"))

    def test_it_makes_a_different_file(self):
        options = [cli._file_options(cli.build_parser().parse_args(["u", *flags]), {}, "1080", None, self.dir)
                   for flags in ([], ["--vertical"], ["--vertical-crop"])]
        self.assertNotIn("vertical", options[0])
        self.assertNotEqual(options[1], options[2])

    def test_making_it_smaller_keeps_the_width_of_a_vertical_video(self):
        tall = self.dir / "tall.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1080x1920:d=2:r=30", "-crf", "5", tall)
        small = compress(tall, preset=resolve_preset("1MB"), output_path=self.dir / "small.mp4")
        self.assertGreater(tall.stat().st_size, 2**20)
        self.assertLessEqual(small.size_bytes, 2**20)
        self.assertEqual((small.width, small.height), (1080, 1920))


if __name__ == "__main__":
    unittest.main()
