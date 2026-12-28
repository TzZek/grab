# The interactive UI

`grab` without arguments, or `grab ui [url]`.

<img src="images/clip.gif" width="860" alt="The UI: a video link is pasted, a chapter is picked and played, and it is saved with captions">

It is a form instead of flags. It reads a URL from the clipboard, detects the content type, and shows
only the options that apply: size target, quality, clip times and vertical shape for videos, GIF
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

The UI only ever launches `grab <url> <flags>`; everything it does also works
from the command line.
