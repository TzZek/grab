import unittest

from helpers import TempDirCase

from grab.obsidian import write_note


class Notes(TempDirCase):
    def write(self, n, title="Daily Security News Show | Episode {}", summary=None, **kwargs):
        meta = {"title": title.format(n), "webpage_url": f"https://y/{n}"}
        return write_note(summary or f"summary {n}", self.dir, "notes", meta=meta, transcript=f"words {n}",
                          transcript_folder="transcripts", **kwargs)

    def names(self):
        return sorted(str(p.relative_to(self.dir)) for p in self.dir.rglob("*.md"))

    def test_same_short_title_makes_separate_notes(self):
        first, second = self.write(1), self.write(2)
        self.assertIn("summary 1", first.read_text())
        self.assertIn("summary 2", second.read_text())
        self.assertIn("[[TRAN Daily Security News Show (2)]]", second.read_text())
        self.assertIn("words 1", (self.dir / "transcripts/TRAN Daily Security News Show.md").read_text())
        self.assertEqual(len(self.names()), 4)

    def test_regrab_replaces_in_place(self):
        self.write(1)
        self.write(2)
        before = self.names()
        self.assertIn("newer", self.write(2, summary="newer").read_text())
        self.write(1)
        self.assertEqual(self.names(), before)

    def test_new_title_for_the_same_source_replaces_the_pair(self):
        self.write(1, title="An Old [Official] Title")
        self.write(1, title="A Different New Title")
        self.assertEqual(self.names(), ["notes/SUM A Different New Title.md",
                                        "transcripts/TRAN A Different New Title.md"])

    def test_transcripts_without_a_source_are_replaced(self):
        self.write(1)
        old = self.dir / "transcripts/TRAN Daily Security News Show.md"
        old.write_text(old.read_text().replace('"https://y/1"', '""'))
        before = self.names()
        self.write(1)
        self.assertEqual(self.names(), before)

    def test_handwritten_files_are_never_touched(self):
        (self.dir / "notes").mkdir()
        mine = self.dir / "notes/SUM Daily Security News Show.md"
        mine.write_text("my own note")
        elsewhere = self.dir / "TRAN Daily Security News Show.md"
        elsewhere.write_text("also mine")
        self.write(1)
        self.write(1, title="Another Title Entirely")
        self.assertEqual((mine.read_text(), elsewhere.read_text()), ("my own note", "also mine"))

    def test_same_prefix_does_not_merge_the_pair(self):
        note = write_note("the summary", self.dir, "n", meta={"title": "T", "source": "u"}, transcript="words",
                          prefix="", transcript_prefix="")
        self.assertIn("the summary", note.read_text())
        self.assertEqual(len(self.names()), 2)

    def test_quotes_in_podcast_fields(self):
        note = write_note("s", self.dir, "n", meta={"title": "T", "show": 'The "Best" Show', "source": "u"},
                          content_type="podcast-note")
        self.assertIn('show: "The \\"Best\\" Show"', note.read_text())


if __name__ == "__main__":
    unittest.main()
