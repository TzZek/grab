"""Speech that Whisper skipped, for each engine, without a model."""

import json
import os
import sys
import tempfile
import unittest
import wave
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

    def test_the_engines_with_the_same_options(self):
        first = {"language": "en", "segments": [{"start": 0, "end": 9, "text": "one"}, {"start": 30, "end": 58, "text": "three"}]}
        again = {"segments": [{"start": 9, "end": 30, "text": "two"}]}
        for name, run in (("whisper", transcribe._transcribe_whisper), ("mlx_whisper", transcribe._transcribe_mlx_whisper)):
            engine = MagicMock()
            engine.load_model.return_value = engine
            engine.transcribe.side_effect = [first, again]
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {name: engine}), \
                    patch.object(transcribe, "probe", return_value=SimpleNamespace(duration_seconds=60.0)):
                result = run(Path(tmp) / "a.mp4", Path(tmp), "base", "", "A Title.")
                self.assertEqual(result.text, "one two three")
                again_with = engine.transcribe.call_args.kwargs
                self.assertEqual(again_with["clip_timestamps"], [9, 30])
                self.assertNotIn("initial_prompt", again_with)

    def test_whisper_cpp_gets_only_the_skipped_part(self):
        lengths, commands = [], []

        def cli(cmd, on_line, stream):
            commands.append(cmd)
            for wav, out in zip([b for a, b in zip(cmd, cmd[1:]) if a == "-f"], [b for a, b in zip(cmd, cmd[1:]) if a == "-of"]):
                with wave.open(wav) as audio:
                    lengths.append(audio.getnframes() / audio.getframerate())
                said = [(0, 9, "one"), (30, 40, "three")] if len(commands) == 1 else [(1, 20, "two")]
                Path(out + ".json").write_text(json.dumps({"result": {"language": "en"}, "transcription": [
                    {"offsets": {"from": a * 1000, "to": b * 1000}, "text": text} for a, b, text in said]}))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            model, source = Path(tmp) / "model.bin", Path(tmp) / "a.wav"
            model.touch()
            with wave.open(str(source), "wb") as audio:
                audio.setparams((1, 2, 16000, 0, "NONE", ""))
                audio.writeframes(bytes(2 * 16000 * 40))
            with patch.dict(os.environ, {"WHISPER_CPP_BIN": "x", "WHISPER_CPP_MODEL": str(model)}), \
                    patch.object(transcribe, "run_lines", cli):
                result = transcribe._transcribe_whisper_cpp(source, Path(tmp), "m", "", "A Title.")
        self.assertEqual(result.text, "one two three")
        self.assertEqual((result.segments[1]["start"], result.segments[1]["end"]), (10, 29))
        self.assertEqual(lengths, [40, 21])
        self.assertIn("--prompt", commands[0])
        self.assertNotIn("--prompt", commands[1])


if __name__ == "__main__":
    unittest.main()
