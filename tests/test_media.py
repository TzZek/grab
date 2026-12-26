import os
import unittest

from helpers import TempDirCase, ffmpeg

from grab.compress import _plan_bitrates, compress
from grab.gif import to_gif
from grab.probe import probe


class Compress(TempDirCase):
    def video(self, seconds, size="640x360", audio=True):
        path = self.dir / "in.mp4"
        sound = ["-f", "lavfi", "-i", f"anoisesrc=d={seconds}", "-c:a", "aac", "-b:a", "192k", "-shortest"]
        ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={size}:d={seconds}:r=15", *(sound if audio else []),
               "-preset", "ultrafast", path)
        return path

    def test_tight_budget_keeps_video_and_fits(self):
        # 100 kbps: less than the old fixed 128k audio alone.
        target = 100 * 1000 // 8 * 40
        info = compress(self.video(40), target_bytes=target, output_path=self.dir / "o.mp4")
        self.assertLessEqual(info.size_bytes, target)
        self.assertEqual((info.codec, info.audio_codec), ("h264", "aac"))

    def test_impossible_video_budget_fits_as_audio(self):
        target = 50 * 1000 // 8 * 40
        info = compress(self.video(40), target_bytes=target, output_path=self.dir / "o.mp4")
        self.assertLessEqual(info.size_bytes, target)
        self.assertEqual((info.codec, info.audio_codec), (None, "aac"))

    def test_vertical_and_silent(self):
        info = compress(self.video(10, "360x640", audio=False), target_bytes=250_000, output_path=self.dir / "o.mp4")
        self.assertLessEqual(info.size_bytes, 250_000)
        self.assertLess(info.width, info.height)
        self.assertIsNone(info.audio_codec)

    def test_leaves_the_working_directory_alone(self):
        source, cwd = self.video(5), self.dir / "cwd"
        cwd.mkdir()
        (cwd / "ffmpeg2pass-mine.log").touch()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(cwd)
        compress(source, target_bytes=100_000, output_path=self.dir / "o.mp4")
        self.assertEqual(os.listdir(cwd), ["ffmpeg2pass-mine.log"])


class Plan(unittest.TestCase):
    def test_generous_budget_is_unchanged(self):
        self.assertEqual(_plan_bitrates(2000, 128, True, True), (1872, 128))

    def test_audio_gives_way_first(self):
        self.assertEqual(_plan_bitrates(240, 128, True, True), (160, 80))
        self.assertEqual(_plan_bitrates(60, 128, True, True), (0, 60))


class Gif(TempDirCase):
    def test_small_gif_loses_width(self):
        source = self.dir / "in.gif"
        ffmpeg("-f", "lavfi", "-i", "mandelbrot=s=320x320:r=15", "-t", "1", source)
        target = source.stat().st_size // 6
        info = to_gif(source, self.dir / "o.gif", max_bytes=target, width=1920)
        self.assertLessEqual(info.size_bytes, target)
        self.assertLess(info.width, probe(source).width)
