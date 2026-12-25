import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import httpx

from grab.download import download, download_cobalt, download_ytdlp

REEL = "https://www.instagram.com/reel/DhA7jjtR-Uv/?knvt=dW51MXdrMnVxOW5p"
POST = "https://www.instagram.com/p/example/"
API = "http://localhost:9000"


class InstagramTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    @patch("grab.download.httpx.stream")
    @patch("grab.download.httpx.post")
    def test_cover_rejected_only_for_reels(self, post, stream):
        post.return_value = httpx.Response(200, json={"status": "tunnel", "url": "http://localhost/file"})
        stream.return_value = nullcontext(httpx.Response(
            200, headers={"content-type": "image/jpeg"}, content=b"photo",
        ))
        self.assertIsNone(download_cobalt(REEL, API, self.folder))
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(download_cobalt(POST, API, self.folder).read_bytes(), b"photo")

    @patch("grab.download.fetch_metadata", return_value=None)
    @patch("grab.download.httpx.post")
    @patch("grab.download.download_ytdlp", side_effect=RuntimeError("no video formats found"))
    @patch("grab.download.download_gallery_dl")
    def test_photo_picker_and_missing_video_never_return_reel_cover(self, gallery, ytdlp, post, meta):
        post.return_value = httpx.Response(200, json={
            "status": "picker", "picker": [{"type": "photo", "url": "http://localhost/cover.jpg"}],
        })
        with self.assertRaisesRegex(RuntimeError, "no video formats"):
            download(REEL, self.folder, cobalt_api=API)
        ytdlp.assert_called_once()
        gallery.assert_not_called()

    @patch("grab.download._ytdlp_cookie_args", return_value=(["--cookies", "session"], None))
    @patch("grab.download.subprocess.run")
    def test_public_retry_omits_session(self, run, cookies):
        video = self.folder / "reel.mp4"

        def attempt(cmd, **kwargs):
            if "--cookies" in cmd:
                return CompletedProcess(cmd, 1, stderr="Failed to parse JSON")
            video.touch()
            return CompletedProcess(cmd, 0)

        run.side_effect = attempt
        self.assertEqual(download_ytdlp(REEL, self.folder), video)
        self.assertEqual(run.call_count, 2)
        self.assertNotIn("session", run.call_args.args[0])
