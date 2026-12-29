import json
import subprocess
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import httpx
import yt_dlp
from helpers import ServerCase, magick

from grab import article, podcast, transcribe
from grab.download import download_cobalt, download_ytdlp, normalize_quality
from grab.image import download_image, process_image_url
from grab.pdf import download_pdf
from grab.util import header_filename

TWEET = "https://x.com/someone/status/1"


class HeaderFilename(ServerCase):
    def test_parses_and_strips_directories(self):
        for header, expected in {
            "": None,
            "attachment": None,
            'attachment; filename=".."': None,
            'attachment; filename="a b.pdf"': "a b.pdf",
            "attachment; filename=a.pdf; size=3": "a.pdf",
            "attachment; filename=\"a.pdf\"; filename*=UTF-8''%C3%A9.pdf": "\u00e9.pdf",
            'attachment; filename="../../.bashrc"': ".bashrc",
            'attachment; filename="..%2F..%2Fx"': "x",
            'attachment; filename="..\\..\\x.png"': "x.png",
            "attachment; filename*=UTF-8''%2Fetc%2Fpasswd": "passwd",
        }.items():
            with self.subTest(header):
                self.assertEqual(header_filename(header), expected)

    def test_server_cannot_choose_the_directory(self):
        victim = self.dir / "victim.conf"
        victim.write_text("precious")
        out = self.dir / "out"
        for name in (str(victim), "../victim.conf"):
            headers = {"content-type": "application/octet-stream",
                       "content-disposition": f'attachment; filename="{name}"'}
            self.routes["/x.png"] = (200, headers, b"evil")
            self.routes["/x.pdf"] = (200, headers, b"%PDF-evil")
            self.assertEqual(download_image(f"{self.base}/x.png", out).parent, out)
            self.assertEqual(download_pdf(f"{self.base}/x.pdf", out).parent, out)
        self.assertEqual(victim.read_text(), "precious")


class Pdf(ServerCase):
    def test_dual_filename_header(self):
        self.routes["/y.pdf"] = (200, {"content-disposition": "attachment; filename=\"a.pdf\"; filename*=UTF-8''a.pdf"},
                                 b"%PDF-1.4")
        self.assertEqual(download_pdf(f"{self.base}/y.pdf", self.dir).name, "a.pdf")

    def test_bad_response_keeps_existing_file(self):
        (self.dir / "x.pdf").write_bytes(b"%PDF-good")
        self.routes["/x.pdf"] = (200, {}, b"<html>")
        with self.assertRaisesRegex(RuntimeError, "not a PDF"):
            download_pdf(f"{self.base}/x.pdf", self.dir)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["x.pdf"])
        self.assertEqual((self.dir / "x.pdf").read_bytes(), b"%PDF-good")


class Cobalt(ServerCase):
    def fetch(self, data, **more):
        with patch("grab.download.httpx.post", return_value=httpx.Response(200, json=data)):
            return download_cobalt(TWEET, self.base, self.dir, **more)

    def test_error_and_empty_responses_fall_back(self):
        self.routes["/e"] = (500, {"content-type": "text/plain"}, b"internal error")
        self.routes["/empty"] = (200, {"content-type": "video/mp4"}, b"")
        for url in (f"{self.base}/e", f"{self.base}/empty", "http://127.0.0.1:1/refused"):
            with self.subTest(url):
                self.assertIsNone(self.fetch({"status": "tunnel", "url": url}))
                self.assertEqual(list(self.dir.iterdir()), [])

    def test_dots_in_title_survive(self):
        self.routes["/t"] = (200, {"content-type": "video/mp4",
                                   "content-disposition": 'attachment; filename="Dr. Smith v1.5 talk.mp4"'}, b"x")
        self.assertEqual(self.fetch({"status": "tunnel", "url": f"{self.base}/t"}).name, "Dr. Smith v1.5 talk.mp4")

    def test_a_number_is_not_a_title(self):
        self.routes["/t"] = (200, {"content-type": "image/jpeg", "content-disposition": 'attachment; filename="twitter_21379.jpg"'}, b"x")
        photo = {"status": "tunnel", "url": f"{self.base}/t"}
        self.assertEqual(self.fetch(photo, title="What it says").name, "What it says.jpg")
        self.assertEqual(self.fetch(photo).name, "twitter_21379.jpg")

    def test_picker_skips_broken_items(self):
        self.routes["/ok"] = (200, {"content-type": "image/jpeg"}, b"x")
        bad = {"type": "photo", "url": f"{self.base}/missing"}
        good = {"type": "photo", "url": f"{self.base}/ok"}
        self.assertEqual([p.name for p in self.fetch({"status": "picker", "picker": [bad, good]})],
                         ["cobalt_download_1.jpg"])
        self.assertIsNone(self.fetch({"status": "picker", "picker": [bad]}))


class Quality(ServerCase):
    def test_normalize(self):
        for value, expected in ((1080, "1080"), ("720p", "720"), ("720", "720"), ("MAX", "max")):
            self.assertEqual(normalize_quality(value), expected)
        for value in ("best", "", "0", "10.5"):
            with self.assertRaises(ValueError):
                normalize_quality(value)

    def selected(self, quality, sizes):
        """Which of these sizes yt-dlp picks, given the arguments grab builds."""
        def fake_run(cmd, **_):
            self.cmd = cmd
            (self.dir / "v.mp4").touch()
            return CompletedProcess(cmd, 0)
        with patch("grab.download.run_ytdlp", side_effect=fake_run), \
             patch("grab.download._ytdlp_cookie_args", return_value=([], None)):
            download_ytdlp("https://youtube.com/watch?v=a", self.dir, quality)
        opts = yt_dlp.parse_options([a for a in self.cmd[self.cmd.index("--no-playlist"):] if a != "--write-info-json"])
        formats = [{"format_id": f"{w}x{h}", "url": "http://x", "ext": "mp4", "width": w, "height": h,
                    "vcodec": "avc1", "acodec": "none"} for w, h in sizes]
        formats.append({"format_id": "a", "url": "http://x", "ext": "m4a", "vcodec": "none", "acodec": "mp4a"})
        params = {"quiet": True, "simulate": True, "format": opts.ydl_opts["format"],
                  "format_sort": opts.ydl_opts["format_sort"]}
        with yt_dlp.YoutubeDL(params) as ydl:
            info = ydl.process_ie_result({"id": "1", "title": "t", "formats": formats, "extractor": "x",
                                          "extractor_key": "x", "webpage_url": "http://x"}, download=False)
        return info["format_id"].removesuffix("+a")

    def test_format_selection(self):
        tall = [(406, 720), (608, 1080), (1080, 1920), (2160, 3840)]
        wide = [(h, w) for w, h in tall]
        for quality, sizes, expected in (
            ("1080", tall, "1080x1920"), ("1080", wide, "1920x1080"),
            ("720p", wide, "1080x608"), ("max", wide, "3840x2160"), ("360", [(1920, 1080)], "1920x1080"),
        ):
            with self.subTest(quality=quality, sizes=sizes):
                self.assertEqual(self.selected(quality, sizes), expected)


class Images(ServerCase):
    def serve_png(self, size="50x50", source="xc:red"):
        magick("-size", size, source, self.dir / "src.png")
        body = (self.dir / "src.png").read_bytes()
        self.routes["/s.png"] = (200, {"content-type": "image/png"}, body)
        return f"{self.base}/s.png", len(body)

    def test_small_image_is_left_alone(self):
        url, size = self.serve_png()
        info = process_image_url(url, self.dir / "o", max_bytes=10 * 2**20, max_width=1920, max_height=1080)
        self.assertEqual((Path(info.path).name, info.size_bytes), ("s.png", size))

    def test_explicit_png_stays_png_even_when_shrunk(self):
        url, size = self.serve_png("300x300", "plasma:")
        info = process_image_url(url, self.dir / "o", convert_to="png", max_bytes=size // 3)
        self.assertEqual(info.format, "png")
        self.assertLessEqual(info.size_bytes, size // 3)

    def test_oversized_png_without_convert_becomes_webp(self):
        url, size = self.serve_png("300x300", "plasma:")
        info = process_image_url(url, self.dir / "o", max_bytes=size // 3)
        self.assertEqual(info.format, "webp")
        self.assertLessEqual(info.size_bytes, size // 3)


class Podcasts(ServerCase):
    def test_error_page_is_not_saved_as_audio(self):
        self.routes["/html"] = (200, {"content-type": "text/html"}, b"<html>")
        for path in ("/gone", "/html"):
            with self.assertRaises((httpx.HTTPStatusError, RuntimeError)):
                podcast._download_audio(self.base + path, self.dir, "ep.mp3")
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_apple_episode_is_looked_up_through_its_show(self):
        results = [{"wrapperType": "track", "trackId": 7}, {"trackId": 98, "episodeUrl": "no"},
                   {"trackId": 99, "trackName": "Right", "episodeUrl": "http://a/99.mp3"}]
        url = "https://podcasts.apple.com/us/podcast/slug/id7?i=99"
        reply = httpx.Response(200, json={"results": results}, request=httpx.Request("GET", url))
        with patch("grab.podcast.httpx.get", return_value=reply) as get:
            self.assertEqual(podcast._resolve_apple_podcast(url)["title"], "Right")
            self.assertEqual(get.call_args.kwargs["params"]["id"], "7")
            self.assertIsNone(podcast._resolve_apple_podcast(url.replace("i=99", "i=1")))

    def test_metadata_comes_from_this_episode(self):
        (self.dir / "Aaa old.info.json").write_text(json.dumps({"title": "Aaa old"}))
        audio = self.dir / "New v1.5 ep.mp3"
        audio.touch()
        (self.dir / "New v1.5 ep.info.json").write_text(json.dumps({"title": "New", "duration": 65}))
        with patch("grab.podcast.run_ytdlp", return_value=CompletedProcess([], 0, stdout=f"{audio}\n")) as run:
            info = podcast.process_podcast("https://show.podbean.com/e/new/", self.dir)
        self.assertEqual((info.title, info.path, info.duration), ("New", str(audio), "1m05s"))
        self.assertIn("--no-playlist", run.call_args.args[0])

    def test_feed_episodes_have_their_own_source(self):
        def feed(link1, link2):
            items = "".join(f'<item><title>{n}</title><link>{link}</link><enclosure url="http://a/{n}.mp3"/></item>'
                            for n, link in ((1, link1), (2, link2)))
            self.routes["/feed"] = (200, {}, f"<rss><channel><title>S</title>{items}</channel></rss>".encode())
            return [e["episode_url"] for e in podcast._parse_rss_feed(f"{self.base}/feed")]
        self.assertEqual(feed("http://p/1", "http://p/2"), ["http://p/1", "http://p/2"])
        self.assertEqual(feed("http://home", "http://home"), ["http://a/1.mp3", "http://a/2.mp3"])


class Articles(ServerCase):
    def test_refused_page_is_retried_with_cookies(self):
        body = "<html><body><article>" + "<p>" + "Real article sentence here. " * 40 + "</p></article></body></html>"
        request = httpx.Request("GET", "https://e.com/a")
        refused = httpx.HTTPStatusError("no", request=request, response=httpx.Response(403, request=request))
        with patch.object(article, "fetch_html", side_effect=[refused, body]), \
             patch.object(article, "_get_browser_cookies", return_value={"session": "1"}):
            self.assertIn("Real article", article.process_article("https://e.com/a", self.dir, "brave").text)

    def test_refusal_is_reported_when_nothing_helps(self):
        self.routes["/a"] = (403, {"content-type": "text/html"}, b"<html>login</html>")
        with patch.object(article, "_get_browser_cookies", return_value={}), \
             patch("trafilatura.fetch_url", return_value=None), self.assertRaises(httpx.HTTPStatusError):
            article.process_article(f"{self.base}/a", self.dir, "brave")
        self.assertEqual(list(self.dir.iterdir()), [])


class Subtitles(ServerCase):
    def test_only_the_requested_video(self):
        with patch.object(transcribe.subprocess, "run", return_value=CompletedProcess([], 1)) as run:
            transcribe._transcribe_ytdlp_subs("https://youtube.com/watch?v=a&list=b", self.dir, "en")
        self.assertIn("--no-playlist", run.call_args.args[0])

    def test_timeout_means_no_subtitles(self):
        with patch.object(transcribe.subprocess, "run", side_effect=subprocess.TimeoutExpired("yt-dlp", 60)):
            self.assertIsNone(transcribe._transcribe_ytdlp_subs("https://y/1", self.dir, "en"))
