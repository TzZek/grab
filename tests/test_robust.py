"""Playlists, live streams, repeated runs, cancelling, and several links at once."""

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from helpers import ServerCase, TempDirCase, ffmpeg
from test_cli import YT, CliCase

from grab import cli, config, doctor, download, history, playlist, progress, summarize, tags, transcribe
from grab.naming import slugify
from grab.probe import probe
from grab.tags import DecisionError
from grab.util import fit_bytes, parse_srt, parse_subtitles, sanitize_filename

LIST = "https://www.youtube.com/playlist?list=PL1"


def flat(*numbers, **extra):
    return {"_type": "playlist", "title": "My list", "playlist_count": 5, "entries": [
        {"_type": "url", "url": f"https://youtube.com/watch?v={n}", "title": f"Video {n}", "duration": 60 * n}
        for n in numbers], **extra}


class Lists(TempDirCase):
    def test_items(self):
        self.assertIsNone(playlist.parse_items("all"))
        self.assertEqual([list(r) for r in playlist.parse_items(" 1-3, 7")], [[1, 2, 3], [7]])
        self.assertIn(500, playlist.parse_items("10-")[0])
        for bad in ("", "0", "3-1", "a", "1,,2", "-3"):
            with self.subTest(bad), self.assertRaises(ValueError):
                playlist.parse_items(bad)
        self.assertEqual(playlist.items_text([7, 1, 2, 3, 9, 10]), "1-3,7,9-10")

    def pick(self, info, items):
        with patch("grab.playlist.subprocess.run", return_value=CompletedProcess([], 0, json.dumps(info), "")) as run, \
             patch("grab.download._ytdlp_cookie_args", return_value=([], None)):
            found = playlist.pick(LIST, items)
        self.cmd = run.call_args.args[0]
        return [e.number for e in found.entries]

    def test_picking(self):
        self.assertEqual(self.pick(flat(1, 2, 3), "1,3"), [1, 3])
        self.assertIn("1:3", self.cmd)
        self.assertEqual(self.pick(flat(1, 2, 3), "all"), [1, 2, 3])
        self.assertNotIn("--playlist-items", self.cmd)
        with self.assertRaisesRegex(ValueError, "nothing at 9"):
            self.pick(flat(1, 2, 3), "9")
        with self.assertRaisesRegex(ValueError, "not one"):
            self.pick({"_type": "video", "title": "x"}, "all")

    def test_a_channel_means_its_videos_tab(self):
        channel = {"_type": "playlist", "title": "C", "playlist_count": 2, "entries": [flat(1, 2), flat(8)]}
        found = playlist.from_info(channel)
        self.assertEqual(([e.title for e in found.entries], found.total), (["Video 1", "Video 2"], None))

    def get(self, meta, **kwargs):
        with patch.object(download, "fetch_metadata", return_value=meta), \
             patch.object(download, "_ytdlp_cookie_args", return_value=([], None)), \
             patch.object(download, "run_ytdlp", **kwargs) as self.run:
            return download.download(YT, self.dir)

    def test_a_whole_list_is_never_fetched_by_accident(self):
        with self.assertRaisesRegex(RuntimeError, "a list of 5.*--items"):
            self.get(flat(1, 2))
        self.run.assert_not_called()
        # Not even if looking it up failed.
        with self.assertRaises(RuntimeError):
            self.get(None, return_value=CompletedProcess([], 0, "", ""))
        cmd = self.run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--playlist-items") + 1], "1")

    def test_live_streams_are_refused(self):
        with self.assertRaisesRegex(RuntimeError, "still live"):
            self.get({"title": "x", "is_live": True})
        self.run.assert_not_called()
        skipped = "[download] x does not pass filter (!is_live), skipping .."
        with self.assertRaisesRegex(RuntimeError, "still live"):
            self.get(None, return_value=CompletedProcess([], 0, skipped, ""))

    def test_a_post_with_several_videos_keeps_them_all(self):
        def fetch(cmd):
            self.assertNotIn("--playlist-items", cmd)
            for n in (1, 2):
                ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x64:d=0.2", self.dir / f"Post_0{n}.mp4")
            return CompletedProcess(cmd, 0, "", "")
        post = {"_type": "playlist", "uploader": "Me", "entries": [{"id": "1", "title": "a"}, {"id": "2", "title": "b"}]}
        found = self.get(post, side_effect=fetch)
        self.assertEqual([(Path(i.path).name, i.uploader) for i in found], [("Post_01.mp4", "Me"), ("Post_02.mp4", "Me")])

    def test_details_survive_a_cobalt_download(self):
        video = self.dir / "twitter_1.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc=s=64x64:d=0.2", video)
        meta = {"title": "Real title", "uploader": "Someone", "formats": [1]}
        with patch.object(download, "fetch_metadata", return_value=meta), \
             patch.object(download, "download_cobalt", return_value=video):
            info = download.download("https://x.com/a/status/1", self.dir, cobalt_api="http://x")
        self.assertEqual(info.uploader, "Someone")
        self.assertEqual(json.loads(video.with_suffix(".info.json").read_text()),
                         {"title": "Real title", "uploader": "Someone"})


class Repeating(CliCase):
    def test_links_to_the_same_thing(self):
        for a, b in (("https://youtu.be/abc?si=x", "https://www.youtube.com/watch?v=abc&list=PL&t=5"),
                     ("https://twitter.com/a/status/1?s=20", "https://x.com/a/status/1/"),
                     ("https://e.com/v?a=1&b=2&utm_source=z", "https://www.e.com/v?b=2&a=1")):
            self.assertEqual(history.link_key(a), history.link_key(b))
        self.assertNotEqual(history.link_key("https://e.com/?s=cats"), history.link_key("https://e.com/?s=dogs"))
        self.assertNotEqual(history.link_key(LIST), history.link_key(LIST + "2"))

    def test_the_same_thing_is_downloaded_once(self):
        self.make_video()
        first = self.run_cli()["path"]
        self.assertEqual(self.run_cli(url="https://youtu.be/abc?si=shared")["path"], first)
        self.download.assert_not_called()
        for argv in (["-q", "720"], ["--clip", "0-1"], ["-d", str(self.dir / "other")], ["--again"]):
            self.run_cli(*argv)
            self.download.assert_called_once()

        Path(first).write_bytes(b"changed")
        self.run_cli(url=YT)
        self.assertNotEqual(self.run_cli()["path"], first)

    def test_a_failed_step_does_not_lose_the_file_or_repeat_the_work(self):
        self.make_video()

        def speak(path, output_dir, *_):
            return transcribe._save_transcript([{"start": 0, "end": 1, "text": "hello"}], "en", "fake", path, output_dir)
        stderr = io.StringIO()
        with patch.dict(transcribe.BACKENDS, {"fake": speak}), \
             patch.object(transcribe, "_transcribe_ytdlp_subs", return_value=None), \
             patch("grab.summarize.summarize", side_effect=RuntimeError("model is down")) as summary:
            self.config["transcribe_backend"] = "fake"
            with contextlib.redirect_stderr(stderr), self.assertRaisesRegex(RuntimeError, "model is down"):
                self.run_cli("--summarize")
            self.assertIn("saved: ", stderr.getvalue())
            self.assertIn("continues from there", stderr.getvalue())

            transcribe.BACKENDS["fake"] = None  # would fail if it were used again
            summary.side_effect = None
            self.run_cli("--summarize")
            self.download.assert_not_called()
            self.assertEqual(summary.call_args.kwargs["text"], "hello")

    def test_a_broken_history_is_ignored(self):
        self.make_video()
        history.history_file().parent.mkdir(parents=True, exist_ok=True)
        history.history_file().write_text('{"link": "youtube.com/abc"}\n[]\n{"li')
        self.run_cli()
        self.download.assert_called_once()

    def main(self, *argv):
        stdout = io.StringIO()
        with patch.object(sys, "argv", ["grab", *argv]), patch.object(cli, "load_config", return_value=self.config), \
             patch.object(signal, "signal"), contextlib.redirect_stdout(stdout), \
             contextlib.redirect_stderr(stdout), self.assertRaises(SystemExit) as stop:
            cli.main()
        self.said = stdout.getvalue()
        return stop.exception.code

    def test_exit_codes(self):
        bad = "http://127.0.0.1:1/x"
        urls = self.dir / "urls"
        urls.write_text(f"{bad}\n")
        self.assertEqual(self.main("--batch", str(urls)), 1)
        self.assertEqual(self.main(bad, "-q", "720", bad), 1)
        self.assertIn("2 of 2 URLs failed", self.said)
        self.assertEqual(self.main(bad, bad, "-o", "x.mp4"), 1)
        self.assertIn("-o names a single file", self.said)
        self.assertEqual(self.main(YT, "--vault"), 2)
        self.assertIn("obsidian_vault", self.said)
        self.assertEqual(self.main(YT, "--items", "x"), 2)

    def test_several_links_with_flags_between_them(self):
        with patch.object(cli, "run_single") as run:
            self.assertEqual(self.main("-a", "https://a", "-q", "720", "https://b"), 0)
        self.assertEqual([c.args[0] for c in run.call_args_list], ["https://a", "https://b"])
        self.assertEqual(run.call_args.args[1].quality, "720")

    def test_playlist_items_run_one_by_one(self):
        found = playlist.Playlist("L", tuple(playlist.Entry(n, f"https://youtu.be/{n}", "t") for n in (1, 3)), 5)
        self.make_video()
        seen = []

        def fake_download(url, **_):
            seen.append(url)
            if url.endswith("3"):
                raise RuntimeError("private video")
            return probe(self.video)
        with patch("grab.playlist.pick", return_value=found), patch.object(cli, "download", side_effect=fake_download):
            self.assertEqual(self.main(LIST, "--items", "1,3"), 1)
        self.assertEqual(seen, ["https://youtu.be/1", "https://youtu.be/3"])
        self.assertIn("1 of 2 videos failed", self.said)


class Stopping(TempDirCase):
    def test_a_terminated_job_takes_everything_with_it(self):
        video = self.dir / "long.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1280x720:d=60", "-c:v", "libx264", "-preset", "ultrafast", video)
        tmp, out = self.dir / "tmp", self.dir / "out"
        tmp.mkdir()
        job = subprocess.Popen(
            [sys.executable, "-m", "grab.cli", "clip", str(video), "0:00-", "-p", "300KB", "-d", str(out)],
            env={**os.environ, "TMPDIR": str(tmp)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, process_group=0)
        self.addCleanup(lambda: job.poll() is None and os.killpg(job.pid, signal.SIGKILL))

        def children():
            return subprocess.run(["pgrep", "-g", str(job.pid), "ffmpeg"], capture_output=True, text=True).stdout.split()
        deadline = time.monotonic() + 15
        while not children() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(children())
        os.killpg(job.pid, signal.SIGTERM)
        self.assertEqual(job.wait(10), 143)
        self.assertEqual(children(), [])
        self.assertEqual(list(tmp.iterdir()), [])
        self.assertEqual(list(out.iterdir()) if out.exists() else [], [])


class Showing(ServerCase):
    def lines(self, action):
        err = io.StringIO()
        with patch.dict(os.environ, {"GRAB_PROGRESS": "1"}), patch.object(progress.Progress, "INTERVAL", 0), \
             contextlib.redirect_stderr(err):
            action()
        return [line[1:] for line in err.getvalue().split("\n") if line.startswith(progress.MARK)]

    def test_download(self):
        shown = self.lines(lambda: list(progress.track([b"x" * 1024] * 4, "downloading", "4096")))
        self.assertTrue(shown[1].startswith("downloading  50%  2.0 KB of 4.0 KB"), shown)
        self.assertEqual(shown[-1], "")  # cleared at the end

    def test_ytdlp_lines_are_read_and_removed(self):
        fake = f"print('{progress.MARK}50|100|NA|10|5|avc1|none'); print('kept')"
        results = []
        shown = self.lines(lambda: results.append(progress.run_ytdlp([sys.executable, "-c", fake])))
        self.assertEqual(shown[0], "video  50%  50.0 B of 100.0 B  10.0 B/s  0:05 left")
        self.assertEqual((results[0].stdout, results[0].returncode), ("kept\n", 0))

    def test_ffmpeg(self):
        out = self.dir / "a.mp4"
        source = ["-f", "lavfi", "-i", "testsrc2=s=1280x720:d=8"]
        shown = self.lines(lambda: progress.run_ffmpeg([*source, str(out)], "cutting", 8))
        self.assertTrue(any(line.startswith("cutting  ") and "%" in line for line in shown), shown)
        with self.assertRaisesRegex(RuntimeError, "No such file"):
            progress.run_ffmpeg(["-i", str(self.dir / "nope"), str(out)])

    def test_nothing_without_a_terminal(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            list(progress.track([b"x"] * 3, "downloading", None))
        self.assertEqual(err.getvalue(), "")


class Words(ServerCase):
    def test_titles_in_any_script(self):
        for title, slug in (("\u65e5\u672c\u8a9e\u306e \u30bf\u30a4\u30c8\u30eb\uff01", "\u65e5\u672c\u8a9e\u306e-\u30bf\u30a4\u30c8\u30eb"),
                            ("\u041f\u0440\u0438\u0432\u0435\u0442, \u043c\u0438\u0440", "\u043f\u0440\u0438\u0432\u0435\u0442-\u043c\u0438\u0440"),
                            ("Caf\u00e9 D\u00e9j\u00e0 vu", "cafe-deja-vu"), ("\u0939\u093f\u0928\u094d\u0926\u0940", "\u0939\u093f\u0928\u094d\u0926\u0940"),
                            ("I \u2764\ufe0f it_all", "i-it-all"), ("\U0001f389", "untitled")):
            self.assertEqual(slugify(title), slug)
        self.assertLessEqual(len(slugify("\u8a9e" * 99).encode()), 90)
        self.assertLessEqual(len(sanitize_filename("\U0001f389" * 99).encode()), 200)
        self.assertEqual(fit_bytes("a\u8a9e", 3), "a")

    VTT = ("WEBVTT\nKind: captions\nLanguage: en\n\nNOTE internal\n\n00:01.000 --> 00:03.500 align:start\n"
           "<c.color>Hello</c> &amp; hi\n\n7\n01:00:03.000 --> 01:00:04.000\n42\n")

    def test_subtitle_formats(self):
        self.assertEqual(parse_subtitles(self.VTT), [{"start": 1.0, "end": 3.5, "text": "Hello & hi"},
                                                     {"start": 3603.0, "end": 3604.0, "text": "42"}])
        tight = "1\n00:00:01,000 --> 00:00:02,000\none\n2\n00:00:02,000 --> 00:00:03,000\ntwo\n"
        self.assertEqual(parse_srt(tight), "one two")

    def test_subtitles_become_a_timed_transcript(self):
        def fake(cmd, **_):
            Path(cmd[cmd.index("-o") + 1] + ".en-US.vtt").write_text(self.VTT)
            return CompletedProcess(cmd, 0)
        with patch.object(transcribe.subprocess, "run", side_effect=fake):
            found = transcribe._transcribe_ytdlp_subs("https://y/1", self.dir, "en", stem="Talk v1.5")
        self.assertEqual((found.text, len(found.segments)), ("Hello & hi 42", 2))
        self.assertNotIn("WEBVTT", (self.dir / "Talk v1.5.srt").read_text())

    def test_tags_come_from_the_summary_model_when_the_tagger_is_down(self):
        replies = iter(["A summary.", "Tags: ai, made-up, cloud"])
        with patch.dict(summarize.BACKENDS, {"ollama": lambda **_: next(replies)}), \
             patch("grab.tags.decide_tags", side_effect=DecisionError("refused")):
            info = summarize.summarize("text", taxonomy="ai, cloud, privacy", tags_backend="decision")
        self.assertEqual((info.summary, info.tags), ("A summary.", ["ai", "cloud"]))

    def test_a_topic_is_only_picked_if_one_fits(self):
        topics = ["ai", "cloud"]
        self.assertIn(tags.NO_TOPIC, tags.build_request("text", topics, "m")["questions"]["primary"]["criteria"])
        low = {"tag:ai": {"noul": 0.1}, "tag:cloud": {"noul": 0.2}}
        self.assertEqual(tags.pick_tags({**low, "primary": {"choice": "ai"}}, topics, 0.5, 5), ["ai"])
        self.assertEqual(tags.pick_tags({**low, "primary": {"choice": tags.NO_TOPIC}}, topics, 0.5, 5), [])
        self.assertEqual(tags.pick_tags({"tag:ai": {"noul": 0.8}, "primary": {"choice": tags.NO_TOPIC}}, topics, 0.5, 5), ["ai"])

    def test_doctor_says_whether_cobalt_could_start(self):
        def check(cfg=None, **docker):
            with patch.object(doctor.subprocess, "run", **docker), patch.object(doctor.shutil, "which", return_value="/bin/docker"), \
                    patch.dict(os.environ, {"GRAB_COBALT_API": ""}), patch.object(doctor, "_http_up", return_value=False):
                return doctor._cobalt(cfg or {})
        self.assertEqual(check(return_value=CompletedProcess([], 0, "29", ""))[0], "ok")
        self.assertIn("permission denied", check(return_value=CompletedProcess([], 1, "", "x\npermission denied"))[2])
        self.assertEqual(check(side_effect=subprocess.TimeoutExpired("docker", 10))[0], "warn")
        self.assertIn("http://pc:1", check({"cobalt_api": "http://pc:1"})[2])

    def doctor_rows(self, cfg, tags):
        """All rows for a computer without saved logins, so nothing asks YouTube about them."""
        with patch.object(doctor, "_http_json", return_value=tags), patch("grab.cobalt.COOKIES_PATH", self.dir / "none.json"), \
                patch.object(doctor, "_cobalt", return_value=("ok", "cobalt", "")):
            return doctor.run_checks(cfg)

    def test_doctor_says_when_the_tag_model_is_missing(self):
        found = {"tags_backend": "decision", "tags_api_base": "http://localhost:1", "tags_model": "kev:9b"}
        for names, status in ((["kev:9b"], "ok"), (["other"], "warn")):
            rows = self.doctor_rows(found, {"models": [{"name": n} for n in names]})
            self.assertEqual([s for s, name, _ in rows if name == "decision tagger"], [status])

    def test_doctor_only_warns_about_ollama(self):
        def check(tags, model=""):
            rows = self.doctor_rows({"summarize_backend": "ollama", "summarize_model": model}, tags)
            return [(status, detail) for status, name, detail in rows if name.startswith("ollama")]
        [(status, detail)] = check(None)
        self.assertEqual(status, "warn")
        self.assertIn("only summaries and notes need it", detail)
        pulled = {"models": [{"name": "llama3.2:latest"}]}
        self.assertEqual(check(pulled), [("ok", "llama3.2")])  # what is used when no model is set
        self.assertEqual(check(pulled, "qwen3.8:27b")[0][0], "warn")


class Settings(TempDirCase):
    def test_only_the_changed_line_changes(self):
        file = self.dir / "config.toml"
        before = ('# my notes\noutput_dir = "~/media"  # home\ndefault_quality = "1080" # best\n'
                  'note_title_max = 60\n\n[profiles.x]\ndefault_quality = "360"\n\n[mine]\na = [1, 2]\n')
        file.write_text(before)
        with patch.object(config, "CONFIG_DIR", self.dir), patch.object(config, "CONFIG_FILE", file):
            config.set_value("default_quality", "720")
            self.assertEqual(file.read_text(), before.replace('"1080"', '"720"'))
            config.set_value("obsidian_vault", "~/vault")
            self.assertEqual(file.read_text().splitlines()[4], 'obsidian_vault = "~/vault"')
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            file.write_text('auto_tags_taxonomy = """\na, b"""\n[mine]\na = [1, 2]\n')
            config.set_value("auto_tags_taxonomy", "c")
            self.assertEqual(config._read_raw(), {"auto_tags_taxonomy": "c", "mine": {"a": [1, 2]}})
            self.assertEqual([p.name for p in self.dir.iterdir()], ["config.toml"])

    def test_a_linked_config_file_stays_linked(self):
        real, file = self.dir / "dotfiles.toml", self.dir / "config.toml"
        file.symlink_to(real)
        with patch.object(config, "CONFIG_DIR", self.dir), patch.object(config, "CONFIG_FILE", file):
            config.set_value("default_quality", "720")
        self.assertTrue(file.is_symlink())
        self.assertIn("720", real.read_text())


if __name__ == "__main__":
    unittest.main()
