<div align="center">

# grab

**Download, clip, compress and turn videos into notes, from your terminal.**

[![tests](https://github.com/TzZek/grab/actions/workflows/tests.yml/badge.svg)](https://github.com/TzZek/grab/actions/workflows/tests.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
[![MIT license](https://img.shields.io/badge/license-MIT-green)](LICENSE)

[Install](#install) · [Use](#use) · [Supported sites](#supported-sites) · [Docs](#learn-more)

<img src="docs/images/clip.gif" width="860" alt="grab in a terminal: a video link is pasted, its title and chapters appear, a chapter is picked and played, and it is saved with captions at a size that fits Discord">

</div>

- **Download** from YouTube, X, Instagram, TikTok, Reddit, Twitch and [19 more](#supported-sites)
- **Fit a limit**: `-p discord` compresses videos, GIFs and images to under 10 MB
- **Clip** a part of a video, with captions burned in or as a GIF
- **Save X posts** as a picture, or as a GIF with the video playing
- **Transcribe, summarize and tag** with models on your own computer, straight into Obsidian

## What it can do

### Clip a video, with captions

```bash
grab clip "https://youtube.com/watch?v=xyz" 0:24-0:44 --captions -p discord
```

The speech is transcribed on your computer and burned into the picture. `-p discord`
keeps the file under 10 MB. [More about clips](docs/downloading.md#clips-and-captions)

<img src="docs/images/captions.gif" width="600" alt="The finished clip: a drawn train crosses a bridge at sunrise, with the spoken words as captions">

### Save a post, with its video playing

```bash
grab "https://x.com/name/status/123" --post-gif --post-theme dark
```

<img src="docs/images/saved-post.gif" width="480" alt="A saved X post in dark mode as a GIF, with the video inside it playing">

See the picture before you save it, and where shortened links really go without opening
them. [More about posts](docs/posts.md)

<details>
<summary><b>Watch it in the UI</b></summary>
<br>
<img src="docs/images/post.gif" width="860" alt="grab in a terminal: a link to an X post is pasted, the picture of the post is previewed in light, dark and themed colors, then saved as a picture and a GIF">
</details>

Pictures come in light, dark, or the colors of your current
[Omarchy](https://omarchy.org) theme:

<img src="docs/images/themes.png" width="860" alt="The same post in six looks: Light, Dark, Tokyo Night, Gruvbox, Rose Pine and Everforest">

### Turn a video into notes

```bash
grab "https://youtube.com/watch?v=xyz" --vault
```

A summary with tags and a transcript whose times link back to the video, as two linked
notes in Obsidian. Whisper and Ollama do the work on your computer.
[More about notes](docs/notes.md)

<img src="docs/images/note.png" width="860" alt="Obsidian with two notes made by grab: on the left the summary with tags and key ideas, on the right the transcript with a link for each time">

<sub>The post, the video and the accounts shown here were made up for these pictures.</sub>

## Install

You need Python 3.11 or later, [uv](https://docs.astral.sh/uv/), ffmpeg and ImageMagick.
Docker is used for Instagram, X and TikTok, and a Chromium-family browser for pictures
of X posts.

```bash
git clone https://github.com/TzZek/grab.git
cd grab
uv venv && source .venv/bin/activate
uv pip install -e .
grab doctor        # says what is still missing
```

For the whole pipeline with local models and Obsidian, follow
[Setting up another machine](docs/new-machine.md).

## Use

Run `grab` on its own for a form that reads the link from your clipboard, shows a
preview, and offers only what fits that link. [More about the UI](docs/ui.md)

Or from the command line:

```bash
grab "https://youtube.com/watch?v=xyz"                 # download
grab "https://youtube.com/watch?v=xyz" -p discord      # at most 10 MB
grab "https://youtube.com/watch?v=xyz" -a              # only the audio
grab "https://youtube.com/watch?v=xyz" --vault         # transcript and summary as Obsidian notes
grab clip "https://youtube.com/watch?v=xyz" 12:30-13:45 --captions
grab "https://x.com/name/status/123" --gif             # the video as a GIF
grab "https://x.com/name/status/123" --post            # a picture of the post
grab "https://example.com/photo.webp" --convert jpg
grab --batch urls.txt
```

`grab --help` lists every option. Running the same command again reuses what is
already there; `--again` starts over.

## Supported sites

**Video and social**

![YouTube](https://img.shields.io/badge/YouTube-FF0000?style=flat-square&logo=youtube&logoColor=white)
![X](https://img.shields.io/badge/X-000000?style=flat-square&logo=x&logoColor=white)
![Instagram](https://img.shields.io/badge/Instagram-E4405F?style=flat-square&logo=instagram&logoColor=white)
![TikTok](https://img.shields.io/badge/TikTok-000000?style=flat-square&logo=tiktok&logoColor=white)
![Facebook](https://img.shields.io/badge/Facebook-0866FF?style=flat-square&logo=facebook&logoColor=white)
![Reddit](https://img.shields.io/badge/Reddit-FF4500?style=flat-square&logo=reddit&logoColor=white)
![Bluesky](https://img.shields.io/badge/Bluesky-0285FF?style=flat-square&logo=bluesky&logoColor=white)
![Snapchat](https://img.shields.io/badge/Snapchat-FFFC00?style=flat-square&logo=snapchat&logoColor=black)
![Pinterest](https://img.shields.io/badge/Pinterest-BD081C?style=flat-square&logo=pinterest&logoColor=white)
![Tumblr](https://img.shields.io/badge/Tumblr-36465D?style=flat-square&logo=tumblr&logoColor=white)
![VK](https://img.shields.io/badge/VK-0077FF?style=flat-square&logo=vk&logoColor=white)
![OK.ru](https://img.shields.io/badge/OK.ru-EE8208?style=flat-square&logo=odnoklassniki&logoColor=white)
![Xiaohongshu](https://img.shields.io/badge/Xiaohongshu-FF2442?style=flat-square&logo=xiaohongshu&logoColor=white)

**Streaming**

![Twitch](https://img.shields.io/badge/Twitch-9146FF?style=flat-square&logo=twitch&logoColor=white)
![Kick](https://img.shields.io/badge/Kick-2b2b2b?style=flat-square&logo=kick&logoColor=white)
![Vimeo](https://img.shields.io/badge/Vimeo-1AB7EA?style=flat-square&logo=vimeo&logoColor=white)
![Dailymotion](https://img.shields.io/badge/Dailymotion-0A0A0A?style=flat-square&logo=dailymotion&logoColor=white)
![Rumble](https://img.shields.io/badge/Rumble-85C742?style=flat-square&logo=rumble&logoColor=white)
![Bilibili](https://img.shields.io/badge/Bilibili-00A1D6?style=flat-square&logo=bilibili&logoColor=white)
![Rutube](https://img.shields.io/badge/Rutube-100943?style=flat-square)
![Streamable](https://img.shields.io/badge/Streamable-0F90FA?style=flat-square)
![Loom](https://img.shields.io/badge/Loom-625DF5?style=flat-square&logo=loom&logoColor=white)
![Newgrounds](https://img.shields.io/badge/Newgrounds-D98200?style=flat-square&logo=newgrounds&logoColor=white)

**Music**

![SoundCloud](https://img.shields.io/badge/SoundCloud-FF5500?style=flat-square&logo=soundcloud&logoColor=white)
![Bandcamp](https://img.shields.io/badge/Bandcamp-408294?style=flat-square&logo=bandcamp&logoColor=white)

Podcast feeds, web articles, PDFs, and direct links to images, video or audio work too.
Some sites only show posts to people who are [logged in](docs/cobalt.md#logins).

## Learn more

| | |
|---|---|
| [The interactive UI](docs/ui.md) | keys, preview, queue, playlists |
| [Downloading](docs/downloading.md) | quality, playlists, clips, size limits, images, articles, supported sites |
| [Posts on X](docs/posts.md) | pictures and GIFs of posts, themes, full links |
| [Transcripts, summaries and notes](docs/notes.md) | choosing models, topic tags, Obsidian |
| [Logins, cobalt and Instagram stories](docs/cobalt.md) | content that needs an account |
| [Settings](docs/config.md) | every setting, profiles, shell completion, use from scripts |
| [Setting up another machine](docs/new-machine.md) | the full local setup, step by step |

## Tests

```bash
uv run python -m unittest discover -s tests    # offline
```

## Credits

grab puts a form and a workflow around other people's work. Most of all:

- [cobalt](https://github.com/imputnet/cobalt) by imput (AGPL-3.0) downloads from Instagram,
  X, TikTok, Facebook, Pinterest, Snapchat and Xiaohongshu. grab runs its official,
  unmodified Docker image on your own computer and contains none of its code. If it is
  useful to you, [cobalt.tools](https://cobalt.tools) is worth a visit.
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense) downloads from everywhere else
- [FFmpeg](https://ffmpeg.org) and [ImageMagick](https://imagemagick.org) cut, convert and compress
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) and
  [whisper.cpp](https://github.com/ggml-org/whisper.cpp) (MIT) transcribe
- [Ollama](https://github.com/ollama/ollama) (MIT) runs the models for summaries, and
  [Kev](https://github.com/jaredpalmer/kev) (Apache-2.0) picks the tags
- [Textual](https://github.com/Textualize/textual) (MIT) draws the UI,
  [trafilatura](https://github.com/adbar/trafilatura) (Apache-2.0) reads articles, and
  [PyMuPDF](https://github.com/pymupdf/PyMuPDF) (AGPL-3.0) reads PDFs

None of these projects, nor the sites above, are affiliated with grab or endorse it.
You are responsible for what you download and how you use it: respect creators, copyright
and each site's terms.

## License

grab's own code is [MIT](LICENSE). The projects above keep their own licenses.
