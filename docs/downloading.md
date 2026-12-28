# Downloading

Videos, clips, images and articles, and how to make them fit a size limit.

## Download & compress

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

## Size limits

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

## Clips and captions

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
- `--vertical` makes the video 1080x1920 for Shorts, TikTok and Reels, with a blurred
  copy of itself as the background. `--vertical-crop` fills the height and cuts off the
  sides instead. Both also work without `--clip`, and on files you already have.
- `--captions` transcribes the speech with your configured backend and burns it
  into the picture. It also works without `--clip`, on the whole video.
- Clips of local files are saved next to the original, which is never changed.
- A clip saved with `--vault` gets its own note, whose source link opens the
  video at the start of the clip on YouTube and Twitch.
- Clips need a post with a single video; podcasts, stories, and carousels are not
  supported.

## Supported platforms

URLs from these platforms route straight to the media pipeline (cobalt for posts that can have photos, yt-dlp otherwise):

YouTube, Instagram, Twitter/X, TikTok, Facebook (incl. `fb.watch`), Reddit (incl. `redd.it`), Pinterest, Snapchat, Tumblr, Bluesky, Twitch, Kick, Vimeo, Dailymotion, Rumble, Streamable, Loom, Bilibili, VK, OK.ru, Rutube, Newgrounds, Xiaohongshu, SoundCloud, Bandcamp.

Any other link is looked at first. Files are recognized by their type (image, PDF, video, podcast feed). For web pages, grab decides like this:

1. A page that says it is a video is downloaded as one.
2. A page that says it is an article, or has the address of a news story, is saved as text.
3. Otherwise it is downloaded if [yt-dlp](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md) (over 1,000 sites) or [gallery-dl](https://github.com/mikf/gallery-dl/blob/master/docs/supportedsites.md) (photos and artwork) knows the site, and saved as text if not.

If that guess is wrong, say what you want:

```bash
grab "https://news.site/story" --video   # the video in an article
grab article "https://site/page"         # the text, whatever else is there
```

### Twitch and Kick VODs

Finished broadcasts download like any other video: pass the VOD link (`twitch.tv/videos/<id>`, `kick.com/<channel>/videos/<uuid>`) or a clip link. Kick sits behind Cloudflare bot protection, so grab installs yt-dlp's `curl-cffi` extra and impersonates a browser for `kick.com` URLs. Bare channel URLs (`twitch.tv/<channel>`, `kick.com/<channel>`) point at the live stream, not a VOD, and are rejected with a hint. Sub-only VODs use the same cookie plumbing as other platforms: `grab cobalt cookies <browser>` picks up your Twitch and Kick sessions.

VODs are long; `grab <vod> -a` downloads the audio-only stream (Twitch exposes one directly) instead of pulling hours of video, which pairs well with `--transcribe`/`--summarize`.

## Images vs videos vs GIFs

grab types every downloaded file and reports it as `media_type` in the JSON output:

- **`image`**: static files (jpg, png, single-frame gif, webp, ...). Resized and converted with ImageMagick.
- **`gif`**: animated images (multi-frame gif, animated webp/apng). Animated GIFs are compressed with ffmpeg palette generation and stay GIFs; presets never silently turn them into webp or mp4.
- **`video`**: anything with a real video stream. Compressed with two-pass x264.
- **`audio`**: audio-only files, including mp3s with embedded cover art.

Twitter/X serves its "GIFs" as looping mp4s; cobalt converts them back to real `.gif` files on download. Gallery and carousel posts can mix photos, videos, and gifs; each item is typed and processed independently.

## Direct images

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

## Article preservation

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
