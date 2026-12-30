"""Who is speaking: without the program and the models, which are replaced here."""

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from helpers import TempDirCase, ffmpeg

from grab import cli, config, doctor, speakers, summarize, transcribe
from grab.obsidian import timed_paragraphs
from grab.speakers import Turn


def seg(start, end, text, who=None):
    return {"start": start, "end": end, "text": text, **({"speaker": who} if who else {})}


TALK = [seg(0, 4, "Welcome back. Today I talk to Ann Lee.", "Speaker 1"), seg(4, 8, "Thank you for having me.", "Speaker 2")]


class WhoSpeaksWhen(unittest.TestCase):
    def said(self, segments, turns):
        return [(s.get("speaker"), s["text"]) for s in speakers.label(segments, turns)]

    def test_a_segment_is_cut_where_the_speaker_changes(self):
        out = speakers.label([seg(0, 12, "Is it done by now? Yes it is all done."), seg(12, 14, "Good.")],
                             [Turn(0, 5, "b"), Turn(5, 12, "a"), Turn(12, 14, "b")])
        self.assertEqual(out, [seg(0, 6, "Is it done by now?", "Speaker 1"), seg(6, 12, "Yes it is all done.", "Speaker 2"),
                               seg(12, 14, "Good.", "Speaker 1")])

    def test_a_sentence_stays_whole(self):
        # The times of words are only estimated, so a change is often off by one or two.
        turns = [Turn(0, 4.2, "a"), Turn(4.2, 11, "b")]
        self.assertEqual(self.said([seg(0, 5, "One two three four five."), seg(5, 8, "Six seven eight"), seg(8, 11, "nine ten.")], turns),
                         [("Speaker 1", "One two three four five."), ("Speaker 2", "Six seven eight"), ("Speaker 2", "nine ten.")])

    def test_one_person_needs_no_name(self):
        talk = [seg(0, 4, "Only me here, all the time."), seg(4, 8, "Still me, with a lot to say."), seg(8, 9, "Yes!")]
        for turns in ([], [Turn(0, 3, "a"), Turn(5, 8, "a")], [Turn(0, 8, "a"), Turn(8, 9, "someone else")]):
            self.assertIs(speakers.label(talk, turns), talk)
        self.assertEqual(speakers.people(talk), [])

    def test_sounds_are_not_speakers(self):
        turns = [Turn(0, 10, "a"), Turn(10, 20, "crowd"), Turn(20, 30, "b"), Turn(30, 40, "crowd")]
        talk = [seg(0, 10, "Thank you all very much."), seg(10, 20, "(Applause and a lot of cheering)"), seg(20, 30, "Now it is my turn."),
                seg(30, 40, "\u266a la la la la la \u266a")]
        self.assertEqual([who for who, _ in self.said(talk, turns)], ["Speaker 1", "Speaker 2", "Speaker 2", "Speaker 2"])
        only = [talk[1]]
        self.assertIs(speakers.label(only, turns), only)

    def test_without_periods_it_goes_by_the_voice(self):
        words = " ".join(f"w{i}" for i in range(100))
        # b really speaks from 60, and only says "yeah" at 20.
        out = self.said([seg(0, 100, words)], [Turn(0, 60, "a"), Turn(20, 22, "b"), Turn(60, 100, "b")])
        self.assertEqual([(who, len(text.split())) for who, text in out], [("Speaker 1", 60), ("Speaker 2", 40)])

    def test_in_a_pause_the_nearest_voice_counts(self):
        turns = [Turn(0, 10, "a"), Turn(20, 30, "b"), Turn(24, 25, "c")]
        self.assertEqual([speakers._voice_at(turns, at) for at in (5, 12, 18, 22, 24.5, 99)], list("aabbcb"))

    def test_no_word_gets_lost(self):
        segments = [seg(0, 3, " Hello  there "), seg(3, 3, "you all."), seg(3, 9, ""), seg(9, 12, "\u4f60\u597d\u5417\uff1f"),
                    seg(12, 13, "I am fine, thank you."), seg(13, 14, "Nice. OK")]
        out = speakers.label(segments, [Turn(0, 8, "a"), Turn(8, 13, "b"), Turn(13, 14, "a")])
        self.assertEqual(" ".join(s["text"] for s in out), "Hello there you all. \u4f60\u597d\u5417\uff1f I am fine, thank you. Nice. OK")
        self.assertEqual([s["speaker"][-1] for s in out], list("11221"))

    def test_reads_the_turns(self):
        found = speakers._read_rttm("SPEAKER a 1 1.5 2.000 <NA> <NA> speaker_2 <NA> <NA>\n\n;; a comment\n")
        self.assertEqual(found, [Turn(1.5, 3.5, "speaker_2")])


class Listening(TempDirCase):
    def program(self, body):
        path = self.dir / "nemo-speech"
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
        return patch.dict(os.environ, {"NEMO_SPEECH_BIN": str(path), "NEMO_SPEECH_MODEL": str(path)})

    def test_runs_the_program_on_any_kind_of_file(self):
        ffmpeg("-f", "lavfi", "-i", "sine=duration=1", self.dir / "a.mp3")
        args = self.dir / "args"
        with self.program(f"""echo "$*" >> {args}
            case "$*" in *"--device auto"*) echo "no such device" >&2; exit 1;; esac
            head -c 4 "$2" >> {args}
            while [ "$1" != --output ]; do shift; done
            echo "SPEAKER a 1 0 1 <NA> <NA> speaker_1 <NA> <NA>" > "$2" """):
            self.assertEqual(speakers.listen(self.dir / "a.mp3"), [Turn(0, 1, "speaker_1")])
        first, second, sound = args.read_text().splitlines()
        self.assertIn("--device cpu", second)  # tried after the graphics card failed
        self.assertEqual(sound, "RIFF")

    def test_a_program_that_fails_does_not_stop_the_run(self):
        ffmpeg("-f", "lavfi", "-i", "sine=duration=1", self.dir / "a.mp3")
        plain = [seg(0, 1, "Hi.")]
        t = transcribe.TranscriptInfo("Hi.", "x", segments=plain)
        with self.program("echo broken >&2; exit 3"), patch.object(speakers, "log") as log:
            speakers.add(t, self.dir / "a.mp3", {})
        self.assertIn("(broken)", log.call_args[0][0])
        self.assertIs(t.segments, plain)

    def test_nothing_happens_without_the_program(self):
        t = transcribe.TranscriptInfo("Hi.", "x", segments=[seg(0, 1, "Hi.")])
        with patch.dict(os.environ, {"NEMO_SPEECH_BIN": "/none"}), patch.object(speakers, "listen") as listen, \
                patch.object(speakers, "log") as log:
            speakers.add(t, self.dir / "a.mp3", {})
        listen.assert_not_called()
        log.assert_not_called()

    def test_doctor(self):
        def check(env):
            with patch.dict(os.environ, env):
                return doctor._speakers()
        self.assertEqual(check({"NEMO_SPEECH_BIN": "/none"})[0], "warn")
        with self.program("echo nemo-speech 0.4.0"):
            self.assertEqual(check({})[0], "ok")
            self.assertIn("/none missing", check({"NEMO_SPEECH_MODEL": "/none"})[2])
        with self.program("echo libvulkan.so.1 not found >&2; exit 127"):
            self.assertIn("libvulkan.so.1 not found", check({})[2])


class Names(unittest.TestCase):
    def find(self, reply, segments=TALK, meta=None):
        asked = []
        with patch.dict(summarize.BACKENDS, {"ollama": lambda **k: asked.append(k["prompt"]) or reply}):
            found = speakers.find_names(segments, meta or {"title": "A chat", "channel": "Bo Kim's Show"}, {"backend": "ollama"})
        self.prompt = asked[0]
        return found

    def test_names_from_the_transcript_and_the_metadata(self):
        reply = 'Sure:\n```json\n{"Speaker 1": {"clue": "his show", "name": "Bo Kim"}, "Speaker 2": {"clue": "", "name": "Ann Lee"}}\n```'
        self.assertEqual(self.find(reply), {"Speaker 1": "Bo Kim", "Speaker 2": "Ann Lee"})
        self.assertIn("Speaker 2: Thank you for having me.", self.prompt)
        self.assertIn("Bo Kim's Show", self.prompt)

    def test_a_name_that_is_nowhere_is_not_used(self):
        self.assertEqual(self.find('{"Speaker 1": {"name": "Casey Newton"}, "Speaker 2": {"name": null}}'), {})
        self.assertEqual(self.find('{"Speaker 1": "Host", "Speaker 2": "Ann Smith-Lee"}'), {"Speaker 2": "Ann"})

    def test_channels_and_odd_names(self):
        for name, used in (("3Blue1Brown", "3Blue1Brown"), ("300", ""), ("Dr. Ann", "Dr. Ann"), ("Dr. Who", ""), ("J", ""), ("ann", "Ann")):
            with self.subTest(name):
                meta = {"title": "Episode 300 with Dr. Ann J", "channel": "3Blue1Brown"}
                self.assertEqual(self.find(json.dumps({"Speaker 1": name}), meta=meta).get("Speaker 1", ""), used)

    def test_one_name_for_two_voices_is_not_used(self):
        self.assertEqual(self.find('{"Speaker 1": "Ann Lee", "Speaker 2": "ann lee"}'), {})

    def test_replies_that_make_no_sense(self):
        for reply in ("I cannot tell.", "{broken}", "", '{"Speaker 9": "Ann"}', '{"Speaker 1": ["Ann"]}', '{"Speaker 1": {"name": "**Ann** [x](y)"}}'):
            with self.subTest(reply):
                self.assertEqual(self.find(reply), {})

    def test_everyone_is_heard_in_a_long_transcript(self):
        long = [seg(i, i + 1, f"Sentence {i} about nothing much. " * 5, f"Speaker {1 + i % 2}") for i in range(200)]
        long[100:100] = [seg(100, 100.1, "Let us ask Cy Young.", "Speaker 1"), seg(100.1, 100.2, "Hello from the audience.", "Speaker 3")]
        self.assertEqual(self.find('{"Speaker 3": "Cy Young"}', long), {"Speaker 3": "Cy Young"})
        self.assertIn("Let us ask Cy Young.\nSpeaker 3: Hello from the audience.", self.prompt)
        self.assertLess(len(self.prompt), 16000)


class InTheNotes(TempDirCase):
    def test_a_paragraph_for_each_turn(self):
        text = timed_paragraphs([seg(0, 9, "One.", "Ann"), seg(9, 40, "Two.", "Ann"), seg(40, 41, "Three.", "Ann"),
                                 seg(41, 42, "Four.", "Bo")], {"webpage_url": "https://youtu.be/a"})
        self.assertEqual(text, "[0:00](https://youtu.be/a?t=0s) **Ann:** One. Two.\n\n[0:40](https://youtu.be/a?t=40s) Three.\n\n"
                               "[0:41](https://youtu.be/a?t=41s) **Bo:** Four.")

    def test_the_prompt_says_whether_speakers_are_known(self):
        for kind in ("video", "podcast"):
            self.assertIn("does not say who is speaking", summarize.get_default_prompt(kind))
            known = summarize.get_default_prompt(kind, speakers=True)
            self.assertIn("starts with who is speaking", known)
            self.assertNotIn("does not say", known)

    def run_pipeline(self, *flags, cfg=None, t=None, reply='{"Speaker 2": "Ann Lee"}'):
        """grab's steps after a download. Returns the prompts the summary model got."""
        media = self.dir / "a.mp4"
        media.touch()
        plain = [seg(0, 8, "Welcome back. Today I talk to Ann Lee. Thank you for having me.")]
        t = t or transcribe._save_transcript(plain, "en", "x", media, self.dir)
        prompts = []

        def model(prompt, **_):
            prompts.append(prompt)
            return reply if "Who are the speakers?" in prompt else "A summary."
        settings = {**config.DEFAULTS, "auto_tags": "false", "obsidian_vault": str(self.dir / "vault"), **(cfg or {})}
        with patch.object(cli, "_transcribe", return_value=t), patch.object(speakers, "find_program", return_value="x"), \
                patch.object(speakers, "model_path", return_value=media), \
                patch.object(speakers, "listen", return_value=[Turn(0, 5.6, "a"), Turn(5.6, 8, "b")]), \
                patch.dict(summarize.BACKENDS, {"ollama": model, "openai": model}):
            cli._run_transcribe_summarize(media, "https://youtu.be/a", cli.build_parser().parse_args(["u", *flags]), settings)
        return prompts

    def saved(self):
        return transcribe.load_transcript(self.dir / "a.mp4")

    def test_from_the_recording_to_the_note(self):
        _, summary = self.run_pipeline("--vault")
        self.assertIn("Speaker 1: Welcome back. Today I talk to Ann Lee.\n\nAnn Lee: Thank you for having me.", summary)
        self.assertIn("starts with who is speaking", summary)
        [note] = self.dir.glob("vault/**/TRAN*.md")
        self.assertIn("**Speaker 1:** Welcome back. Today I talk to Ann Lee.\n\n", note.read_text())
        self.assertIn("**Ann Lee:** Thank you for having me.", note.read_text())
        self.assertEqual(speakers.people(self.saved().segments), ["Speaker 1", "Ann Lee"])
        self.assertEqual(self.saved().text, "Welcome back. Today I talk to Ann Lee. Thank you for having me.")

    def test_a_note_without_times_has_the_names_too(self):
        self.run_pipeline("--vault", cfg={"transcript_timestamps": "false"})
        [note] = self.dir.glob("vault/**/TRAN*.md")
        self.assertIn("\n\nAnn Lee: Thank you for having me.\n", note.read_text())

    def test_only_a_transcript(self):
        self.assertEqual(len(self.run_pipeline("--transcribe")), 1)
        self.assertEqual(speakers.people(self.saved().segments), ["Speaker 1", "Ann Lee"])
        # Nobody asked to send this to a company.
        self.assertEqual(self.run_pipeline("--transcribe", "--summarize-model", "big:cloud"), [])
        self.assertEqual(self.run_pipeline("--transcribe", "--summarize-backend", "openai"), [])
        self.assertEqual(speakers.people(self.saved().segments), ["Speaker 1", "Speaker 2"])

    def test_a_transcript_from_an_earlier_run_only_gets_names(self):
        self.run_pipeline("--transcribe", reply="no idea")
        with patch.object(speakers, "label") as label:
            self.run_pipeline("--summarize", t=self.saved())
        label.assert_not_called()
        self.assertEqual(speakers.people(self.saved().segments), ["Speaker 1", "Ann Lee"])

    def test_it_can_be_turned_off(self):
        [summary] = self.run_pipeline("--summarize", cfg={"speaker_names": "false"})
        self.assertIn("does not say who is speaking", summary)
        self.assertEqual(speakers.people(self.saved().segments), [])

    def test_a_saved_transcript_is_summarized_with_its_speakers(self):
        file = self.dir / "a.transcript.json"
        file.write_text(json.dumps({"text": "plain", "segments": TALK}))
        with patch.object(summarize, "summarize", return_value=SimpleNamespace()) as run:
            summarize.summarize_file(file)
        self.assertEqual(run.call_args.kwargs["text"],
                         "Speaker 1: Welcome back. Today I talk to Ann Lee.\n\nSpeaker 2: Thank you for having me.")
        self.assertIn("starts with who is speaking", run.call_args.kwargs["prompt"])


if __name__ == "__main__":
    unittest.main()
