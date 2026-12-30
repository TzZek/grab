"""Say who is speaking in a transcript, when it is more than one person.

NeMo-Speech, a separate program, hears which voice speaks when. The model that
writes the summaries then works out from the text whose voices those are. A
name is only used if it is in the transcript or the description of the video;
anyone else stays "Speaker 1". Without the program, transcripts stay as they are.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

from grab import log, vlog


def find_program() -> str | None:
    return shutil.which(os.environ.get("NEMO_SPEECH_BIN") or "nemo-speech")


def model_path() -> Path:
    return Path(os.environ.get("NEMO_SPEECH_MODEL")
                or Path.home() / ".local/share/nemo-speech/Nemotron-3-Diarization.q8_0.gguf")


# ---------------------------------------------------------------------------
# Which voice speaks when
# ---------------------------------------------------------------------------

@dataclass
class Turn:
    start: float
    end: float
    voice: str


def listen(media: Path, seconds: float = 0) -> list[Turn]:
    """The turns of each voice in a recording. seconds: about how long it is."""
    from grab.transcribe import to_wav
    with tempfile.TemporaryDirectory(prefix="grab_who_") as tmp:
        wav, found = Path(tmp) / "audio.wav", Path(tmp) / "turns.rttm"
        to_wav(media, wav)
        for device in ("auto", "cpu"):  # a graphics driver can fail where the processor does not
            result = subprocess.run(
                [find_program() or "nemo-speech", "diarize", str(wav), "--model", str(model_path()),
                 "--preset", "v3-offline", "--device", device, "--format", "rttm", "--output", str(found), "--force"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=300 + seconds)
            if result.returncode == 0 and found.exists():
                return _read_rttm(found.read_text())
        raise RuntimeError((result.stderr.strip().splitlines() or ["nemo-speech failed"])[-1])


def _read_rttm(text: str) -> list[Turn]:
    """Lines like: SPEAKER name 1 <start> <length> <NA> <NA> <voice> <NA> <NA>"""
    turns = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 8 and parts[0] == "SPEAKER":
            start = float(parts[3])
            turns.append(Turn(start, start + float(parts[4]), parts[7]))
    return turns


def _voice_at(turns: list[Turn], at: float) -> str:
    """The voice at a moment: in a pause the nearest one, and when two people
    talk at once the one who says the least, because the other one goes on."""
    return min(turns, key=lambda t: (max(t.start - at, at - t.end, 0), t.end - t.start)).voice


# ---------------------------------------------------------------------------
# Putting that into the transcript
# ---------------------------------------------------------------------------

@dataclass
class _Word:
    segment: int
    text: str
    start: float
    end: float
    voice: str


_SENTENCE_END = re.compile(r"[.?!\u3002\uff1f\uff01][\"'\u201d\u2019)\]]*$")
# Longer than this it is not one sentence, but a transcript without periods.
_SENTENCE_MAX_WORDS = 60
# In those, a voice heard for fewer words than this only said "yeah" in between.
_RUN_MIN_WORDS = 5
# Someone who says less than this in the whole recording does not count as a speaker.
_VOICE_MIN_WORDS = 5
# Subtitles describe sounds, like (Applause) or [Music]. Nobody says those.
_SOUND = re.compile(r"[(\[\u266a].*[)\]\u266a]")


def _most_common_voice(words: list[_Word]) -> str:
    count = Counter(w.voice for w in words if w.voice)
    return count.most_common(1)[0][0] if count else ""


def _by_sentence(words: list[_Word]) -> None:
    """Give each sentence to the voice that says most of it: the times of single
    words are estimated, so where the speaker changes they are off by a few."""
    begin = 0
    for end, word in enumerate(words, 1):
        if end < len(words) and not _SENTENCE_END.search(word.text):
            continue
        parts = [words[begin:end]]
        if end - begin > _SENTENCE_MAX_WORDS:
            parts = [list(run) for _, run in groupby(parts[0], key=lambda w: w.voice)]
        before = ""
        for part in parts:
            before = before if before and len(part) < _RUN_MIN_WORDS else _most_common_voice(part)
            for w in part:
                w.voice = before
        begin = end


def _only_speakers(words: list[_Word]) -> None:
    """Give what belongs to no speaker to the one before, or at the beginning to the first."""
    count = Counter(w.voice for w in words if w.voice)
    speaking = [voice for voice, said in count.items() if said >= _VOICE_MIN_WORDS]
    voice = speaking[0] if speaking else ""
    for w in words:
        voice = w.voice = w.voice if w.voice in speaking else voice


def label(segments: list[dict], turns: list[Turn]) -> list[dict]:
    """The segments with a "speaker" each, cut in two where the speaker changes.
    They stay as they are when only one person speaks."""
    if not turns:
        return segments
    words: list[_Word] = []
    for number, segment in enumerate(segments):
        said, start, end = segment["text"].split(), segment["start"], segment["end"]
        near = [t for t in turns if t.end > start - 5 and t.start < end + 5] or turns
        each = (end - start) / max(len(said), 1)
        sound = _SOUND.fullmatch(segment["text"].strip())
        words += [_Word(number, word, start + each * i, start + each * (i + 1),
                        "" if sound else _voice_at(near, start + each * (i + 0.5))) for i, word in enumerate(said)]
    _by_sentence(words)
    _only_speakers(words)

    names = {voice: f"Speaker {i}" for i, voice in enumerate(dict.fromkeys(w.voice for w in words), 1)}
    if len(names) < 2:
        return segments
    out = []
    for (_, voice), run in groupby(words, key=lambda w: (w.segment, w.voice)):
        part = list(run)
        out.append({"start": round(part[0].start, 3), "end": round(part[-1].end, 3),
                    "text": " ".join(w.text for w in part), "speaker": names[voice]})
    return out


def people(segments: list[dict] | None) -> list[str]:
    """Everyone who speaks, in order of appearance. Empty if the transcript does not say."""
    return list(dict.fromkeys(s["speaker"] for s in segments or [] if s.get("speaker")))


def _turns_of(segments: list[dict]) -> Iterator[tuple[str, str]]:
    for who, said in groupby(segments, key=lambda s: s.get("speaker") or ""):
        yield who, " ".join(s["text"].strip() for s in said)


def spoken(segments: list[dict]) -> str:
    """The transcript as text, with the name of the speaker in front of what each one says."""
    return "\n\n".join(f"{who}: {said}" if who else said for who, said in _turns_of(segments))


# ---------------------------------------------------------------------------
# Whose voices those are
# ---------------------------------------------------------------------------

_NAMES_PROMPT = """{context}Below are parts of a transcript. It is made by speech recognition, so names can be misspelled in it.

{text}

Who are the speakers? Go through these clues:
- Someone says their own name ("this is Ann", "I'm Ann"). That settles it, even if nobody else mentions the name
- Someone is greeted, thanked or introduced by name. That is the name of the other person, who usually speaks next
- The metadata names the host, the guest or the channel

Only name someone if the clues make it clear. Do not guess from your own knowledge of who this could be: use null instead.
Write a name the way the metadata spells it, or else the way the transcript does.
Reply with only JSON, with the clue first, in at most 30 words, like
{{"Speaker 1": {{"clue": "greets Ann as the guest, so this is the host, who is not named", "name": null}}, "Speaker 2": {{"clue": "greeted as Ann Lee", "name": "Ann Lee"}}}}
The speakers are: {speakers}. They are different people, so no two of them have the same name."""

_NOT_NAMES = {"host", "cohost", "guest", "interviewer", "interviewee", "speaker", "narrator", "moderator", "presenter",
              "unknown", "audience", "caller", "announcer", "none", "null"}
_OPENING_CHARS, _ENDING_CHARS, _TURN_CHARS = 9000, 3000, 700


def _is_unnamed(who: str) -> bool:
    return re.fullmatch(r"Speaker \d+", who) is not None


def _excerpt(segments: list[dict]) -> str:
    """The parts of a transcript where people say who they are: the beginning, the
    end, and where someone who was not there at the beginning speaks first."""
    turns = [f"{who}: {said}" for who, said in _turns_of(segments)]
    speakers = [who for who, _ in _turns_of(segments)]
    text = "\n".join(turns)
    if len(text) <= _OPENING_CHARS + _ENDING_CHARS:
        return text
    opening = text[:_OPENING_CHARS]
    parts = [opening]
    for who in dict.fromkeys(speakers):
        if f"{who}: " not in opening:
            first = speakers.index(who)
            parts.append("\n".join(([turns[first - 1][-_TURN_CHARS:]] if first else []) + [turns[first][:_TURN_CHARS]]))
    return "\n\n[...]\n\n".join([*parts, text[-_ENDING_CHARS:]])


def _plain(text: str) -> str:
    """Only the words of a text, to compare without punctuation and capitals."""
    return " " + " ".join(re.findall(r"[^\W_]+", text.casefold())) + " "


def _checked(name: object, known: str) -> str:
    """A name as far as it really occurs in the text it should come from, or ""."""
    words = str(name or "").split()[:5]
    if _NOT_NAMES & set(_plain(" ".join(words)).split()) or not re.fullmatch(r"\w[\w .'\u2019-]*", " ".join(words)):
        return ""
    while words and _plain(" ".join(words)) not in known:
        words.pop()  # "Naval Ravikant" where only "Naval" is ever mentioned
    found = " ".join(words)
    if found.islower():  # Whisper sometimes writes everything in small letters
        found = found.title()
    return found if re.search(r"[^\W\d_]{2}", found) and found.casefold() not in ("dr.", "mr.", "ms.", "mrs.", "prof.") else ""


def is_private(model: dict) -> bool:
    """Whether a summary model runs on the user's own computers, so it may read
    a transcript that nobody asked to summarize."""
    return model["backend"] == "ollama" and not model["model"].endswith("cloud")


def find_names(segments: list[dict], meta: dict | None, model: dict) -> dict[str, str]:
    """Names for the speakers that can be told from the text, like {"Speaker 1": "Ann Lee"}."""
    from grab.summarize import _quiet_call, format_context
    context = format_context(meta)
    prompt = _NAMES_PROMPT.format(context=context, text=_excerpt(segments), speakers=", ".join(people(segments)))
    reply = _quiet_call(**model, prompt=prompt, temperature=0)
    vlog(f"speakers: {reply}")
    try:
        answers = json.loads(reply[reply.index("{"):reply.rindex("}") + 1])
    except ValueError:
        return {}
    known = _plain(context) + _plain(" ".join(s["text"] for s in segments))
    names = {}
    for who in filter(_is_unnamed, people(segments)):
        answer = answers.get(who)
        names[who] = _checked(answer.get("name") if isinstance(answer, dict) else answer, known)
    # One name for two voices means at least one of them is wrong, and there is no telling which.
    count = Counter(n.casefold() for n in [*names.values(), *people(segments)])
    return {who: name for who, name in names.items() if name and count[name.casefold()] == 1}


# ---------------------------------------------------------------------------
# Main API
# ---------------------------------------------------------------------------

def add(transcript, media: Path, meta: dict | None, model: dict | None = None) -> None:
    """Add the speakers to a TranscriptInfo and its JSON file.

    model: the settings of the summary model, to also look for their names.
    This is an extra, so when it does not work the transcript just stays without.
    """
    segments = transcript.segments
    if not segments:
        return
    if not people(segments):
        if not find_program() or not model_path().exists():
            return
        log("listening for who speaks when...")
        try:
            segments = label(segments, listen(media, segments[-1]["end"]))
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
            log(f"warning: the transcript will not say who is speaking ({e})")
            return
    if not people(segments):
        vlog("only one person speaks")
        return
    if model and any(map(_is_unnamed, people(segments))):
        log("looking for the names of the speakers...")
        try:
            names = find_names(segments, meta, model)
        except Exception as e:  # noqa: BLE001 - names are optional; never fail the transcript over them
            log(f"warning: could not look for the names of the speakers ({e})")
            names = {}
        segments = [{**s, "speaker": names.get(s["speaker"], s["speaker"])} for s in segments]
    log(f"speakers: {', '.join(people(segments))}")
    transcript.segments = segments
    if transcript.json_path:
        path = Path(transcript.json_path)
        path.write_text(json.dumps({**json.loads(path.read_text()), "segments": segments}, indent=2))
