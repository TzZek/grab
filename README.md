# grab

Download, compress, transcribe, and summarize media. Modular Python CLI: each module is independently runnable.

## Install

```bash
git clone https://github.com/TzZek/grab.git
cd grab
uv venv && source .venv/bin/activate
uv pip install -e .
```

Setting up a second machine, or want the whole local pipeline (transcription,
summaries, tags, Obsidian)? See [docs/new-machine.md](docs/new-machine.md).
`grab doctor` reports what a machine is still missing:

```
$ grab doctor
  [ ok ] ffmpeg           /usr/bin/ffmpeg
  [ ok ] yt-dlp           2026.11.23 (bundled)
  [FAIL] ollama model     qwen3.8:27b not pulled; run: ollama pull qwen3.8:27b
  [warn] decision tagger  kev:9b-q8_0 not pulled, so the summary model picks the tags; run: ollama pull kev:9b-q8_0
```

### Optional dependencies

```bash
# faster-whisper and the ollama client are core dependencies; the extras
# below add the less common paths.

# Instagram stories/highlights photo support
uv pip install -e ".[stories]"       # installs gallery-dl

# Everything
uv pip install -e ".[all]"
```

## Model setup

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

**Other LLM backends** — if you don't want to run models locally:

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

**whisper.cpp on an AMD GPU** (Vulkan works on any 1.3-capable driver; no ROCm needed):

```bash
git clone https://github.com/ggml-org/whisper.cpp ~/.local/src/whisper.cpp
cd ~/.local/src/whisper.cpp
cmake -B build -DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release
cmake --build build -j --config Release
ln -s $PWD/build/bin/whisper-cli ~/.local/bin/whisper-cli

mkdir -p ~/.local/share/whisper.cpp
curl -L -o ~/.local/share/whisper.cpp/ggml-large-v3-turbo.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin

grab config set transcribe_backend whisper.cpp
grab config set transcribe_model large-v3-turbo
```

grab looks for `whisper-cli` on PATH (override with `WHISPER_CPP_BIN`) and for
models in `~/.local/share/whisper.cpp/ggml-<model>.bin` (override with
`WHISPER_CPP_MODEL`). Audio is converted to 16 kHz WAV with ffmpeg first, so
any container works.

## Usage

### Interactive UI

Run `grab` with no arguments (or `grab ui [url]`) to get a form instead of
flags. It reads a URL from the clipboard, detects the content type, and shows
only the options that apply: size target, quality, and clip times for videos, GIF
settings, image format, archive/PDF for articles, and
transcribe/summarize/Obsidian for anything with speech. Saved profiles appear
as a dropdown.

The equivalent command line is rendered live above the buttons, so the flags
are always visible. `ctrl+r` (or Enter in the URL field) runs it with output
streaming in the log pane, `ctrl+y` copies the command to the clipboard for
use in a shell or script, `ctrl+x` cancels a running job, `ctrl+q` quits.

While a job runs, a line above the buttons shows how far it is. Running another
link meanwhile puts it in a queue, listed below that line, where waiting jobs can
be removed. Paste several links at once to queue them all with the same options.
A link to a playlist, channel or album shows its videos: `space` picks one, `a`
picks all.

When a job is done, click the saved path in the log to open the file, or "show
in folder" next to it to see it in your file manager. The same two buttons
appear above the log for the last saved file, and `ctrl+o` opens it.

Paste a video link and the title, channel, length, date and best quality appear
under it, and a preview opens below the form: the first and last picture of the
clip, or of the whole video while there are no clip times. If the video has
chapters, pick one to fill in the clip times. Local files work the same way once
a time is entered.

- up/down moves a time by 1 second, shift+up/down by 10
- `ctrl+g` plays the clip (without sound), `ctrl+g` again stops
- `ctrl+t` opens or closes the preview, also without a clip time

This looks up links to known video sites as soon as they are in the form, also
when they came from the clipboard. To wait until you enter a time or press
`ctrl+t`: `grab config set auto_preview false`.

Nothing has to be downloaded first: pictures are read straight from the site. A quick version appears first and
is replaced by a sharper one (up to 720p) when that has loaded.

Real images are shown in terminals with kitty graphics (Ghostty, kitty) or sixel
(foot, WezTerm, Konsole, Windows Terminal), also inside zellij. Elsewhere,
including tmux, the picture is made of coarse blocks.

The UI only ever launches `grab <url> <flags>`; everything below still works
exactly the same from the command line, and `grab --help` is unchanged.

### Download & compress

```bash
# Download a video
grab "https://youtube.com/watch?v=xyz"

# Download and compress for Discord (10MB)
grab "https://instagram.com/reel/abc123" -p discord

# Custom size target in MB
grab "https://tiktok.com/@user/video/123" -p 8

# Audio only
grab "https://youtube.com/watch?v=xyz" -a

# Convert to GIF
grab "https://twitter.com/user/status/123" --gif

# GIF from local file
grab gif video.mp4 --fps 10 --width 320

# GIF with a name of your choice (the source video is kept next to it)
grab "https://twitter.com/user/status/123" --gif -o clip.gif

# Best available quality (-q takes max, 1080, 720, ...; for vertical video
# the number is the width, so 1080 means 1080x1920)
grab "https://youtube.com/watch?v=xyz" -q max

# Several links, or a file of them
grab "https://youtu.be/a" "https://youtu.be/b" -p discord
grab --batch urls.txt -p discord

# Some videos of a playlist, channel or album, or all of them
grab "https://youtube.com/playlist?list=xyz" --items 1-3,7
grab "https://youtube.com/playlist?list=xyz" --items all
```

A run with several links goes on when one fails, lists the failed ones at the
end, and exits with status 1. A plain link to a playlist is refused, so that a
channel with a thousand videos is not downloaded by accident. Streams that are
still live are refused too, because they would be recorded until they end.

**Nothing is downloaded twice.** The same link with the same options reuses the
file from the earlier run, and its transcript. So if a summary fails, run the same
command again and it continues from there, and an interrupted playlist only gets
what is missing. `--again` downloads anyway. What was downloaded is remembered in
`~/.local/share/grab/history.jsonl`; delete a file, or the history, to start over.

JSON output keeps `path` as the saved file and also includes `folder_path`, so you can choose whether to open the file itself or just its containing folder. Related file fields such as `text_path`, `srt_path`, and `json_path` get matching `*_folder_path` entries.

### Clips and captions

Get only part of a video or audio, from a link or a file you already have:

```bash
grab clip "https://youtube.com/watch?v=xyz" 12:30-13:45
grab clip video.mp4 0:10-0:40 --captions -p discord
grab clip video.mp4 1:02:03-                       # from there to the end
grab "https://youtube.com/watch?v=xyz" --clip 90-120 --gif   # same thing as a flag
```

Times can be `12:30`, `1:02:03`, `90` (seconds) or `1h2m3s`. All other flags
work on the clip: `-p`, `--gif`, `-a`, `--transcribe`, `--vault` and so on.

- Where yt-dlp does the download, only the requested part is fetched, so a clip
  from a long VOD is quick. Other sources are downloaded whole and then cut.
- `--captions` transcribes the speech with your configured backend and burns it
  into the picture. It also works without `--clip`, on the whole video.
- Clips of local files are saved next to the original, which is never changed.
- A clip saved with `--vault` gets its own note, whose source link opens the
  video at the start of the clip on YouTube and Twitch.
- Clips need a post with a single video; podcasts, stories, and carousels are not
  supported.

### Posts on X

Save a post as a picture: name, text, photos or a still of the video, the quoted
post, date and numbers.

```bash
grab "https://x.com/name/status/123" --post                 # picture of the post
grab "https://x.com/name/status/123" --post --full-links    # with links written out in full
grab "https://x.com/name/status/123" --post-gif             # also a GIF in which the video plays, 3 seconds
grab "https://x.com/name/status/123" --post-gif --post-gif-seconds 6
grab "https://x.com/name/status/123" --post-gif --clip 0:05-0:09   # that part of the video
grab "https://x.com/name/status/123" --post --post-media    # also the video or photos themselves
grab "https://x.com/name/status/123" --post --post-theme dark
grab "https://x.com/name/status/123" --post --post-theme omarchy   # colors of your current Omarchy theme
grab post "https://x.com/name/status/123"                   # text and full links as JSON
```

In the UI these are the "Post" rows, which appear for links to X posts. "Dark mode"
gives the picture and the GIF a dark look, and "Omarchy theme" the colors of the theme
your desktop has at that moment (only offered on [Omarchy](https://omarchy.org)). The
preview follows along when you switch themes. Tick "preview" to see the picture first, exactly as it will be saved. It is redrawn when you
change the look, and a click opens it in full size. To always start with the preview
on: `grab config set post_preview true`. If the post has a video, its start
and end are next to it, and `ctrl+g` plays it. The GIF is only offered then. A post with nothing but text is saved as a
picture without any flag.

**Links are shown, never opened.** X cuts long links off and hides them behind
`t.co`, but also says where each one leads. grab lists the full addresses in its
output, and in the UI as soon as a post is pasted. Short links like `bit.ly/...` get a
note, because their real destination stays hidden until someone opens them.
The picture has them cut off, as on X, unless you ask for `--full-links`.

- The picture is drawn by grab from X's own data, not by a screenshot service. That
  takes an installed Chromium, Chrome or Brave, which gets no network access.
- Posts are read without logging in. Only if X refuses that is your saved login used
  (`grab cobalt cookies <browser>`), and the output says so.
- `-p discord` keeps both the picture and the GIF within that size.
- `grab config set post_theme dark` makes dark mode the default, `omarchy` the colors of
  your Omarchy theme. Text and links are made lighter or darker where a theme would leave
  them hard to read.

### Supported platforms

URLs from these platforms route straight to the media pipeline (cobalt where it helps, yt-dlp otherwise):

YouTube, Instagram, Twitter/X, TikTok, Facebook (incl. `fb.watch`), Reddit (incl. `redd.it`), Pinterest, Snapchat, Tumblr, Bluesky, Twitch, Kick, Vimeo, Dailymotion, Rumble, Streamable, Loom, Bilibili, VK, OK.ru, Rutube, Newgrounds, Xiaohongshu, SoundCloud, Bandcamp.

Anything else is classified by file extension or Content-Type (image, PDF, podcast feed) and falls back to the article pipeline for HTML pages.

#### Twitch and Kick VODs

Finished broadcasts download like any other video: pass the VOD link (`twitch.tv/videos/<id>`, `kick.com/<channel>/videos/<uuid>`) or a clip link. Kick sits behind Cloudflare bot protection, so grab installs yt-dlp's `curl-cffi` extra and impersonates a browser for `kick.com` URLs. Bare channel URLs (`twitch.tv/<channel>`, `kick.com/<channel>`) point at the live stream, not a VOD, and are rejected with a hint. Sub-only VODs use the same cookie plumbing as other platforms: `grab cobalt cookies <browser>` picks up your Twitch and Kick sessions.

VODs are long; `grab <vod> -a` downloads the audio-only stream (Twitch exposes one directly) instead of pulling hours of video, which pairs well with `--transcribe`/`--summarize`.

### Images vs videos vs GIFs

grab types every downloaded file and reports it as `media_type` in the JSON output:

- **`image`**: static files (jpg, png, single-frame gif, webp, ...). Resized and converted with ImageMagick.
- **`gif`**: animated images (multi-frame gif, animated webp/apng). Animated GIFs are compressed with ffmpeg palette generation and stay GIFs; presets never silently turn them into webp or mp4.
- **`video`**: anything with a real video stream. Compressed with two-pass x264.
- **`audio`**: audio-only files, including mp3s with embedded cover art.

Twitter/X serves its "GIFs" as looping mp4s; cobalt converts them back to real `.gif` files on download. Gallery and carousel posts can mix photos, videos, and gifs; each item is typed and processed independently.

### Direct images

Direct image URLs (jpg/jpeg/png/webp/gif/heic/avif/bmp/tiff/svg) get their own pipeline. They are downloaded and optionally converted to a different format via ImageMagick.

```bash
# Save as-is
grab 'https://example.com/photo.webp'

# Convert format on download
grab 'https://example.com/photo.webp' --convert jpg
grab 'https://example.com/anim.gif'   --convert png

# Local files: same flag works
grab image photo.webp --convert jpg
grab image photo.png  --resize 1920x1080
grab image photo.jpg  --preset discord     # squeeze under 10 MB
```

Detection works either by file extension in the URL path or by the `image/*` Content-Type returned from a HEAD request. URLs that resolve to HTML (such as a Shopify product page) still classify as articles; you need the underlying image CDN URL for direct conversion.

### Article preservation

When grab detects an article URL, it can also push the page to [archive.today](https://archive.ph) and capture a PDF snapshot via headless Chromium. Both are off by default and fail soft (a missing browser or rate-limit will warn but not stop the run).

```bash
# Per-run flags
grab "https://example.com/post" --archive --pdf

# Or turn them on globally via config
grab config set archive_articles true
grab config set pdf_articles true

# Standalone use
grab archive submit "https://example.com/post"
grab archive pdf "https://example.com/post" -o snapshot.pdf
```

The PDF backend uses any installed Chromium-family browser (`chromium`, `google-chrome`, `brave-browser`, etc.). If you also pass `--vault`, the resulting Obsidian note picks up `archive` and `pdf` fields in its YAML frontmatter and adds the links to the source callout.

### Transcribe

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

### Summarize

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

### Full pipeline

Download + transcribe + summarize in one command:

```bash
# Download and transcribe
grab "https://youtube.com/watch?v=xyz" --transcribe

# Download, transcribe, and summarize (--summarize implies --transcribe)
grab "https://youtube.com/watch?v=xyz" --summarize

# Full pipeline with Obsidian integration (--vault implies --summarize --transcribe)
grab "https://youtube.com/watch?v=xyz" --vault
```

### Obsidian integration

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

#### Descriptive titles for videos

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

## Config

All settings with their defaults:

```bash
grab config show                          # show all current settings
```

### Download settings

```bash
grab config set output_dir ~/Pictures/content       # default save directory
grab config set organize_by_type true                # subfolder per content type (default)
grab config set cobalt_api https://your-instance     # cobalt API URL
grab config set default_preset discord               # always compress for a preset
grab config set default_quality 1080                 # video quality
grab config set filename_template "{source}_{title}" # naming pattern
grab config set cookies_from_browser ""              # browser for cookies
```

#### Output layout

With `organize_by_type = true` (the default), `output_dir` is split by content kind:

```
~/Pictures/content/
  videos/        yt, ig reels, tt, x clips
  images/        direct image URLs
  articles/      text + summary
  documents/     PDFs
  podcasts/      audio + transcripts
  stories/
    ig_someuser_20260531_120015/    one folder per stories/highlights download
      001_xxx.mp4
      002_xxx.jpg
```

Set `organize_by_type = false` to keep everything flat. Passing `-d/--dir` on a single run always overrides the typed routing.

### Transcription settings

```bash
grab config set transcribe_backend faster-whisper    # STT backend (faster-whisper/whisper.cpp/whisper/mlx-whisper)
grab config set transcribe_model base                # whisper model (base/small/medium/large-v3-turbo/large-v3)
grab config set transcribe_language ""               # auto-detect, or set "en", "ja", etc.
```

### Summarization settings

```bash
grab config set summarize_backend ollama             # LLM backend
grab config set summarize_model qwen3.8:27b          # Ollama model name
grab config set summarize_prompt ""                  # custom prompt ({text} required, {context} optional)
grab config set summarize_num_ctx 32768              # Ollama context window; grows if the input needs more
grab config set summarize_api_base http://localhost:8080/v1  # for openai-compatible
grab config set summarize_api_key ""                 # for openai-compatible
```

### Tagging settings

```bash
grab config set auto_tags true                       # ask for topic tags
grab config set auto_tags_taxonomy "security, ai"    # restrict tags to this list
grab config set tags_backend llm                     # llm (Tags: line) or decision (Jev/Kev API)
grab config set tags_api_base http://localhost:11434 # decision model endpoint (Ollama)
grab config set tags_model kev:9b-q8_0               # decision model name
grab config set tags_api_key ""                      # bearer token (Jev cloud)
grab config set tags_threshold 0.5                   # min per-tag probability
```

### Obsidian settings

```bash
grab config set obsidian_vault ~/obsidian-git-sync   # vault path
grab config set obsidian_folder reference/videos     # subfolder for notes
```

### Article preservation settings

```bash
grab config set archive_articles true                # auto-submit articles to archive.today
grab config set pdf_articles true                    # auto-save PDF snapshot of articles
grab config set post_theme dark                      # look of the pictures of X posts: light, dark, omarchy
```

Settings file: `~/.config/grab/config.toml`

## Profiles

Bundle common flag combinations into named profiles in your config file, then apply with `--profile NAME`.

```toml
# ~/.config/grab/config.toml

[profiles.research]
vault = true
archive = true
pdf = true

[profiles.discord]
preset = "discord"

[profiles.podcast]
vault = true
summarize = true
language = "en"
```

```bash
grab <url> --profile research      # vault + archive + pdf
grab <url> --profile discord       # compress to 10 MB
grab <url> --profile podcast --no-archive   # explicit flags always win
```

Profile values are additive: they fill in for flags you did not pass on the command line. Anything you pass explicitly (including `--no-archive`, `--no-pdf`, etc.) overrides the profile.

Valid profile keys mirror the long flag names (with `-` or `_`): `vault`, `archive`, `pdf`, `summarize`, `transcribe`, `preset`, `quality`, `convert`, `audio_only`, `no_compress`, `gif`, `gif_fps`, `gif_width`, `clip`, `captions`, `keep`, `json`, `language`, `transcribe_backend`, `transcribe_model`, `summarize_backend`, `summarize_model`.

## Shell completion

grab supports tab completion via [argcomplete](https://github.com/kislyuk/argcomplete) (optional dep). Install and activate:

```bash
uv pip install -e ".[completion]"

# Per-user global activation (one-time setup)
activate-global-python-argcomplete --user

# Or, eval into one shell session at a time
eval "$(register-python-argcomplete grab)"
```

After that, `grab --<TAB>` lists every flag, `grab archive <TAB>` shows subcommands, `grab <url> --convert <TAB>` offers `jpg/jpeg/png/webp`, `grab <url> -p <TAB>` completes preset names, and so on.

## Colored output

Saved paths and Obsidian notes are written as links in a terminal. How to follow
one depends on the terminal: usually ctrl+click, in foot `ctrl+shift+o` and then
the letter shown. Links are left out over SSH, where they would point at the
wrong machine, and when output is piped. `GRAB_LINKS=1` or `0` decides it by hand.

grab emits ANSI color codes on stderr when it detects a terminal. Action lines (ending in `...`) are cyan, warnings are yellow, errors are red, and successful results (saved/downloaded/archived/extracted/summary) are green. Streaming progress is dim grey.

Color is disabled automatically when stderr is piped to a file or another process. To override:

```bash
grab <url> --no-color           # disable for one run
NO_COLOR=1 grab <url>           # disable globally (https://no-color.org)
FORCE_COLOR=1 grab <url> | tee  # force-enable when piping
```

## Presets

Compress to a site's upload limit with `-p/--preset`. Run `grab presets` to list them in the terminal.

| Preset | Size |
|---|---|
| `discord` | 10 MB |
| `discord-nitro` | 50 MB |
| `telegram` | 50 MB |
| `email` | 25 MB |
| `twitter` | 512 MB |

Custom sizes work anywhere a preset name does. A bare number means megabytes; KB/MB/GB units and decimals are accepted:

```bash
grab <url> -p discord      # 10 MB target
grab <url> -p 8            # 8 MB
grab <url> -p 25MB         # units are case-insensitive (25mb, 25M, ...)
grab <url> -p 500KB
grab <url> -p 1.5GB
```

When the target is too small for a watchable video, resolution and audio bitrate are lowered first; if that is still not enough, grab warns and keeps the audio only.

Typos are caught before the download starts, with a did-you-mean suggestion (`-p discrod` suggests `discord`). If a saved file comes out over 10 MB and no preset was in play, grab prints a one-line tip about `-p` so the flag is discoverable when it matters.

## Modules

Each module works standalone:

```bash
python -m grab.download <url>                    # download → JSON
python -m grab.probe video.mp4                   # file metadata → JSON
python -m grab.compress file.mp4 --preset discord  # compress video
python -m grab.image photo.jpg --max-bytes 1048576 # optimize image
python -m grab.image photo.webp --convert jpg     # convert format
python -m grab.image https://x.com/img.webp -d .  # download an image URL
python -m grab.gif video.mp4 --fps 15 --width 480  # video → GIF
python -m grab.transcribe video.mp4              # speech → text
python -m grab.summarize transcript.srt          # text → summary
python -m grab.obsidian summary.md --vault ~/vault  # summary → Obsidian note
python -m grab.naming <url>                      # generate clean filename
python -m grab.presets                           # list all presets
python -m grab.cobalt status                     # cobalt container status
python -m grab.archive submit <url>              # push to archive.today
python -m grab.archive pdf <url> -o file.pdf     # capture PDF via headless Chromium
python -m grab.config show                       # show config
```

## Cobalt integration

grab automatically spins up a [cobalt](https://github.com/imputnet/cobalt) Docker container when downloading from platforms where yt-dlp needs authentication (Instagram, Twitter/X, TikTok, etc.). The container stops automatically when grab exits, unless it was already running (for example from `grab cobalt start`). It only listens on localhost, since it holds your logged-in sessions.

```bash
# First time: pull the cobalt image
grab cobalt pull

# That's it — grab handles the rest automatically.
# When you run:
grab "https://www.instagram.com/reel/abc123"
# grab will: start cobalt → download → stop cobalt
```

### Instagram stories and highlights

Stories and highlights bypass cobalt (which has no reliable support for them) and use yt-dlp directly. Both require a logged-in Instagram session:

```bash
grab "https://www.instagram.com/stories/someuser/"            # all active stories
grab "https://www.instagram.com/stories/someuser/123456789/"  # a single story
grab "https://www.instagram.com/stories/highlights/12345/"    # all items in a highlight
```

Cookie source is auto-resolved in this order:

1. `~/.config/grab/cookies.json` if it has an `instagram` entry (preferred — same cookies cobalt uses, no keyring access required).
2. `cookies_from_browser` as a fallback (`grab config set cookies_from_browser chrome|brave|firefox|zen|...`).

Each URL resolves to a gallery (multiple files), so output is a JSON array and standard compression/preset flags apply to every item.

**Photos in stories require gallery-dl.** yt-dlp downloads videos reliably but drops photo-only items (its format selector doesn't match images). Install the `[stories]` extra to enable a supplemental gallery-dl pass that fills them in:

```bash
uv pip install -e ".[stories]"
```

Without gallery-dl, story/highlight downloads will skip photos and log a hint.

### Platform cookies

Instagram, Twitter, and Reddit require cookies even through cobalt. Create `~/.config/grab/cookies.json`:

```json
{
    "instagram": ["mid=...; ig_did=...; csrftoken=...; ds_user_id=...; sessionid=..."],
    "twitter": ["auth_token=...; ct0=..."],
    "reddit": ["client_id=...; client_secret=...; refresh_token=..."]
}
```

The cookies file is automatically mounted into the cobalt container when it starts.

### Manual control

```bash
grab cobalt status    # check if container is running
grab cobalt start     # start manually (stays running)
grab cobalt stop      # stop and remove container
grab cobalt pull      # pull/update cobalt image
```

If you prefer a persistent cobalt instance, set the URL directly:

```bash
grab config set cobalt_api http://localhost:9000
```

When `cobalt_api` is set, grab uses that URL directly and skips auto container management.

## Dependencies

- **Python 3.11+**
- **ffmpeg/ffprobe** — video compression and probing
- **ImageMagick** — image processing
- **Docker** — (optional) for auto cobalt container management

Installed automatically as Python dependencies:

- **yt-dlp** — media downloading (bundled so it stays current; an outdated system yt-dlp gets blocked by site WAFs)
- **httpx** — HTTP client (for cobalt API)

This project is not affiliated with cobalt.

## License

MIT

## Tests

```bash
uv run python -m unittest discover -s tests    # offline; needs ffmpeg and ImageMagick
```
