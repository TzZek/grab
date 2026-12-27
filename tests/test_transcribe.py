"""Transcription with faster-whisper, without a model."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from grab import transcribe


def seg(start, end, text):
    return SimpleNamespace(start=start, end=end, text=text)


class LostSpeech(unittest.TestCase):
    def run_with(self, first, again, prompt="A Channel. A Title."):
        model = MagicMock()
        info = SimpleNamespace(duration=60.0, language="en")
        model.transcribe.side_effect = [(iter(first), info), (iter(again), info)]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(sys.modules, {"faster_whisper": SimpleNamespace(WhisperModel=lambda *a, **k: model)}):
            result = transcribe._transcribe_faster_whisper(Path(tmp) / "a.mp4", Path(tmp), "base", "", prompt)
        return result, model.transcribe.call_args_list

    def test_a_stretch_the_prompt_made_whisper_skip_is_transcribed_again(self):
        result, calls = self.run_with([seg(0, 9, "one"), seg(30, 58, "three")],
                                      [seg(9, 30, "two"), seg(31, 40, "outside"), seg(12, 13, " ")])
        self.assertEqual(result.text, "one two three")
        self.assertEqual(calls[1].kwargs, {"language": "en", "clip_timestamps": [9, 30]})

    def test_the_start_and_the_end_count_too(self):
        result, calls = self.run_with([seg(20, 40, "middle")], [seg(0, 20, "start"), seg(40, 60, "end")])
        self.assertEqual(result.text, "start middle end")
        self.assertEqual(calls[1].kwargs["clip_timestamps"], [0.0, 20, 40, 60.0])

    def test_no_second_run_without_a_prompt_or_a_long_stretch(self):
        self.assertEqual(len(self.run_with([seg(0, 9, "one"), seg(30, 58, "three")], [], prompt="")[1]), 1)
        self.assertEqual(len(self.run_with([seg(0, 9, "one"), seg(13, 58, "two")], [])[1]), 1)


if __name__ == "__main__":
    unittest.main()
