<h1 align="center">
<img src="docs/images/hero.png" width="860" alt="grab: turn a link into the file you need. Type grab, a link, and what you want: -p discord for a video small enough to send, --clip for just the best part with captions, --post for a post as a picture, or --vault for notes that sum up what was said.">
</h1>

**grab is a free command-line program for Linux. It downloads from YouTube, X, Instagram, TikTok and
over 1,000 more sites, and gets the file ready to use.** Everything runs on your own computer: no sign-up, no API
key, no tracking.

Already use yt-dlp? grab downloads with it too, then does the next step for you: shrink, cut,
caption, or write it up.

**[What it can do](#what-it-can-do)** · **[Install](#install)** · **[Sites](#works-with-over-1000-sites)** · **[Docs](#docs)**

[![tests](https://github.com/TzZek/grab/actions/workflows/tests.yml/badge.svg)](https://github.com/TzZek/grab/actions/workflows/tests.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
[![MIT license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

## What it can do

Every command has the same shape: **`grab`, then your link, then what you want.**
With only a link, it saves the video in `~/Pictures/content/videos`.

```bash
grab "LINK"
```

### Video, small enough to send

<img align="right" src="docs/images/shrink.png" width="400" alt="A video of 46.9 MB is too big for Discord. After grab it is 8.8 MB and fits.">

Without Nitro, Discord takes files up to 10 MB. grab shrinks the video until it fits.

```bash
grab "LINK" -p discord
```

Other sizes: `-p telegram`, `-p email`, `-p 25MB`

<br clear="right">

### Clip, with captions

<img align="right" src="docs/images/captions.gif" width="400" alt="A drawn train crosses a bridge at sunrise, with the spoken words as captions">

Give a start and an end. grab listens to the speech, in many languages, and writes the captions
into the video.

```bash
grab "LINK" --clip 0:24-0:44 --captions
```

Nothing to set up. The first time, it downloads a small speech model (150 MB).

<br clear="right">

### Post, as a picture

<img align="right" src="docs/images/saved-post.gif" width="340" alt="A saved X post in dark mode, with the video inside it playing">

Keep a post from X as an image you can send to anyone, or as a GIF with its video playing.

```bash
grab "LINK" --post-gif
```

Only the picture: `--post`

Dark, as shown here: add `--post-theme dark`

Just the words and the photo: add `--hide-name --hide-stats`

Needs Chromium, Chrome or Brave. [More about posts](docs/posts.md)

<br clear="right">

### Notes, written for you

<img align="right" src="docs/images/summary.png" width="400" alt="A note in Obsidian with the source of the video, a short summary and its key ideas">

Skip the hour-long talk and read what was said: a summary, and the full transcript with times.

```bash
grab "LINK" --vault
```

This saves them in [Obsidian](https://obsidian.md), a free notes app. For plain text files, use
`--summarize` instead.

Needs [Ollama](https://ollama.com) and a [one-time setup](docs/notes.md).

<br clear="right">

### All together

Add as many as you like. This is a captioned clip that fits on Discord:

```bash
grab "LINK" --clip 0:24-0:44 --captions -p discord
```

There is more: `--vertical` makes it fit Shorts, TikTok and Reels, `-a` keeps only the sound,
`--gif` makes a GIF, and `-q max` gets the best quality.
[See everything](docs/downloading.md)

## Or fill in a form

Rather not type options? Copy a link and run `grab` alone. It shows the video, and you pick what you want.

<img src="docs/images/clip.gif" width="860" alt="The form in a terminal: a link is pasted, a chapter is picked and played, captions and the Discord size are chosen, and the clip is saved">

## Install

Made and tested on Linux. macOS and Windows are untested.

**1. Get** git, [ffmpeg](https://ffmpeg.org/download.html),
[uv](https://docs.astral.sh/uv/getting-started/installation/) and [Deno](https://deno.com)
(YouTube needs it). On Arch Linux:

```bash
sudo pacman -S git ffmpeg uv deno
```

On Ubuntu and Debian, `sudo apt install git ffmpeg`, then follow the links for uv and Deno.

**2. Install grab**, and make the command work in every folder:

```bash
git clone https://github.com/TzZek/grab.git
cd grab
uv sync --locked
mkdir -p ~/.local/bin
ln -s "$PWD/.venv/bin/grab" ~/.local/bin/grab
```

**3. Check** that it works:

```bash
grab doctor
```

"Command not found"? Run `uv tool update-shell` and open a new terminal.

**Only if you need it:** Docker for Instagram and X posts with photos. Chromium, Chrome or Brave for pictures
of posts. Ollama for notes. Until you add them, `grab doctor` shows a warning, and everything else works.

[How to update](docs/new-machine.md#updating)

## Works with over 1,000 sites

<img src="docs/images/sites.png" width="860" alt="YouTube, X, Instagram, TikTok, Reddit, Facebook, Twitch, Bluesky, Pinterest, Snapchat, SoundCloud, Bandcamp, Vimeo, Kick, Tumblr, Dailymotion, Rumble, Bilibili, Loom, VK, OK.ru, Xiaohongshu, Newgrounds, Rutube and Streamable">

These are the main ones. For the rest, just try the link: grab gets the video or photos if it can, and
the text if the page is an article. Podcasts, PDFs and direct links to files work too.

For posts with photos on Instagram and X, grab starts a second downloader, [cobalt](docs/cobalt.md),
in Docker on your own computer. For posts that only open when you are logged in,
[grab can use your browser's login](docs/cobalt.md#logins).

## Docs

- **[Downloading](docs/downloading.md)**: quality, size limits, clips, images, articles
- **[The form](docs/ui.md)**: keys, preview, queue, playlists
- **[Posts on X](docs/posts.md)**: themes, GIFs, full links
- **[Notes](docs/notes.md)**: transcripts, who said what, summaries, tags, Obsidian
- **[Logins](docs/cobalt.md)**: content that needs an account
- **[Settings](docs/config.md)**: folders, defaults, profiles, scripts
- **[Full setup](docs/new-machine.md)**: every step on a new computer, and updating safely

## Credits

Built on [cobalt](https://github.com/imputnet/cobalt), [yt-dlp](https://github.com/yt-dlp/yt-dlp),
[FFmpeg](https://ffmpeg.org), [Whisper](https://github.com/openai/whisper),
[Ollama](https://github.com/ollama/ollama) and [more](docs/credits.md). grab is not affiliated
with them or with the sites above. Respect creators, copyright and each site's terms.

grab's own code is [MIT](LICENSE). The post, video and accounts in the pictures are made up.
