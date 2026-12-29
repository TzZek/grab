import contextlib
import io
import json
import os
import tomllib
from pathlib import Path
from unittest.mock import patch

import httpx
from helpers import TempDirCase, ffmpeg, magick

from grab import cli, cobalt, config, pdf
from grab.podcast import PodcastInfo
from grab.probe import probe

YT = "https://youtube.com/watch?v=abc"


class CliCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.out = self.dir / "out"
        self.config = dict(config.DEFAULTS, output_dir=str(self.out))
        self.video = self.dir / "src" / "clip.mp4"
        self.video.parent.mkdir()

    def make_video(self, seconds=1):
        ffmpeg("-f", "lavfi", "-i", f"testsrc=s=160x90:d={seconds}", "-f", "lavfi", "-i", f"sine=d={seconds}",
               "-shortest", self.video)

    def run_cli(self, *argv, result=None, url=YT):
        """Run one URL with download() replaced. Returns the parsed stdout."""
        args = cli.build_parser().parse_args(list(argv))
        stdout = io.StringIO()
        with patch.object(cli, "download", return_value=result or probe(self.video)) as self.download, \
             contextlib.redirect_stdout(stdout):
            cli.run_single(url, args, self.config)
        return json.loads(stdout.getvalue())

    def saved(self):
        return sorted(p.name for p in self.out.rglob("*") if p.is_file())


class Media(CliCase):
    def test_batch_compresses(self):
        # In a batch args.url is None; the filename must come from the list.
        self.make_video(8)
        urls = self.dir / "urls.txt"
        urls.write_text(f"{YT}\n")
        args = cli.build_parser().parse_args(["--batch", str(urls), "-p", "60KB"])
        with patch.object(cli, "download", return_value=probe(self.video)), \
             contextlib.redirect_stdout(io.StringIO()) as stdout:
            cli.run_batch(str(urls), args, self.config)
        self.assertLessEqual(json.loads(stdout.getvalue())["size_bytes"], 60 * 1024)

    def test_batch_survives_an_unreachable_url(self):
        self.make_video()
        urls = self.dir / "urls.txt"
        urls.write_text(f"http://127.0.0.1:1/x\n{YT}\n")
        args = cli.build_parser().parse_args(["--batch", str(urls)])
        with patch.object(cli, "download", return_value=probe(self.video)), \
             contextlib.redirect_stdout(io.StringIO()):
            cli.run_batch(str(urls), args, self.config)
        self.assertEqual(len(self.saved()), 1)

    def test_gif_with_output_name(self):
        self.make_video()
        target = self.dir / "named" / "clip.gif"
        target.parent.mkdir()
        target.with_suffix(".mp4").write_text("mine")
        self.assertEqual(self.run_cli("--gif", "-o", str(target))["path"], str(target.resolve()))
        self.assertEqual(probe(target).codec, "gif")
        self.assertEqual(target.with_suffix(".mp4").read_text(), "mine")

    def test_gif_from_a_post_that_already_is_one(self):
        self.make_video()
        gif = self.video.with_suffix(".gif")
        ffmpeg("-i", self.video, gif)
        self.assertEqual(self.run_cli("--gif", result=probe(gif))["codec"], "gif")

    def test_download_directory_is_removed(self):
        self.make_video()
        self.run_cli()
        used = Path(self.download.call_args.kwargs["output_dir"])
        self.assertFalse(used.exists())
        self.assertEqual(len(self.saved()), 1)

    def test_audio_with_preset_stays_audio(self):
        audio = self.dir / "src" / "a.mp3"
        ffmpeg("-f", "lavfi", "-i", "sine=d=20", "-b:a", "320k", audio)
        info = self.run_cli("-a", "-p", "300KB", result=probe(audio))
        self.assertEqual((Path(info["path"]).suffix, info["audio_codec"]), (".mp3", "mp3"))
        self.assertLessEqual(info["size_bytes"], 300 * 1024)

    def test_second_carousel_keeps_the_first(self):
        def carousel(folder, *colors):
            d = self.dir / folder
            d.mkdir()
            for i, color in enumerate(colors):
                magick("-size", "20x20", f"xc:{color}", d / f"cobalt_download_{i}.jpg")
            return [probe(p) for p in sorted(d.iterdir())]
        first = self.run_cli(result=carousel("a", "red", "blue"))
        before = [Path(i["path"]).read_bytes() for i in first]
        self.run_cli("--again", result=carousel("b", "green", "white"))
        self.assertEqual([Path(i["path"]).read_bytes() for i in first], before)
        self.assertEqual(len(self.saved()), 4)

    def test_a_post_with_nothing_but_photos_goes_to_the_images(self):
        self.make_video()
        photo = self.dir / "a.jpg"
        magick("-size", "20x20", "xc:red", photo)
        for flags, result, folder in (((), probe(photo), "images"), ((), [probe(photo)] * 2, "images"),
                                      ((), [probe(photo), probe(self.video)], "videos"),  # a post stays together
                                      ((), probe(self.video), "videos"), (("-d", str(self.dir / "mine")), probe(photo), "mine")):
            saved = self.run_cli("--again", *flags, result=result)
            for info in saved if isinstance(result, list) else [saved]:
                self.assertEqual(Path(info["path"]).parent.name, folder)
        found = self.run_cli()  # known from before
        self.assertEqual(Path(found["path"]).parent.name, "videos")
        self.download.assert_not_called()


class Pipeline(CliCase):
    def test_podcast_goes_to_the_podcast_folder(self):
        (self.dir / "a.mp3").touch()
        info = PodcastInfo("https://p/feed", "Real Title", "Show", str(self.dir / "a.mp3"), "5m00s", "", "",
                           episode_url="https://p/ep1")
        args = cli.build_parser().parse_args(["u", "--vault"])
        with patch("grab.podcast.process_podcast", return_value=info), \
             patch.object(cli, "_summarize_to_vault") as summarize, \
             patch("grab.transcribe.transcribe") as transcribe, contextlib.redirect_stdout(io.StringIO()):
            cli.run_podcast("https://p/feed", args, self.config)
        kwargs = summarize.call_args.kwargs
        self.assertEqual((kwargs["content_type"], kwargs["folder_key"]), ("podcast-note", "obsidian_podcast_folder"))
        self.assertEqual((kwargs["meta"]["title"], kwargs["meta"]["show"]), ("Real Title", "Show"))
        self.assertEqual(kwargs["meta"]["source"], "https://p/ep1")
        self.assertFalse(transcribe.call_args.kwargs["try_subs_first"])

    def test_unquoted_booleans_in_config(self):
        args = cli.build_parser().parse_args(["u", "--summarize"])
        for value, expected in ((True, True), (False, False), ("false", False)):
            with patch("grab.summarize.summarize") as summarize:
                cli._summarize_to_vault("t", "u", args, dict(self.config, auto_tags=value), "video-note",
                                        "obsidian_folder", "x", self.dir / "s.md")
            self.assertIs(summarize.call_args.kwargs["auto_tags"], expected)


class Flags(CliCase):
    def test_explicit_flags_beat_the_profile(self):
        profile = {"preset": "telegram", "quality": 480, "archive": True, "keep": True}
        for argv in (["u", "-p8", "-q720", "--no-archive"], ["u", "--pres", "8", "--qual=720", "--no-archive"]):
            args = cli.build_parser().parse_args(argv)
            cli._apply_profile(args, profile, cli._user_set_dests(cli.build_parser(), argv))
            self.assertEqual((args.preset, args.quality, args.archive, args.keep), ("8", "720", False, True))

    def test_bad_quality_fails_before_downloading(self):
        with patch.object(cli.sys, "argv", ["grab", YT, "-q", "best"]), patch.object(cli, "run_single") as run, \
             patch.object(cli, "load_config", return_value=self.config), self.assertRaises(SystemExit):
            cli.main()
        run.assert_not_called()

    def test_standalone_pdf_keeps_its_file(self):
        source = self.dir / "doc.pdf"
        magick("-size", "20x20", "xc:red", source)

        def fake_download(url, output_dir):
            output_dir.mkdir(parents=True, exist_ok=True)
            return Path(source.replace(output_dir / "doc.pdf"))
        with patch.object(pdf, "download_pdf", side_effect=fake_download), \
             patch("grab.config.load", return_value=self.config), \
             patch("sys.argv", ["grab-pdf", "https://e.com/doc.pdf"]), \
             contextlib.redirect_stdout(io.StringIO()) as stdout:
            pdf.main()
        self.assertTrue(Path(json.loads(stdout.getvalue())["path"]).is_file())


class ConfigFile(TempDirCase):
    def setUp(self):
        super().setUp()
        self.file = self.dir / "config.toml"
        for name, value in (("CONFIG_DIR", self.dir), ("CONFIG_FILE", self.file)):
            p = patch.object(config, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_any_value_survives_a_round_trip(self):
        self.file.write_text('auto_tags = true\nnote_title_max = 60\n[profiles."my one"]\nquality = 720\n'
                             'preset = "a\\"b"\nthreshold = 0.5\n')
        for value in ('Say "hi"', "C:\\new\\table", "two\nlines", "caf\u00e9", ""):
            config.set_value("summarize_prompt", value)
            self.assertEqual(config.load()["summarize_prompt"], value)
        loaded = tomllib.loads(self.file.read_text())
        self.assertIs(loaded["auto_tags"], True)
        self.assertEqual(loaded["note_title_max"], 60)
        self.assertEqual(loaded["profiles"], {"my one": {"quality": 720, "preset": 'a"b', "threshold": 0.5}})


class Cobalt(TempDirCase):
    def setUp(self):
        super().setUp()
        self.cookies = self.dir / "cookies.json"
        p = patch.object(cobalt, "COOKIES_PATH", self.cookies)
        p.start()
        self.addCleanup(p.stop)

    def test_cookies_are_private(self):
        self.cookies.write_text("{}")
        self.cookies.chmod(0o644)
        with patch.object(cobalt, "extract_cookies", return_value={"twitter": ["a=b"]}):
            cobalt.sync_cookies("brave")
        self.assertEqual(self.cookies.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.cookies.read_text()), {"twitter": ["a=b"]})

    def test_a_login_is_only_replaced_by_a_login(self):
        saved = {"twitter": ["auth_token=old"], "reddit": ["reddit_session=old"]}
        self.cookies.write_text(json.dumps(saved))
        visitor = {"twitter": ["guest_id=1; ct0=2"], "reddit": ["token_v2=x"]}
        with patch.object(cobalt, "extract_cookies", return_value=visitor):
            self.assertFalse(cobalt.sync_cookies("brave"))
        self.assertEqual(json.loads(self.cookies.read_text()), saved)
        with patch.object(cobalt, "extract_cookies", return_value={**visitor, "twitter": ["ct0=2; auth_token=new"]}):
            self.assertTrue(cobalt.sync_cookies("brave"))
        self.assertEqual(json.loads(self.cookies.read_text()), {**saved, "twitter": ["ct0=2; auth_token=new"]})

    def test_container_is_local_and_can_read_the_cookies(self):
        self.cookies.write_text("{}")
        self.cookies.chmod(0o644)
        with patch.object(cobalt, "is_running", return_value=False), patch.object(cobalt, "_has_docker", return_value=True), \
             patch.object(cobalt, "_container_exists", return_value=False), patch.object(cobalt, "_run") as run, \
             patch("httpx.get", return_value=httpx.Response(200)):
            cobalt.start()
        cmd = run.call_args.args[0]
        self.assertIn("127.0.0.1:9000:9000", cmd)
        self.assertIn(f"{os.getuid()}:{os.getgid()}", cmd)
        self.assertEqual(self.cookies.stat().st_mode & 0o777, 0o600)

    def test_running_container_is_left_alone(self):
        with patch.object(cobalt, "is_running", return_value=True), patch.object(cobalt.atexit, "register") as register:
            cobalt.ensure_running()
        register.assert_not_called()

    def test_twitter_cookies_reach_the_api_host(self):
        from grab.download import _ytdlp_cookie_args
        self.cookies.write_text('{"twitter": ["auth_token=x"]}')
        args, path = _ytdlp_cookie_args("https://x.com/a/status/1", "")
        self.addCleanup(os.unlink, path)
        self.assertIn(".x.com\tTRUE", Path(path).read_text())
