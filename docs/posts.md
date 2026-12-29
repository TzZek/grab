# Posts on X

Save a post as a picture: name, text, photos or a still of the video, the quoted
post, date and numbers.

<img src="images/post.gif" width="860" alt="The UI: a post is previewed in light, dark and themed colors, then saved as a picture and a GIF">

```bash
grab "https://x.com/name/status/123" --post                 # picture of the post
grab "https://x.com/name/status/123" --post --full-links    # with links written out in full
grab "https://x.com/name/status/123" --post-gif             # also a GIF in which the video plays, 3 seconds
grab "https://x.com/name/status/123" --post-gif --post-gif-seconds 6
grab "https://x.com/name/status/123" --post-gif --clip 0:05-0:09   # that part of the video
grab "https://x.com/name/status/123" --post --post-media    # also the video or photos themselves
grab "https://x.com/name/status/123" --post --post-theme dark
grab "https://x.com/name/status/123" --post --post-theme omarchy   # colors of your current Omarchy theme
grab "https://x.com/name/status/123" --hide-name            # without the name, @name and profile picture
grab "https://x.com/name/status/123" --hide-stats           # without likes, reposts, views and date
grab "https://x.com/name/status/123" --hide-name --hide-stats      # only the words and the photo
grab post "https://x.com/name/status/123"                   # text and full links as JSON
```

<img src="images/clean-post.png" width="860" alt="The same post twice: complete, and with only its words and photo">

`--hide-name` also leaves out who is quoted, answered or reposted, the X logo, and the name in the
file name. A name inside the text stays, and so does the one in the file name of a video or photo that
`--post-media` saves.

<img src="images/themes.png" width="860" alt="The same post in six looks: Light, Dark, Tokyo Night, Gruvbox, Rose Pine and Everforest">

In the UI these are the "Post" rows, which appear for links to X posts. "Dark mode"
gives the picture and the GIF a dark look, and "Omarchy theme" the colors of the theme
your desktop has at that moment (only offered on [Omarchy](https://omarchy.org)). The
"Hide" row leaves out the name, or the likes, shares and date. The
preview follows along when you switch themes. Tick "preview" to see the picture first, exactly as it will be saved. It is redrawn when you
change the look, and a click opens it in full size. "Picture" has to be ticked to save it, which happens by
itself when you choose a look. Without it you get only the video or photos. To always start with the preview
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
