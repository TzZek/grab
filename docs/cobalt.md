# Logins, cobalt and Instagram stories

Instagram, X and TikTok downloads go through [cobalt](https://github.com/imputnet/cobalt), which grab runs in Docker.

## How it works

grab automatically spins up a [cobalt](https://github.com/imputnet/cobalt) Docker container when downloading from platforms where yt-dlp needs authentication (Instagram, Twitter/X, TikTok, etc.). The container stops automatically when grab exits, unless it was already running (for example from `grab cobalt start`). It only listens on localhost, since it holds your logged-in sessions.

```bash
# First time: pull the cobalt image
grab cobalt pull

# That's it, grab handles the rest automatically.
# When you run:
grab "https://www.instagram.com/reel/abc123"
# grab will: start cobalt → download → stop cobalt
```

cobalt is made by [imput](https://github.com/imputnet/cobalt) and licensed under
[AGPL-3.0](https://github.com/imputnet/cobalt/blob/main/api/LICENSE). grab uses its official
image as it is. Hosted instances such as `api.cobalt.tools` are
[not meant for other projects](https://github.com/imputnet/cobalt/blob/main/docs/api.md)
without permission, which is why grab starts your own. Only set `cobalt_api` to an instance
that is yours or whose owner agreed.

## Logins

Instagram, Twitter, and Reddit require cookies even through cobalt. Log in with your
browser and copy them from there:

```bash
grab cobalt cookies brave    # or chrome, chromium, vivaldi, firefox, zen
```

They are kept in `~/.config/grab/cookies.json`, which you can also write by hand:

```json
{
    "instagram": ["mid=...; ig_did=...; csrftoken=...; ds_user_id=...; sessionid=..."],
    "twitter": ["auth_token=...; ct0=..."],
    "reddit": ["client_id=...; client_secret=...; refresh_token=..."]
}
```

The cookies file is automatically mounted into the cobalt container when it starts.

## Instagram stories and highlights

Stories and highlights bypass cobalt (which has no reliable support for them) and use yt-dlp directly. Both require a logged-in Instagram session:

```bash
grab "https://www.instagram.com/stories/someuser/"            # all active stories
grab "https://www.instagram.com/stories/someuser/123456789/"  # a single story
grab "https://www.instagram.com/stories/highlights/12345/"    # all items in a highlight
```

Cookie source is auto-resolved in this order:

1. `~/.config/grab/cookies.json` if it has an `instagram` entry (preferred: same cookies cobalt uses, no keyring access required).
2. `cookies_from_browser` as a fallback (`grab config set cookies_from_browser chrome|brave|firefox|zen|...`).

Each URL resolves to a gallery (multiple files), so output is a JSON array and standard compression/preset flags apply to every item.

**Photos in stories require gallery-dl.** yt-dlp downloads videos reliably but drops photo-only items (its format selector doesn't match images). Install the `[stories]` extra to enable a supplemental gallery-dl pass that fills them in:

```bash
uv sync --locked --inexact --extra stories
```

Without gallery-dl, story/highlight downloads will skip photos and log a hint.

## Manual control

```bash
grab cobalt status    # check if container is running
grab cobalt start     # start manually (stays running)
grab cobalt stop      # stop and remove container
grab cobalt pull      # get the pinned cobalt image
```

If you prefer a persistent cobalt instance, set the URL directly:

```bash
grab config set cobalt_api http://localhost:9000
```

When `cobalt_api` is set, grab uses that URL directly and skips auto container management.
