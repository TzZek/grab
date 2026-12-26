import contextlib
import io
import json
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from helpers import TempDirCase, ffmpeg

from grab import cli, config, download
from grab.captions import split_segments
from grab.clip import ClipRange, clip_url, cut, parse_range, parse_time
from grab.obsidian import write_note
from grab.probe import probe
from grab.transcribe import TranscriptInfo, _get_url_from_sidecar

YT = "https://www.youtube.com/watch?v=abc"


class Ranges(unittest.TestCase):
    def test_times(self):
        for text, seconds in {"90": 90, "12:30": 750, "1:02:03.5": 3723.5, "1h2m3s": 3723, "45s": 45, "2m": 120}.items():
            self.assertEqual(parse_time(text), seconds, text)

    def test_ranges(self):
        for text, expected in {
            "12:30-13:45": (750, 825), " 90 - 120 ": (90, 120), "-0:30": (0, 30), "1:00-": (60, None),
            "12:30\u201313:45": (750, 825),
        }.items():
            self.assertEqual(parse_range(text), ClipRange(*expected), text)

    def test_nonsense_is_refused(self):
        for text in ("", "-", "12:30", "5-3", "5-5", "a-b", "1-2-3", "1:2:3:4-9"):
            with self.assertRaises(ValueError, msg=text):
                parse_range(text)

    def test_labels(self):
        self.assertEqual(parse_range("12:30-13:45").label, "12m30s-13m45s")
        self.assertEqual(parse_range("0.5-1:02:03").label, "0m00.5s-1h02m03s")
        self.assertEqual(parse_range("59.999-").label, "1m00s-end")

    def test_range_is_fitted_to_the_video(self):
        self.assertEqual(parse_range("5-99").within(20), ClipRange(5, 20))
        self.assertEqual(parse_range("5-").within(20), ClipRange(5, 20))
        with self.assertRaisesRegex(ValueError, "only 0m20s long"):
            parse_range("30-40").within(20)

    def test_links_are_distinct_and_open_at_the_start(self):
        a, b = parse_range("12:30-13:45"), parse_range("12:30-14:00")
        self.assertEqual(clip_url(f"{YT}&t=5s", a), f"{YT}&t=750s&end=825")
        self.assertEqual(clip_url("https://vimeo.com/1", a), "https://vimeo.com/1#t=750,825")
        for url in (YT, "https://youtu.be/abc", "https://www.twitch.tv/videos/1", "https://x.com/a/status/1"):
            self.assertEqual(len({url, clip_url(url, a), clip_url(url, b)}), 3)


class MediaCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.config = dict(config.DEFAULTS, output_dir=str(self.dir / "out"))
        self.source = self.dir / "talk v1.5.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc=s=320x180:d=12:r=10", "-f", "lavfi", "-i", "sine=d=12",
               "-g", "100", "-shortest", self.source)

    def run_cli(self, *argv):
        args = cli.build_parser().parse_args(list(argv))
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            cli.run_single(args.url, args, self.config)
        return json.loads(stdout.getvalue())


class Cutting(MediaCase):
    def test_cut_video_and_audio(self):
        audio = self.dir / "a.mp3"
        ffmpeg("-i", self.source, "-vn", audio)
        for source, suffix in ((self.source, ".mp4"), (audio, ".mp3")):
            out = cut(source, self.dir / "clips", parse_range("3.5-6"))
            self.assertEqual(out.suffix, suffix)
            self.assertAlmostEqual(probe(out).duration_seconds, 2.5, delta=0.15)

    def test_local_file(self):
        before = self.source.read_bytes()
        first = self.run_cli(str(self.source), "--clip", "2-5")
        second = self.run_cli(str(self.source), "--clip", "2-5")
        self.assertEqual(Path(first["path"]).name, "talk v1.5_0m02s-0m05s.mp4")
        self.assertNotEqual(first["path"], second["path"])
        self.assertAlmostEqual(first["duration_seconds"], 3, delta=0.15)
        self.assertEqual(self.source.read_bytes(), before)

    def test_local_clip_to_gif(self):
        info = self.run_cli(str(self.source), "--clip", "2-4", "--gif", "-o", str(self.dir / "x.gif"))
        self.assertEqual((Path(info["path"]).name, info["codec"]), ("x.gif", "gif"))

    def test_clip_subcommand(self):
        self.assertEqual(cli._expand_clip_command(["clip", "u", "1-2", "-p", "8"]), ["u", "--clip=1-2", "-p", "8"])

    def test_other_links_are_refused(self):
        for url in ("https://e.com/a.pdf", "https://www.instagram.com/stories/someone/"):
            with self.assertRaisesRegex(ValueError, "--clip"):
                self.run_cli(url, "--clip", "1-2")


class Downloading(TempDirCase):
    META = {"title": "Talk", "uploader": "Me", "webpage_url": YT, "duration": 12, "chapters": [1], "formats": [1]}

    def fetch(self, clip, partial_works=True):
        """Run download() with yt-dlp, ffmpeg and ffprobe replaced."""
        self.commands = []

        def fake_run(cmd, **_):
            self.commands.append(cmd)
            if "--download-sections" in cmd and not partial_works:
                return CompletedProcess(cmd, 1, stderr="ffmpeg exited with code 234")
            (self.dir / "Talk.mp4").touch()
            return CompletedProcess(cmd, 0)
        with patch.object(download.subprocess, "run", side_effect=fake_run), \
             patch.object(download, "fetch_metadata", return_value=self.META), \
             patch.object(download, "_ytdlp_cookie_args", return_value=([], None)), \
             patch.object(download, "cut", side_effect=lambda path, *_: path) as self.cut, \
             patch.object(download, "human_size"), patch.object(download, "probe"), \
             patch("grab.clip.probe") as clip_probe:
            clip_probe.return_value.duration_seconds = 3.0
            download.download(YT, self.dir, clip=parse_range(clip))
        return json.loads((self.dir / "Talk.info.json").read_text())

    def test_only_the_part_is_fetched(self):
        meta = self.fetch("2-5")
        self.assertIn("*2-5", self.commands[0])
        self.cut.assert_not_called()
        self.assertEqual((meta["title"], meta["duration"]), ("Talk (0m02s-0m05s)", 3))
        self.assertEqual(meta["webpage_url"], f"{YT}&t=2s&end=5")
        self.assertNotIn("chapters", meta)

    def test_falls_back_to_the_whole_file(self):
        self.fetch("2-5", partial_works=False)
        self.assertEqual(["--download-sections" in c for c in self.commands], [True, False])
        self.cut.assert_called_once()

    def test_range_past_the_end_fails_before_downloading(self):
        with self.assertRaisesRegex(ValueError, "only 0m12s long"):
            self.fetch("20-30")
        self.assertEqual(self.commands, [])


class Notes(TempDirCase):
    def test_clips_and_the_full_video_keep_separate_notes(self):
        for url in (YT, clip_url(YT, parse_range("1-5")), clip_url(YT, parse_range("1-9"))):
            write_note("s", self.dir, "n", meta={"title": "Talk", "webpage_url": url}, transcript="t")
        self.assertEqual(len(list(self.dir.rglob("*.md"))), 6)

    def test_full_video_subtitles_are_not_used_for_a_clip(self):
        (self.dir / "a.info.json").write_text(json.dumps({"webpage_url": YT, "clip": {"start": 1}}))
        self.assertIsNone(_get_url_from_sidecar(self.dir / "a.mp4"))


class Captions(MediaCase):
    def test_segments_become_short_lines(self):
        lines = split_segments([{"start": 10, "end": 20, "text": " one two three {four} " + "x" * 30}], 10)
        self.assertTrue(all(len(line["text"]) <= 10 for line in lines))
        self.assertEqual((lines[0]["start"], round(lines[-1]["end"], 6)), (10, 20))
        self.assertIn("(four)", " ".join(line["text"] for line in lines))
        self.assertEqual(split_segments([{"start": 1, "end": 2, "text": " "}], 10), [])

    def fake_transcribe(self, text):
        def run(input_path, output_dir, **kwargs):
            self.calls.append(kwargs)
            srt, js = Path(output_dir) / f"{input_path.stem}.srt", Path(output_dir) / f"{input_path.stem}.transcript.json"
            srt.write_text("srt")
            js.write_text(json.dumps({"segments": [{"start": 0, "end": 3, "text": text}]}))
            return TranscriptInfo(text=text, source="fake", srt_path=str(srt), json_path=str(js))
        self.calls = []
        return patch("grab.transcribe.transcribe", side_effect=run)

    def test_captions_change_the_picture_and_reuse_the_transcript(self):
        with self.fake_transcribe("HELLO THERE"):
            info = self.run_cli(str(self.source), "--clip", "2-5", "--captions", "--transcribe")
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.calls[0]["try_subs_first"])
        path = Path(info["path"])
        self.assertTrue(path.with_suffix(".srt").exists())
        plain = self.run_cli(str(self.source), "--clip", "2-5")
        frames = []
        for video in (path, plain["path"]):
            ffmpeg("-ss", "1", "-i", video, "-frames:v", "1", "-vf", "crop=iw:ih/3:0:ih*2/3,scale=96:24", self.dir / "f.ppm")
            frames.append((self.dir / "f.ppm").read_bytes())
        self.assertGreater(sum(abs(a - b) > 20 for a, b in zip(*frames, strict=True)), 100)

    def test_silence_is_not_an_error(self):
        with self.fake_transcribe(" "):
            info = self.run_cli(str(self.source), "--captions")
        self.assertEqual(Path(info["path"]).name, "talk v1.5_captioned.mp4")
