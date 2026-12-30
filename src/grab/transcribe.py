"""Transcribe audio/video to text. Multi-backend via BACKENDS dict.

Backends:
  ytdlp-subs     — extract existing subtitles via yt-dlp (free, tried first)
  faster-whisper  — default local model (pip install faster-whisper)
  whisper         — original openai-whisper
  whisper.cpp     — via subprocess
  mlx-whisper     — Apple Silicon optimized

Run directly: python -m grab.transcribe video.mp4 --backend faster-whisper --model base
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import wave
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from grab import log
from grab.probe import probe
from grab.progress import Progress, run_lines
from grab.util import add_folder_paths, parse_subtitles, ytdlp_cmd


@dataclass
class TranscriptInfo:
    text: str
    source: str
    language: str | None = None
    srt_path: str | None = None
    json_path: str | None = None
    segments: list[dict] = field(default_factory=list)  # {"start", "end", "text"}, and "speaker" if known

    def to_dict(self) -> dict:
        data = {k: v for k, v in asdict(self).items() if v is not None and k != "segments"}
        return add_folder_paths(data, "srt_path", "json_path")

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _format_ts(seconds: float) -> str:
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _write_srt(segments: list, output_path: Path) -> None:
    """Write SRT from segment objects or dicts."""
    lines = []
    for i, seg in enumerate(segments, 1):
        start = seg["start"] if isinstance(seg, dict) else seg.start
        end = seg["end"] if isinstance(seg, dict) else seg.end
        text = (seg["text"] if isinstance(seg, dict) else seg.text).strip()
        lines += [str(i), f"{_format_ts(start)} --> {_format_ts(end)}", text, ""]
    output_path.write_text("\n".join(lines))


# Whisper decodes in 30 s windows; a stretch longer than that with no text
# almost always means a window was dropped (hallucination suppression),
# not that the speaker paused.
_GAP_WARN_SECONDS = 25


def _warn_on_gaps(segments: list[dict]) -> None:
    gaps = [(prev["end"], nxt["start"] - prev["end"]) for prev, nxt in zip(segments, segments[1:])
            if nxt["start"] - prev["end"] > _GAP_WARN_SECONDS]
    if gaps:
        lost = sum(g for _, g in gaps)
        where = ", ".join(f"{int(at // 60)}:{int(at % 60):02d}" for at, _ in gaps[:5])
        log(f"warning: {len(gaps)} silent stretch(es) over {_GAP_WARN_SECONDS}s ({lost:.0f}s total) at {where}; "
            "the transcript may be missing speech")


# Shorter stretches without text are ordinary pauses.
_GAP_RETRY_SECONDS = 5


def _as_dicts(segments: Iterable) -> list[dict]:
    return [{k: s[k] if isinstance(s, dict) else getattr(s, k) for k in ("start", "end", "text")} for s in segments]


def _gaps(segments: list[dict], duration: float) -> list[tuple[float, float]]:
    """Where a transcript has no text for a while, the start and the end included."""
    edges = [0.0, *(t for s in segments for t in (s["start"], s["end"])), duration]
    return [(a, b) for a, b in zip(edges[::2], edges[1::2]) if b - a > _GAP_RETRY_SECONDS]


def _fill_gaps(segments: list[dict], duration: float, prompt: str,
               listen: Callable[[list[tuple[float, float]]], Iterable]) -> list[dict]:
    """Transcribe the stretches without text again, without the prompt.

    The prompt can make Whisper skip the rest of a 30 s window without a word.
    listen gets the stretches and returns their segments, timed from the start of the file.
    """
    gaps = _gaps(segments, duration) if prompt else []
    if not gaps:
        return segments
    log(f"checking {len(gaps)} stretch(es) without text again...")
    found = [s for s in _as_dicts(listen(gaps))
             if s["text"].strip() and any(a <= (s["start"] + s["end"]) / 2 <= b for a, b in gaps)]
    return sorted([*segments, *found], key=lambda s: s["start"])


def to_wav(source: Path, target: Path) -> None:
    """The sound of any audio or video file as 16 kHz mono PCM, which is all that
    whisper.cpp and NeMo-Speech read on their own."""
    result = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(source),
         "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(target)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed to extract audio:\n{result.stderr}")


def _flat(gaps: list[tuple[float, float]]) -> list[float]:
    return [t for gap in gaps for t in gap]


def _save_transcript(segments: list, lang: str | None, source: str,
                     input_path: Path, output_dir: Path) -> TranscriptInfo:
    """Common post-processing: write SRT + JSON, return TranscriptInfo."""
    srt_path = output_dir / (input_path.stem + ".srt")
    _write_srt(segments, srt_path)

    seg_dicts = [
        {"start": (s["start"] if isinstance(s, dict) else s.start),
         "end": (s["end"] if isinstance(s, dict) else s.end),
         "text": (s["text"] if isinstance(s, dict) else s.text).strip()}
        for s in segments
    ]
    text = " ".join(s["text"] for s in seg_dicts)
    if source != "ytdlp-subs":
        _warn_on_gaps(seg_dicts)

    json_path = output_dir / (input_path.stem + ".transcript.json")
    json_path.write_text(json.dumps({"text": text, "language": lang, "segments": seg_dicts}, indent=2))

    return TranscriptInfo(text=text, source=source, language=lang,
                          srt_path=str(srt_path), json_path=str(json_path), segments=seg_dicts)


def load_transcript(media_path: Path) -> TranscriptInfo | None:
    """The transcript an earlier run saved next to a file, if there is one."""
    json_path, srt_path = media_path.with_suffix(".transcript.json"), media_path.with_suffix(".srt")
    try:
        data = json.loads(json_path.read_text())
        return TranscriptInfo(text=data["text"], source="an earlier run", language=data.get("language"),
                              srt_path=str(srt_path) if srt_path.exists() else None,
                              json_path=str(json_path), segments=data["segments"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Backend: ytdlp-subs
# ---------------------------------------------------------------------------

def _get_url_from_sidecar(input_path: Path) -> str | None:
    for name in [input_path.with_suffix(".info.json"),
                 input_path.parent / f"{input_path.stem}.info.json"]:
        if name.exists():
            try:
                data = json.loads(name.read_text())
                if data.get("clip"):
                    return None  # subtitles there cover the full video
                return data.get("webpage_url") or data.get("original_url") or data.get("url")
            except (json.JSONDecodeError, OSError):
                pass
    return None


def _transcribe_ytdlp_subs(url_or_path: str, output_dir: Path, language: str,
                           stem: str = "subs") -> TranscriptInfo | None:
    url = url_or_path
    if os.path.exists(url_or_path):
        url = _get_url_from_sidecar(Path(url_or_path))
        if not url:
            return None

    lang = language or "en"
    # Use a temp dir so stale subtitle files from previous runs can't leak
    import tempfile
    with tempfile.TemporaryDirectory(prefix="grab_subs_") as tmp:
        tmp_dir = Path(tmp)
        # --no-playlist: with a watch?v=...&list=... URL every video in the
        # list would write to the same subtitle file, and the first one wins.
        cmd = [*ytdlp_cmd(), "--no-playlist", "--write-subs",
               "--sub-langs", f"{lang},{lang}-.*",  # also en-US, en-GB
               "--sub-format", "srt/vtt/best", "--convert-subs", "srt", "--skip-download", "-o", str(tmp_dir / "subs"), url]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except FileNotFoundError:
            return None
        except subprocess.TimeoutExpired:
            log("subtitle lookup timed out, transcribing instead")
            return None
        if result.returncode != 0:
            return None

        # The plain language first, then its regional versions.
        for path in sorted([*tmp_dir.glob("subs.*.srt"), *tmp_dir.glob("subs.*.vtt")], key=lambda p: (len(p.name), p.name)):
            segments = parse_subtitles(path.read_text(encoding="utf-8", errors="replace"))
            if segments:
                return _save_transcript(segments, lang, "ytdlp-subs", Path(f"{stem}.srt"), output_dir)
    return None


# ---------------------------------------------------------------------------
# Backend: faster-whisper
# ---------------------------------------------------------------------------

def _transcribe_faster_whisper(input_path: Path, output_dir: Path, model: str, language: str,
                               initial_prompt: str = "") -> TranscriptInfo:
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise RuntimeError("faster-whisper not installed. Install: pip install faster-whisper")
    log(f"transcribing with faster-whisper (model={model})...")
    wmodel = WhisperModel(model, compute_type="int8")
    kwargs = {}
    if language:
        kwargs["language"] = language
    if initial_prompt:
        kwargs["initial_prompt"] = initial_prompt
    segments_iter, info = wmodel.transcribe(str(input_path), **kwargs)
    segments = []
    with Progress("transcribing", info.duration) as progress:
        for segment in segments_iter:
            segments.append(segment)
            progress.update(segment.end)
    segments = _fill_gaps(_as_dicts(segments), info.duration, initial_prompt, lambda gaps: wmodel.transcribe(
        str(input_path), language=info.language, clip_timestamps=_flat(gaps))[0])
    return _save_transcript(segments, info.language, "faster-whisper", input_path, output_dir)


# ---------------------------------------------------------------------------
# Backend: whisper (openai-whisper)
# ---------------------------------------------------------------------------

def _transcribe_whisper(input_path: Path, output_dir: Path, model: str, language: str,
                        initial_prompt: str = "") -> TranscriptInfo:
    try:
        import whisper
    except ImportError:
        raise RuntimeError("openai-whisper not installed. Install: pip install openai-whisper")
    log(f"transcribing with whisper (model={model})...")
    wmodel = whisper.load_model(model)
    kwargs = {}
    if language:
        kwargs["language"] = language
    if initial_prompt:
        kwargs["initial_prompt"] = initial_prompt
    result = wmodel.transcribe(str(input_path), **kwargs)
    segments = _fill_gaps(_as_dicts(result.get("segments", [])), probe(input_path).duration_seconds or 0, initial_prompt,
                          lambda gaps: wmodel.transcribe(str(input_path), language=result.get("language"),
                                                         clip_timestamps=_flat(gaps))["segments"])
    return _save_transcript(segments, result.get("language"), "whisper", input_path, output_dir)


# ---------------------------------------------------------------------------
# Backend: whisper.cpp
# ---------------------------------------------------------------------------

def _find_whisper_cpp_bin() -> str:
    override = os.environ.get("WHISPER_CPP_BIN")
    if override:
        return override
    import shutil
    for name in ("whisper-cli", "whisper-cpp", "whisper"):
        if shutil.which(name):
            return name
    raise RuntimeError(
        "whisper.cpp not found. Build it (cmake -B build -DGGML_VULKAN=ON && cmake --build build) "
        "and put whisper-cli on PATH, or set WHISPER_CPP_BIN"
    )


def _transcribe_whisper_cpp(input_path: Path, output_dir: Path, model: str, language: str,
                            initial_prompt: str = "") -> TranscriptInfo:
    whisper_bin = _find_whisper_cpp_bin()
    model_path = Path(os.environ.get("WHISPER_CPP_MODEL",
                                     str(Path.home() / ".local/share/whisper.cpp" / f"ggml-{model}.bin")))
    if not model_path.exists():
        raise RuntimeError(
            f"whisper.cpp model not found: {model_path}\n"
            f"Download: curl -L -o {model_path} "
            f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{model}.bin"
        )

    import tempfile
    log(f"transcribing with whisper.cpp (model={model})...")
    with tempfile.TemporaryDirectory(prefix="grab_wcpp_") as tmp:
        tmp_dir = Path(tmp)
        wav = tmp_dir / "audio.wav"
        to_wav(input_path, wav)

        def run(files: list[Path], lang: str, prompt: str = "") -> tuple[list[list[dict]], str | None]:
            """The segments of each file, and the language of the first."""
            cmd = [whisper_bin, "-m", str(model_path), "-oj", "-l", lang or "auto", "-np", "-pp"]
            for file in files:
                cmd += ["-f", str(file), "-of", str(file.with_suffix(""))]
            if prompt:
                cmd += ["--prompt", prompt]
            with Progress("transcribing", 100) as progress:
                def on_line(line: str) -> bool:
                    if (m := re.search(r"progress =\s*(\d+)%", line)):
                        progress.update(int(m[1]))
                    return m is not None
                result = run_lines(cmd, on_line, stream="stderr")
            if result.returncode != 0:
                raise RuntimeError(f"whisper.cpp failed:\n{result.stderr or result.stdout}")
            if not all(file.with_suffix(".json").exists() for file in files):
                raise RuntimeError("whisper.cpp produced no output")
            data = [json.loads(file.with_suffix(".json").read_text()) for file in files]
            return [[{"start": seg["offsets"]["from"] / 1000.0, "end": seg["offsets"]["to"] / 1000.0,
                      "text": seg["text"]} for seg in d.get("transcription", [])]
                    for d in data], (data[0].get("result") or {}).get("language")

        def listen(gaps: list[tuple[float, float]]) -> list[dict]:
            files = [tmp_dir / f"gap{i}.wav" for i in range(len(gaps))]
            for file, (a, b) in zip(files, gaps):
                with wave.open(str(wav)) as whole, wave.open(str(file), "wb") as part:
                    part.setparams(whole.getparams())
                    whole.setpos(int(a * whole.getframerate()))
                    part.writeframes(whole.readframes(int((b - a) * whole.getframerate())))
            return [{**s, "start": a + s["start"], "end": min(a + s["end"], b)}
                    for (a, b), found in zip(gaps, run(files, lang or "")[0]) for s in found]

        (segments,), lang = run([wav], language, initial_prompt)
        lang = lang or language or None
        with wave.open(str(wav)) as audio:
            duration = audio.getnframes() / audio.getframerate()
        segments = _fill_gaps(segments, duration, initial_prompt, listen)

    return _save_transcript(segments, lang, "whisper.cpp", input_path, output_dir)


# ---------------------------------------------------------------------------
# Backend: mlx-whisper
# ---------------------------------------------------------------------------

def _transcribe_mlx_whisper(input_path: Path, output_dir: Path, model: str, language: str,
                            initial_prompt: str = "") -> TranscriptInfo:
    try:
        import mlx_whisper
    except ImportError:
        raise RuntimeError("mlx-whisper not installed. Install: pip install mlx-whisper")
    log(f"transcribing with mlx-whisper (model={model})...")
    kwargs = {}
    if language:
        kwargs["language"] = language
    if initial_prompt:
        kwargs["initial_prompt"] = initial_prompt
    result = mlx_whisper.transcribe(str(input_path), path_or_hf_repo=model, **kwargs)
    segments = _fill_gaps(_as_dicts(result.get("segments", [])), probe(input_path).duration_seconds or 0, initial_prompt,
                          lambda gaps: mlx_whisper.transcribe(str(input_path), path_or_hf_repo=model,
                                                              language=result.get("language"),
                                                              clip_timestamps=_flat(gaps))["segments"])
    return _save_transcript(segments, result.get("language"), "mlx-whisper", input_path, output_dir)


# ---------------------------------------------------------------------------
# Main API
# ---------------------------------------------------------------------------

BACKENDS = {
    "ytdlp-subs": _transcribe_ytdlp_subs,
    "faster-whisper": _transcribe_faster_whisper,
    "whisper": _transcribe_whisper,
    "whisper.cpp": _transcribe_whisper_cpp,
    "mlx-whisper": _transcribe_mlx_whisper,
}


# Keep the prompt to a sentence or two of prose. Whisper treats it as
# preceding speech, and a long comma-separated list (the uploader's tag
# cloud, say) makes large-v3-turbo blank out whole 30 s windows: on a
# 44-minute talk a 400-char prompt with tags lost five windows, while
# channel + title alone lost none.
_INITIAL_PROMPT_MAX_CHARS = 160


def metadata_prompt(meta: dict | None) -> str:
    """Build a Whisper initial prompt from sidecar metadata.

    Whisper treats the prompt as preceding transcript, so proper nouns in it
    (channel, speaker, product names) are far more likely to be spelled
    correctly in the output.
    """
    if not meta:
        return ""
    parts = []
    author = meta.get("channel") or meta.get("uploader") or meta.get("author") or meta.get("show")
    if author:
        parts.append(str(author))
    title = meta.get("title")
    if title:
        parts.append(str(title))
    prompt = ". ".join(p.rstrip(".") for p in parts if p)
    if prompt:
        prompt += "."
    if len(prompt) > _INITIAL_PROMPT_MAX_CHARS:
        prompt = prompt[:_INITIAL_PROMPT_MAX_CHARS].rsplit(" ", 1)[0]
    return prompt


def transcribe(
    input_path: str | Path, backend: str = "faster-whisper", model: str = "base",
    language: str = "", output_dir: str | Path | None = None,
    url: str | None = None, try_subs_first: bool = True,
    initial_prompt: str = "",
) -> TranscriptInfo:
    """Transcribe audio/video to text."""
    input_path = Path(input_path)
    if not input_path.exists():
        raise FileNotFoundError(f"Input file not found: {input_path}")
    if output_dir is None:
        output_dir = input_path.parent
    else:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

    if try_subs_first:
        result = _transcribe_ytdlp_subs(url or str(input_path), output_dir, language or "en",
                                        stem=input_path.stem)
        if result:
            log(f"transcript extracted from subtitles ({result.language})")
            return result

    if backend == "ytdlp-subs":
        raise RuntimeError("No subtitles available for this video")
    if backend not in BACKENDS:
        raise ValueError(f"Unknown backend: {backend}. Available: {', '.join(BACKENDS.keys())}")

    result = BACKENDS[backend](input_path, output_dir, model, language, initial_prompt)
    log(f"transcribed with {backend}: {len(result.text)} chars")
    return result


# ---------------------------------------------------------------------------
# Standalone CLI
# ---------------------------------------------------------------------------

def main() -> None:
    import argparse

    from grab.config import load as load_config
    config = load_config()
    parser = argparse.ArgumentParser(prog="grab-transcribe", description="Transcribe audio/video to text")
    parser.add_argument("input", help="Audio/video file to transcribe")
    parser.add_argument("--backend", default=config.get("transcribe_backend", "faster-whisper"), choices=list(BACKENDS.keys()))
    parser.add_argument("--model", default=config.get("transcribe_model", "base"), help="Model name")
    parser.add_argument("--language", default=config.get("transcribe_language", ""), help="Language code (e.g. en, ja)")
    parser.add_argument("--output-dir", help="Output directory (default: same as input)")
    parser.add_argument("--url", help="Original URL (for subtitle extraction)")
    parser.add_argument("--no-subs", action="store_true", help="Skip subtitle extraction attempt")
    args = parser.parse_args()

    from grab.obsidian import load_video_metadata
    meta = load_video_metadata(Path(args.input))
    result = transcribe(
        input_path=args.input, backend=args.backend, model=args.model,
        language=args.language, output_dir=args.output_dir, url=args.url,
        try_subs_first=not args.no_subs,
        initial_prompt=metadata_prompt(meta),
    )
    if str(config.get("speaker_names", "true")).lower() != "false":
        from grab import speakers
        from grab.summarize import model_settings
        model = model_settings(config)
        speakers.add(result, Path(args.input), meta, model if speakers.is_private(model) else None)
    print(result.to_json())


if __name__ == "__main__":
    main()
