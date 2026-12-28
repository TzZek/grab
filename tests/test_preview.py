import signal
import asyncio
import base64
import json
import re
import subprocess
import time
import unittest
import zlib
from unittest.mock import MagicMock, patch

from helpers import ServerCase, TempDirCase, ffmpeg
from rich.cells import cell_len

from grab import graphics, preview
from grab.clip import clock, parse_time
from grab.graphics import Box
from grab.preview import Chapter, PreviewError, Source
from grab.tui import GrabApp

BOX = Box(16, 6)


def average(frame: bytes) -> list[int]:
    return [round(sum(frame[c::3]) / (len(frame) / 3)) for c in range(3)]


def red_then_blue(path, *extra):
    """Three seconds of red, then three of blue."""
    ffmpeg("-f", "lavfi", "-i", "color=red:s=320x180:r=10:d=3", "-f", "lavfi", "-i", "color=blue:s=320x180:r=10:d=3",
           "-filter_complex", "concat=n=2:v=1:a=0", "-pix_fmt", "yuv420p", *extra, path)


class Times(unittest.TestCase):
    def test_clock_reads_back(self):
        for seconds, text in ((0, "0:00"), (750, "12:30"), (3723.5, "1:02:03.5"), (59.25, "0:59.25"), (10, "0:10")):
            self.assertEqual(clock(seconds), text)
            self.assertEqual(parse_time(text), seconds)

    def test_end_picture_is_inside_the_video(self):
        self.assertAlmostEqual(preview.end_time(Source("a", duration=6), None), 5.9)
        self.assertAlmostEqual(preview.end_time(Source("a", duration=6), 60), 5.9)
        self.assertAlmostEqual(preview.end_time(Source("a"), 4), 3.9)
        self.assertIsNone(preview.end_time(Source("a"), None))


class Cells(unittest.TestCase):
    def test_every_pattern_has_its_own_character(self):
        self.assertEqual(len(set(graphics._SEXTANTS)), 64)
        self.assertEqual((graphics._SEXTANTS[1], graphics._SEXTANTS[62]), ("\U0001fb00", "\U0001fb3b"))

    def test_two_colours_keep_their_place(self):
        # One cell: top left pixel white, the other five blue.
        frame = bytes([255] * 3 + [0, 0, 200] * 5)
        self.assertEqual(graphics.to_cells(frame, Box(1, 1)), [[("\U0001fb00", 0xFFFFFF, 0x0000C8)]])


def screen(replies: str, cell=(7, 17)) -> graphics.Terminal:
    """What detect() makes of a terminal that answers like this."""
    with patch("grab.graphics._ask", return_value=replies), patch("grab.graphics._cell_size", return_value=cell), \
         patch("sys.__stdin__") as stdin, patch("sys.__stderr__") as stderr:
        stdin.isatty.return_value = stderr.isatty.return_value = True
        return graphics.detect()


class Detection(unittest.TestCase):
    """The replies are what these terminals really send."""
    def test_terminals(self):
        ok = "\033_Gi=1;OK\033\\"
        for name, replies, mode in (
            ("ghostty", f"\033P>|ghostty 1.4.0\033\\{ok}\033[?62;22;52c", "kitty"),
            ("foot", "\033P>|foot(1.28.0)\033\\\033[6;17;7t\033[?62;4;22;28;29;52c", "sixel"),
            ("kitty images, but no placeholders", f"\033P>|Konsole 25\033\\{ok}\033[?62;1;4c", "sixel"),
            ("tmux", "\033P>|tmux 3.6\033\\\033[?1;2;4c", "blocks"),
            ("alacritty", "\033[?6c", "blocks"),
            ("level 4 terminal without sixel", "\033[?4;6c", "blocks"),
            ("silent", "", "blocks"),
        ):
            self.assertEqual(screen(replies).mode, mode, name)

    def test_cell_size_is_asked_for_when_the_system_does_not_know(self):
        self.assertEqual(screen("\033[6;17;7t\033[?62;4c", cell=(0, 0)), graphics.Terminal("sixel", (7, 17)))
        self.assertEqual(screen("\033[?62;4c", cell=(0, 0)).mode, "blocks")

    def test_not_a_terminal(self):
        with patch("sys.__stdin__", None):
            self.assertEqual(graphics.detect(), graphics.Terminal())


class Images(TempDirCase, unittest.IsolatedAsyncioTestCase):
    async def _frame(self, box):
        video = self.dir / "v.mp4"
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:d=1", "-pix_fmt", "yuv420p", video)
        return await preview.still(Source(str(video)), 0.5, box)

    async def test_sixel_rows_decode_to_the_original(self):
        import numpy as np
        for cell in ((7, 17), (8, 18), (10, 23)):  # row heights that do and do not divide by six
            box = Box(30, 6, "102030", "sixel", cell)
            frame = await self._frame(box)
            w, h = box.pixels
            palette = np.frombuffer(frame, np.uint8, 1024, w * h).reshape(256, 4)[:, 2::-1]
            wanted = palette[np.frombuffer(frame, np.uint8, w * h)].reshape(h, w, 3).astype(int)
            rows = graphics.to_sixel(frame, box)
            self.assertEqual(len(rows), 6)
            for y, row in enumerate(rows):
                (self.dir / "row.six").write_text(row)
                got = subprocess.run(["magick", f"sixel:{self.dir}/row.six", "-crop", f"{w}x{cell[1]}+0+0", "-depth", "8",
                                      "rgb:-"], capture_output=True, check=True).stdout
                got = np.frombuffer(got, np.uint8).reshape(-1, w, 3)[:cell[1]].astype(int)
                self.assertLess(np.abs(got - wanted[y * cell[1]:][:len(got)]).max(), 4)  # colours are in percent
                self.assertEqual(len(got), cell[1])

    async def test_kitty_image_holds_the_frame(self):
        box = Box(30, 6, "102030", "kitty", (7, 17))
        frame = await self._frame(box)
        chunks = re.findall("\033_G([^;]*);([^\033]*)\033", graphics.to_kitty(frame, box, 70000))
        self.assertIn("s=210,v=102,i=70000,c=30,r=6,m=1", chunks[0][0])
        self.assertTrue(all(len(data) <= 4096 for _, data in chunks))
        self.assertEqual([head for head, _ in chunks[1:]], ["m=1"] * (len(chunks) - 2) + ["m=0"])
        self.assertEqual(zlib.decompress(base64.b64decode("".join(data for _, data in chunks))), frame)
        self.assertEqual({cell_len(row) for row in graphics.kitty_rows(box)}, {30})

    def test_playing_stays_affordable(self):
        for mode in ("sixel", "kitty"):
            box = Box(220, 60, mode=mode, cell=(10, 20)).for_playing()
            w, h = box.pixels
            self.assertLessEqual(box.cols * 10, 60 * 20 * 16 / 9)
            if mode == "kitty":
                self.assertLessEqual(w * h, 400_000)


class Frames(TempDirCase, unittest.IsolatedAsyncioTestCase):
    async def test_stills_come_from_the_requested_time(self):
        video = self.dir / "v.mp4"
        red_then_blue(video)
        source = await preview.find_source(str(video))
        self.assertAlmostEqual(source.duration, 6, places=1)
        wide = Box(32, 6)  # pads left and right in the background colour
        red, _, blue = average(await preview.still(source, 1, wide))
        self.assertGreater(red, blue * 5)
        red, _, blue = average(await preview.still(source, preview.end_time(source, None), wide))
        self.assertGreater(blue, red * 5)

    async def test_past_the_last_frame_steps_back(self):
        video = self.dir / "v.mp4"
        red_then_blue(video)
        frame = await preview.still(Source(str(video)), 6.5, BOX)
        self.assertEqual(len(frame), BOX.frame_bytes)

    async def test_play_covers_the_range_in_real_time(self):
        video = self.dir / "v.mp4"
        red_then_blue(video)
        loop = asyncio.get_running_loop()
        began = loop.time()
        frames = [(at, average(frame)) async for at, frame in preview.play(Source(str(video)), 2.5, 3.5, BOX)]
        self.assertGreater(loop.time() - began, 0.8)
        self.assertEqual(frames[0][0], 2.5)
        self.assertGreater(frames[0][1][0], frames[0][1][2])
        self.assertGreater(frames[-1][1][2], frames[-1][1][0])
        self.assertLess(frames[-1][0], 3.5)

    async def test_stopping_early_ends_ffmpeg(self):
        video = self.dir / "v.mp4"
        red_then_blue(video)
        started = []
        real = asyncio.create_subprocess_exec

        async def spy(*args, **kwargs):
            started.append(await real(*args, **kwargs))
            return started[-1]

        with patch("asyncio.create_subprocess_exec", spy):
            frames = preview.play(Source(str(video)), 0, None, BOX)
            await anext(frames)
            await frames.aclose()
        self.assertIsNotNone(started[0].returncode)

    async def test_cancelling_at_any_moment_leaves_nothing_running(self):
        video = self.dir / "v.mp4"
        red_then_blue(video)
        started = []
        real = asyncio.create_subprocess_exec

        async def spy(*args, **kwargs):
            started.append(await real(*args, **kwargs))
            return started[-1]

        with patch("asyncio.create_subprocess_exec", spy):
            for steps in range(12):
                task = asyncio.create_task(preview.still(Source(str(video)), 1, BOX))
                for _ in range(steps):
                    await asyncio.sleep(0)
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()  # the next key arrives while this one is being cleaned up
                with self.assertRaises(asyncio.CancelledError):
                    await task
            while preview._unfinished:
                await asyncio.sleep(0.01)
        self.assertTrue(started)
        self.assertNotIn(None, [p.returncode for p in started])

    async def test_files_without_a_picture_are_explained(self):
        audio, text = self.dir / "a.mp3", self.dir / "a.mp4"
        ffmpeg("-f", "lavfi", "-i", "sine=d=1", audio)
        text.write_text("not a video")
        source = await preview.find_source(str(audio))
        self.assertEqual((source.location, round(source.duration)), ("", 1))  # still has a length
        for path, reason in ((text, "not a video"), (self.dir / "gone.mp4", "no such file")):
            with self.assertRaisesRegex(PreviewError, reason):
                await preview.find_source(str(path))


class Links(ServerCase, unittest.IsolatedAsyncioTestCase):
    async def _find(self, info, code=0, err=""):
        async def run(cmd, timeout):
            return code, json.dumps(info).encode(), err
        with patch("grab.preview._run", run):
            return await preview.find_source("https://e.com/v")

    async def test_a_sharper_version_is_picked_from_the_formats(self):
        def f(name, height, vcodec="avc1.4d", fps=30):
            return {"url": name, "width": height * 16 // 9, "height": height, "vcodec": vcodec, "fps": fps}
        formats = [f("tiny", 144), f("small", 360), f("hd60", 720, fps=60), f("hd", 720), f("vp9", 720, "vp9"),
                   f("huge", 1080), {"url": "sound", "vcodec": "none"}]
        self.assertEqual((await self._find({**f("small", 360), "formats": formats})).sharper.location, "hd")
        self.assertIsNone((await self._find({**f("small", 360), "formats": formats[:2]})).sharper)

    async def test_youtube_uses_hls_and_has_something_to_fall_back_on(self):
        def f(name, height, protocol):
            return {"url": name, "width": height * 16 // 9, "height": height, "vcodec": "avc1", "protocol": protocol}
        info = {**f("file360", 360, "https"), "formats": [
            f("file360", 360, "https"), f("hls360", 360, "m3u8_native"), f("file720", 720, "https"),
            f("hls720", 720, "m3u8_native")]}

        def chain(source):
            return [s.location for s in preview._candidates(source)]
        source = await self._find({**info, "extractor_key": "Youtube"})
        self.assertEqual(chain(source), ["hls360", "file360", "hls720"])
        self.assertEqual(chain(source.sharper), ["hls720", "file720"])
        source = await self._find({**info, "extractor_key": "Other"})
        self.assertEqual(chain(source), ["file360", "hls360", "file720"])

    async def test_a_stub_file_falls_back(self):
        # What YouTube serves for some videos: a complete header, but no frames.
        good, stub = self.dir / "good.mp4", self.dir / "stub.mp4"
        red_then_blue(good, "-movflags", "+faststart")
        data = good.read_bytes()
        stub.write_bytes(data[:data.index(b"mdat") + 4])
        with self.assertRaisesRegex(PreviewError, "^no picture could be read here$"):
            await preview.still(Source(str(stub)), 1, BOX)
        source = Source(str(stub), fallback=Source(str(good)))
        frames = [f async for _, f in preview.play(source, 1, 1.3, BOX)]
        self.assertGreater(len(frames), 1)
        self.assertEqual(len(await preview.still(source, 1, BOX)), BOX.frame_bytes)
        self.assertEqual([s.location for s in preview._candidates(source)], [str(good)])  # remembered

    async def test_a_refusal_is_explained(self):
        self.routes["/v.mp4"] = (403, {}, b"")
        with self.assertRaisesRegex(PreviewError, "^the site refused: 403 Forbidden$"):
            await preview.still(Source(f"{self.base}/v.mp4"), 1, BOX)

    async def test_details(self):
        source = await self._find({
            "url": "a", "vcodec": "avc1", "title": "Two\nlines \033[31mred", "channel": "Me", "duration": 100,
            "upload_date": "20240312", "width": 640, "height": 360, "formats": [{"width": 1080, "height": 1920}],
            "chapters": [{"start_time": 0, "end_time": 40, "title": "One"}, {"start_time": 40, "title": ""}]})
        self.assertEqual((source.title, source.uploader, source.date, source.lines),
                         ("Two lines [31mred", "Me", "2024-03-12", 1080))
        self.assertEqual([(c.start, c.end, c.title) for c in source.chapters], [(0, 40, "One"), (40, 100, "untitled")])

    async def test_waits_until_the_site_allows_it(self):
        video = self.dir / "v.mp4"
        red_then_blue(video)
        source = await self._find({"url": str(video), "available_at": time.time() + 0.6})
        began = time.time()
        await preview.still(source, 1, BOX)
        self.assertGreater(time.time() - began, 0.5)
        self.assertEqual(source.wait, 0)

    async def test_direct_link(self):
        video = self.dir / "v.mp4"
        red_then_blue(video, "-movflags", "+faststart")
        self.routes["/v.mp4"] = (200, {"content-type": "video/mp4"}, video.read_bytes())
        source = await preview.find_source(f"{self.base}/v.mp4")
        self.assertTrue(source.is_remote)
        self.assertEqual(len(await preview.still(source, 1, BOX)), BOX.frame_bytes)

    async def test_site_errors_and_unsuitable_posts_are_explained(self):
        with self.assertRaisesRegex(PreviewError, "^Private video$"):
            await self._find(None, 1, "WARNING: x\nERROR: Private video")
        with self.assertRaisesRegex(PreviewError, "several"):
            await self._find({"entries": [{"url": "a"}, {"url": "b"}]})
        with self.assertRaisesRegex(PreviewError, "still live"):
            await self._find({"url": "a", "is_live": True})
        self.assertEqual((await self._find({"entries": [{"url": "a"}]})).location, "a")


MANUAL = {"auto_preview": "false"}


class InTheUI(TempDirCase, unittest.IsolatedAsyncioTestCase):
    async def _until(self, pilot, condition):
        for _ in range(100):
            if condition():
                return
            await pilot.pause(0.05)
        self.fail("timed out")

    async def test_typing_a_time_shows_both_ends_and_arrows_move_them(self):
        video = self.dir / "v.mp4"
        red_then_blue(video)
        app = GrabApp(url=str(video))
        async with app.run_test(size=(130, 45)) as pilot:
            first, last = app.query_one("#frame-start"), app.query_one("#frame-end")
            self.assertFalse(app._frames_open)
            app.query_one("#clip-start").focus()
            await pilot.press("1")
            await self._until(pilot, lambda: first._lines and last._lines)
            self.assertFalse(app.query_one("#log").display)
            self.assertEqual((first.border_title, last.border_title), ("start  0:01", "end  0:06"))
            before = first._lines
            await pilot.press("up", "up", "up")
            self.assertEqual(app.query_one("#clip-start").value, "0:04")
            await self._until(pilot, lambda: first._lines is not before)
            self.assertIn("--clip=0:04-", app.build_argv())
            await pilot.press("shift+up")
            self.assertEqual(app.query_one("#clip-start").value, "0:06")
            await self._until(pilot, lambda: "only" in first.text)

    async def test_play_then_back_to_the_stills(self):
        video = self.dir / "v.mp4"
        red_then_blue(video)
        app = GrabApp(url=str(video))
        async with app.run_test(size=(130, 45)) as pilot:
            playing = app.query_one("#frame-play")
            await pilot.press("ctrl+g")
            await self._until(pilot, lambda: playing._lines)
            self.assertIn("/ 0:06", playing.border_title)
            await pilot.press("ctrl+g")
            await self._until(pilot, lambda: app.query_one("#frame-end")._lines)
            self.assertFalse(playing.display)

    async def test_pictures_are_real_images_where_possible(self):
        video = self.dir / "v.mp4"
        red_then_blue(video)
        for mode, sign in (("sixel", "\033P0;1q"), ("kitty", "\U0010eeee")):
            app = GrabApp(url=str(video), config=MANUAL, terminal=graphics.Terminal(mode, (7, 17)))
            async with app.run_test(size=(130, 45)) as pilot:
                first, last = app.query_one("#frame-start"), app.query_one("#frame-end")
                await pilot.press("ctrl+t")
                await self._until(pilot, lambda: first._lines and last._lines)
                self.assertIn(sign, "".join(s.text for s in first._lines[0]))
                self.assertEqual({line.cell_length for line in first._lines}, {first.size.width})
                await pilot.press("ctrl+g")
                await self._until(pilot, lambda: app.query_one("#frame-play")._lines)

    async def test_the_sharper_picture_replaces_the_quick_one(self):
        red, blue = self.dir / "red.mp4", self.dir / "blue.mp4"
        for path, color in ((red, "red"), (blue, "blue")):
            ffmpeg("-f", "lavfi", "-i", f"color={color}:s=320x180:d=2", "-pix_fmt", "yuv420p", path)
        source = Source(str(red), duration=2, sharper=Source(str(blue), duration=2))
        real, asked = preview.still, []

        async def still(source, at, box):
            asked.append(source.location)
            return await real(source, at, box)
        app = GrabApp(url="https://e.com/v.mp4", config=MANUAL, terminal=graphics.Terminal("kitty", (7, 17)))
        with patch("grab.preview.find_source", return_value=source), patch("grab.preview.still", still):
            async with app.run_test(size=(130, 45)) as pilot:
                first, last = app.query_one("#frame-start"), app.query_one("#frame-end")
                await pilot.press("ctrl+t")
                await self._until(pilot, lambda: first.shown and last.shown)
                await app.workers.wait_for_complete()  # an update now would cancel what is still running
                self.assertEqual(asked, [str(red)] * 2 + [str(blue)] * 2)
                app._update_frames()  # nothing changed, so nothing is fetched again
                await app.workers.wait_for_complete()
        self.assertEqual(len(asked), 4)

    async def test_a_pasted_link_is_looked_up_and_chapters_fill_in_the_times(self):
        video = self.dir / "v.mp4"
        red_then_blue(video)
        sources = {
            "https://youtu.be/one": Source(str(video), "A [/b] title", 6, uploader="Me", chapters=(
                Chapter(0, 2, "Start [/x]"), Chapter(2, 5, "Middle"))),
            "https://soundcloud.com/a/b": Source("", "A song", 200),
        }

        async def find(target, cookies):
            if target in sources:
                return sources[target]
            raise PreviewError("Private video")

        with patch("grab.preview.find_source", find), patch("grab.tui.clipboard_text", return_value=""):
            app = GrabApp()
            async with app.run_test(size=(130, 45)) as pilot:
                url, info, chapter = (app.query_one(w) for w in ("#url", "#info", "#chapter"))
                self.assertFalse(info.display or app._frames_open or app.query_one("#g-chapters").display)
                url.value = "https://youtu.be/one"
                await self._until(pilot, lambda: app.query_one("#frame-end")._lines)
                self.assertIn("A [/b] title  \u00b7  Me  \u00b7  0:06", str(info.render()))
                self.assertEqual(app.query_one("#clip-end").placeholder, "0:06")
                self.assertEqual(app.build_argv(), ["https://youtu.be/one"])  # looking changes nothing

                chapter.value = "1"
                await self._until(pilot, lambda: "--clip=0:02-0:05" in app.build_argv())
                await pilot.pause()
                self.assertEqual(chapter.value, "1")
                app.query_one("#clip-end").focus()
                await pilot.press("up")
                await self._until(pilot, chapter.is_blank)
                self.assertIn("--clip=0:02-0:06", app.build_argv())

                url.value = "https://soundcloud.com/a/b"
                await self._until(pilot, lambda: "A song" in str(info.render()))
                await pilot.pause()
                self.assertEqual(app.build_argv(), ["https://soundcloud.com/a/b"])
                self.assertFalse(app._frames_open or app.query_one("#g-chapters").display)

                url.value = "https://youtu.be/private"
                await self._until(pilot, lambda: "no preview: Private video" in str(info.render()))
                self.assertFalse(app._frames_open)

    async def test_only_known_video_sites_are_contacted_without_asking(self):
        for url, config in (("https://example.com/some/article", {}), ("https://e.com/a.pdf", {}),
                            ("https://youtube.com/watch?v=a", MANUAL)):
            with patch("grab.preview.find_source") as find:
                async with GrabApp(url=url, config=config).run_test(size=(130, 45)) as pilot:
                    await pilot.pause(0.3)
            find.assert_not_called()

    async def test_pictures_are_arranged_to_be_as_large_as_possible(self):
        for size, shape, layout in (((130, 73), "320x180", "vertical"), ((200, 50), "320x180", "horizontal"),
                                    ((130, 73), "180x320", "horizontal")):
            video = self.dir / f"{shape}.mp4"
            ffmpeg("-f", "lavfi", "-i", f"testsrc=s={shape}:d=1", "-pix_fmt", "yuv420p", video)
            app = GrabApp(url=str(video), config=MANUAL)  # or ctrl+t may close what just opened by itself
            async with app.run_test(size=size) as pilot:
                last = app.query_one("#frame-end")
                await pilot.press("ctrl+t")
                await self._until(pilot, lambda: last._lines)
                self.assertEqual(app.query_one("#frame-pair").styles.layout.name, layout, (size, shape))
                self.assertEqual(len(last._lines), last.size.height)

    async def test_nothing_is_looked_up_before_it_is_asked_for(self):
        app = GrabApp(url="https://youtube.com/watch?v=a", config=MANUAL)
        with patch("grab.preview.find_source") as find:
            async with app.run_test(size=(130, 45)) as pilot:
                await pilot.pause(1)
        find.assert_not_called()

    async def test_closed_preview_stays_closed(self):
        app = GrabApp(url="https://youtube.com/watch?v=a", config=MANUAL)
        with patch("grab.preview.find_source", side_effect=PreviewError("Private video")):
            async with app.run_test(size=(130, 45)) as pilot:
                app.query_one("#clip-start").focus()
                await pilot.press("5")
                await self._until(pilot, lambda: app.query_one("#frame-start").text == "Private video")
                await pilot.press("ctrl+t", "0")
                await pilot.pause()
                self.assertFalse(app._frames_open)
                self.assertTrue(app.query_one("#log").display)

    async def test_long_messages_wrap(self):
        app = GrabApp(url="https://youtube.com/watch?v=a", config=MANUAL)
        with patch("grab.preview.find_source", side_effect=PreviewError("word " * 40 + "last")):
            async with app.run_test(size=(100, 45)) as pilot:
                await pilot.press("ctrl+t")
                picture = app.query_one("#frame-start")
                await self._until(pilot, lambda: picture.text.endswith("last"))
                lines = [picture.render_line(y).text for y in range(picture.size.height)]
                self.assertTrue(any("last" in line for line in lines))
                self.assertEqual({len(line) for line in lines}, {picture.size.width})

    async def test_cancel_key_works_from_a_text_field(self):
        app = GrabApp(url="https://youtube.com/watch?v=a", config=MANUAL)
        async with app.run_test(size=(130, 45)) as pilot:
            with patch.object(app, "_proc", MagicMock(pid=1234, returncode=None)), patch("grab.tui.os.killpg") as kill:
                await pilot.press("ctrl+x")
            kill.assert_called_once_with(1234, signal.SIGTERM)
