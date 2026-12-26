# grab

Download videos, images, posts and articles, make them fit a size limit, and turn
what is said in them into searchable notes. Transcripts and summaries are made on
your own computer.

- **Download** from YouTube, X, Instagram, TikTok, Reddit, Twitch and [many more](docs/downloading.md#supported-platforms)
- **Fit a limit**: `-p discord` compresses videos, GIFs and images to under 10 MB
- **Clip** a part of a video, with captions burned in or as a GIF
- **Save X posts** as a picture, or as a GIF with the video playing
- **Transcribe, summarize and tag** with local models, straight into Obsidian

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

## License

MIT. Not affiliated with cobalt.
