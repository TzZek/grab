# Settings

Kept in `~/.config/grab/config.toml`. [config.example.toml](../contrib/config.example.toml) is a complete example.

All settings with their defaults:

```bash
grab config show                          # show all current settings
```

## Download settings

```bash
grab config set output_dir ~/Pictures/content       # default save directory
grab config set organize_by_type true                # subfolder per content type (default)
grab config set cobalt_api https://your-instance     # cobalt API URL
grab config set default_preset discord               # always compress for a preset
grab config set default_quality 1080                 # video quality
grab config set filename_template "{source}_{title}" # naming pattern
grab config set cookies_from_browser ""              # browser for cookies
```

### Output layout

With `organize_by_type = true` (the default), `output_dir` is split by content kind:

```
~/Pictures/content/
  videos/        yt, ig reels, tt, x clips
  images/        photos: posts with nothing but photos, and direct image URLs
  articles/      text + summary
  documents/     PDFs
  podcasts/      audio + transcripts
  stories/
    ig_someuser_20260531_120015/    one folder per stories/highlights download
      001_xxx.mp4
      002_xxx.jpg
```

Set `organize_by_type = false` to keep everything flat. Passing `-d/--dir` on a single run always overrides the typed routing.

## Transcription settings

```bash
grab config set transcribe_backend faster-whisper    # STT backend (faster-whisper/whisper.cpp/whisper/mlx-whisper)
grab config set transcribe_model base                # whisper model (base/small/medium/large-v3-turbo/large-v3)
grab config set transcribe_language ""               # auto-detect, or set "en", "ja", etc.
grab config set speaker_names true                   # say who is speaking, if NeMo-Speech is installed
```

## Summarization settings

```bash
grab config set summarize_backend ollama             # LLM backend
grab config set summarize_model qwen3.8:27b          # Ollama model name
grab config set summarize_prompt ""                  # custom prompt ({text} required, {context} optional)
grab config set summarize_num_ctx 32768              # Ollama context window; grows if the input needs more
grab config set summarize_api_base http://localhost:8080/v1  # for openai-compatible
grab config set summarize_api_key ""                 # for openai-compatible
```

## Tagging settings

```bash
grab config set auto_tags true                       # ask for topic tags
grab config set auto_tags_taxonomy "security, ai"    # restrict tags to this list
grab config set tags_backend llm                     # llm (Tags: line) or decision (Jev/Kev API)
grab config set tags_api_base http://localhost:11434 # decision model endpoint (Ollama)
grab config set tags_model kev:9b-q8_0               # decision model name
grab config set tags_api_key ""                      # bearer token (Jev cloud)
grab config set tags_threshold 0.5                   # min per-tag probability
```

## Obsidian settings

```bash
grab config set obsidian_vault ~/obsidian-git-sync   # vault path
grab config set obsidian_folder reference/videos     # subfolder for notes
```

## Articles and posts

```bash
grab config set archive_articles true                # auto-submit articles to archive.today
grab config set pdf_articles true                    # auto-save PDF snapshot of articles
grab config set post_theme dark                      # look of the pictures of X posts: light, dark, omarchy
```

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

Valid profile keys mirror the long flag names (with `-` or `_`): `vault`, `archive`, `pdf`, `summarize`, `transcribe`, `preset`, `quality`, `convert`, `audio_only`, `no_compress`, `gif`, `gif_fps`, `gif_width`, `clip`, `captions`, `vertical`, `vertical_crop`, `keep`, `json`, `language`, `transcribe_backend`, `transcribe_model`, `summarize_backend`, `summarize_model`.

## Shell completion

grab supports tab completion via [argcomplete](https://github.com/kislyuk/argcomplete) (optional dep). Install and activate:

```bash
uv sync --locked --inexact --extra completion

# Per-user global activation (one-time setup)
activate-global-python-argcomplete --user

# Or, eval into one shell session at a time
eval "$(register-python-argcomplete grab)"
```

After that, `grab --<TAB>` lists every flag, `grab archive <TAB>` shows subcommands, `grab <url> --convert <TAB>` offers `jpg/jpeg/png/webp`, `grab <url> -p <TAB>` completes preset names, and so on.

## Colors and links in the terminal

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

## Using the modules on their own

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
