# Transcripts, summaries and notes

From a video to a searchable note, on your own computer.

<img src="images/note.png" width="860" alt="Obsidian with a summary note and its transcript, both made by grab">

<img src="images/pipeline.png" width="860" alt="Listen with Whisper, summarize with Ollama, add tags, save in Obsidian">

## Full pipeline

Download + transcribe + summarize in one command:

```bash
# Download and transcribe
grab "https://youtube.com/watch?v=xyz" --transcribe

# Download, transcribe, and summarize (--summarize implies --transcribe)
grab "https://youtube.com/watch?v=xyz" --summarize

# Full pipeline with Obsidian integration (--vault implies --summarize --transcribe)
grab "https://youtube.com/watch?v=xyz" --vault
```

### Long videos on X

```bash
grab "https://x.com/name/status/123" --vault       # keeps the video too
grab "https://x.com/name/status/123" --vault -a    # only the sound, a much smaller download
```

X has no subtitles to take over, so grab always listens to these itself. If the post lists
chapters (`12:30 Why it broke`), the summary uses them.

How accurate is it? With `whisper.cpp` and `large-v3-turbo`, a 52-minute interview matched the
transcript its makers published in 98.5% of the words. Names are the most common mistake.

## Transcribe

Extract speech-to-text from videos. Tries free subtitle extraction first, falls back to local whisper models.

```bash
# Transcribe a local file
grab transcribe video.mp4

# Choose backend and model
grab transcribe video.mp4 --backend faster-whisper --model large-v3

# Transcribe with a specific language
grab transcribe lecture.mp4 --language ja

# Skip subtitle extraction, go straight to whisper
grab transcribe video.mp4 --no-subs
```

Outputs: `.srt` subtitle file + `.transcript.json` with full text and segments.

### Transcription model

Transcription tries free subtitle extraction via yt-dlp first. If no subtitles exist, it falls back to a local whisper model.

```bash
# Set whisper model size (trades speed for accuracy)
grab config set transcribe_model base            # fast, good enough for clear audio
grab config set transcribe_model small           # better accuracy
grab config set transcribe_model large-v3-turbo  # near large-v3 accuracy, 6x faster
grab config set transcribe_model large-v3        # best accuracy, slowest
```

Whatever the backend, the video title, channel and tags from the yt-dlp
sidecar are passed to Whisper as the initial prompt, which markedly improves
spelling of names and jargon.

**Transcription backends:**

| Backend | Install | Notes |
|---|---|---|
| `ytdlp-subs` | (included) | Extracts existing YouTube subtitles - free, fast, tried first |
| `faster-whisper` | (included) | Default. CPU int8; the PyPI build has no AMD GPU support |
| `whisper.cpp` | build from source | GPU via Vulkan/ROCm/Metal, best choice on AMD and Intel |
| `whisper` | `pip install openai-whisper` | Original OpenAI whisper (CUDA) |
| `mlx-whisper` | `pip install mlx-whisper` | Apple Silicon optimized |

To build whisper.cpp with GPU support, see [Setting up another machine](new-machine.md#5-models). Then:

```bash
grab config set transcribe_backend whisper.cpp
grab config set transcribe_model large-v3-turbo
```

grab looks for `whisper-cli` on PATH (override with `WHISPER_CPP_BIN`) and for
models in `~/.local/share/whisper.cpp/ggml-<model>.bin` (override with
`WHISPER_CPP_MODEL`). Audio is converted to 16 kHz WAV with ffmpeg first, so
any container works.

### Who is speaking

For interviews and podcasts, grab can write who says what:

```markdown
[0:00](https://www.youtube.com/watch?v=xyz&t=0s) **Ann Lee:** Welcome back. Joining me is Bo Kim, who built it.

[0:06](https://www.youtube.com/watch?v=xyz&t=6s) **Bo Kim:** Thank you for having me.
```

This needs one more program, NeMo-Speech, and its small model (126 MB together): see
[Setting up another machine](new-machine.md#5-models). Once they are there, it happens by itself with every
transcript of two or more people. It runs on your own computer, and an hour of talk takes a few seconds.

1. **NeMo-Speech** hears which voice speaks when.
2. **The summary model** works out whose voices those are, from what people say ("joining me is Bo Kim") and from the
   title and description. grab only uses a name that really occurs there. Everyone else stays `Speaker 1`.

The summary then knows who said what. With only `--transcribe`, names are looked up if your summary model runs
in Ollama on your own computer; grab does not send a transcript to an online service unless you ask for a summary.

How accurate is it? In a 52-minute interview, 99.4% of the words got the right speaker, and in a 111-minute episode
with five hosts, 97.9%, compared with the transcripts their makers published. The mistakes are mostly short
remarks while someone else is talking. A name can be misspelled if it is only heard, never written. Summaries
can still mix up who said something, so check the transcript before you quote someone.

In `.transcript.json`, each segment has a `speaker`. The `.srt` stays without names. To turn it off:
`grab config set speaker_names false`.

## Summarize

Summarize a transcript using a local or remote LLM.

```bash
# Summarize an SRT file
grab summarize video.srt

# Summarize a transcript JSON
grab summarize video.transcript.json

# Use a different backend
grab summarize video.srt --backend anthropic

# Use a specific model
grab summarize video.srt --backend ollama --model qwen3.5:9b

# Override model for a single run
grab "https://youtube.com/watch?v=xyz" --summarize --summarize-model qwen3:32b
```

Outputs a `.summary.md` with structured notes: TL;DR, Key Ideas, Details, Resources.

### Summarization model (Ollama)

grab uses [Ollama](https://ollama.com) for local LLM summarization. Install Ollama, then pull a model:

```bash
# Pick a model for your hardware:
ollama pull llama3.2          # ~2GB  - lightweight, works anywhere (default fallback)
ollama pull qwen3.5:9b       # ~7GB  - good balance for most machines
ollama pull qwen3.5:35b      # ~24GB - MoE, only ~3B active, fast
ollama pull qwen3.8:27b      # ~18GB - dense, 262K context, best quality that fits a 24GB+ GPU
```

Set your default model:

```bash
grab config set summarize_model qwen3.8:27b    # or whichever you pulled
```

Thinking mode is disabled through the Ollama API (`think=false`), so reasoning
models do not burn minutes on chain-of-thought before writing the note. The
context window is pinned with `summarize_num_ctx` (default 32768) and grows
automatically when a transcript would not fit. If no model is configured, grab
falls back to `llama3.2`.

The summarizer also receives the source metadata (title, channel, upload date,
description, chapters) from the yt-dlp sidecar, so names that Whisper misheard
are spelled correctly in the note. Output that is empty, mostly special tokens,
or implausibly short is rejected before anything is written to the vault.

**Other LLM backends**, if you don't want to run models locally:

```bash
# Claude API
uv pip install anthropic
grab config set summarize_backend anthropic
# Set ANTHROPIC_API_KEY in your environment

# OpenAI API
uv pip install openai
grab config set summarize_backend openai
# Set OPENAI_API_KEY in your environment

# Any OpenAI-compatible server (llama.cpp, vLLM, etc.)
uv pip install openai
grab config set summarize_backend openai-compatible
grab config set summarize_api_base http://localhost:8080/v1
```

### Topic tags: LLM or decision model

By default the summarizer appends a `Tags:` line that grab parses. With a
taxonomy set, you can instead ask a decision model (Jev, or the open-weight
Kev family) for a calibrated probability per tag. Decision models return typed
answers rather than text, so there is nothing to parse and no invented tags.

```bash
# Kev-9B runs in Ollama 0.40.4 or later (Apache 2.0, 9.5 GB; kev:4b-q8_0 is half that)
ollama pull kev:9b-q8_0

grab config set auto_tags_taxonomy "security, ai, devops, cloud, privacy"
grab config set tags_backend decision          # llm (default) or decision
grab config set tags_threshold 0.5             # min probability for a tag
```

Content that fits none of your topics gets no topic tags. Another server with the
same `/v1/systemone` API (Jev, or Kev's own) works too: set `tags_api_base`, `tags_model`
and, if it wants one, `tags_api_key`. If the decision endpoint is down, grab logs a warning and asks the summary
model to pick from the taxonomy instead.

## Obsidian integration

Save summaries directly to your Obsidian vault as searchable notes with YAML frontmatter.

```bash
# One-time setup: point grab at your vault
grab config set obsidian_vault ~/obsidian-git-sync
grab config set obsidian_folder reference/videos   # default

# Now --vault does everything: download → transcribe → summarize → vault note
grab "https://youtube.com/watch?v=xyz" --vault
```

Each `--vault` run creates two notes in your vault:

1. **Summary note** (`SUM <title>.md`): structured summary with YAML frontmatter, info callout, and a `[[backlink]]` to the transcript
2. **Transcript note** (`TRAN <title>.md`): full transcript text, tagged `transcript`, backlinked from the summary

The filename prefix makes the pair easy to tell apart in a long file list, and the
title part is cut at a word boundary (60 chars by default) so names stay short.
For titles like `Talk Name | DEF CON 34 | Workshop` only the first segment is kept.
If a different source already has a note with the same short name, the new one gets
a number (`SUM Show Name (2).md`). Configurable:

```toml
note_summary_prefix = "SUM"
note_transcript_prefix = "TRAN"
note_title_max = "60"
obsidian_transcript_folder = "reference/transcripts"   # empty = next to the summary
```

### Descriptive titles for videos

YouTube titles are often clickbait ("we're so back", "If you have a Claude sub,
watch this") and tell you nothing when you scan your notes later. With
`retitle_videos` on, grab asks the summarizer for a plain title based on the
finished summary and files the note under that instead:

```bash
grab config set retitle_videos true
```

```
retitled: "we're so back" -> 'Mitchell Hashimoto Solves GTK Flicker Bug with AI'
```

- Applies to videos and podcasts only. Article and PDF titles are left alone.
- The original title is kept in frontmatter as `original_title`, shown in the
  info callout, and added to `aliases`, so Obsidian's quick switcher and search
  still find the note by its YouTube name.
- Titles respect `note_title_max`. If the model gives nothing usable, the
  original title is kept.
- Grabbing a URL that already has a note reuses that note's title (including
  one you edited by hand) and replaces the old note rather than adding a second.

Notes include:
- **YAML frontmatter**: tags (auto-generated from category + channel), title, author, source URL, date, duration
- **Info callout**: channel, URL, duration at a glance
- **Structured summary**: TL;DR → Key Ideas → Details → Resources
- **Transcript backlink**: `[[TRAN Video Title]]` so you can always reference the source
- **Clickable terminal link**: click the note title in your terminal to open it in Obsidian

Example summary note:

```markdown
---
tags:
  - video-note
  - education
  - 3blue1brown
type: video-note
title: "But what is a neural network? | Deep learning chapter 1"
author: "3Blue1Brown"
source: "https://www.youtube.com/watch?v=aircAruvnKk"
date: 2017-10-05
duration: "18m40s"
---

# But what is a neural network? | Deep learning chapter 1

> [!info] Source
> **Channel:** 3Blue1Brown
> **URL:** https://www.youtube.com/watch?v=aircAruvnKk
> **Duration:** 18m40s

**Full transcript:** [[TRAN But what is a neural network Deep learning chapter 1]]

**TL;DR** Neural networks recognize patterns by passing data through
layers of neurons with adjustable weights and biases...

## Key Ideas
- ...

## Details
- ...

## Resources
- ...
```

The companion transcript note (`TRAN Video Title.md`) contains the full text with its own frontmatter:

```markdown
---
tags:
  - transcript
type: transcript
title: "But what is a neural network? | Deep learning chapter 1"
author: "3Blue1Brown"
source: "https://www.youtube.com/watch?v=aircAruvnKk"
---

# Transcript: But what is a neural network? | Deep learning chapter 1

[0:04](https://www.youtube.com/watch?v=aircAruvnKk&t=4s) This is a 3. It's sloppily written and rendered at an extremely low resolution of 28x28 pixels, but your brain has no trouble recognizing it as a 3. ...
```

Each paragraph starts with its time. On YouTube, Twitch, Vimeo and Dailymotion the
time is a link that opens the video at that moment. `grab config set
transcript_timestamps false` turns this off.
