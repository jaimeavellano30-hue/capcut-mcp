# capcut-mcp

A personal MCP server that lets **Claude Code** build and edit **CapCut desktop** projects.

CapCut has no public API, so this server works on CapCut's own project files ("drafts") in
your drafts folder. Claude describes a timeline (clips, music, titles, subtitles,
transitions, effects, filters, keyframes), the server writes it as a CapCut draft, and you open
that draft in CapCut to tweak and export. Claude can also **see its own edit**: the
server renders preview frames of a draft, checks them for common mistakes, and Claude fixes
what it finds before handing over. It is built on [pyCapCut](https://github.com/GuanYixuan/pyCapCut).

## What it can and can't do

| Can | Can't |
|---|---|
| Create drafts with any number of video, audio, text, subtitle (SRT), effect, filter and sticker tracks | Control the running CapCut window, or export the video for you (export in CapCut) |
| Trim, speed, volume, fades, position/scale/rotation/opacity, keyframes, masks, blend modes, chroma key, blurred backgrounds | Read or edit drafts that CapCut has **encrypted** (some recent versions do this) |
| Transitions, intro/outro/combo animations, text animations, fonts, filters, 1,800+ built-in effects | Move existing clips around inside a draft you made in CapCut (it can rebuild its own drafts instead) |
| Rebuild its own drafts from a saved spec, so you can iterate ("make the intro faster") | Use AI features such as auto-captions, voice changers or templates from CapCut's online library |
| Edit drafts you made in CapCut: replace text, swap media, add tracks on top | |
| Preview any readable draft as labeled frames and a rough MP4, and flag black gaps, text off screen, overlapping text and missing media | Draw CapCut's own effects, filters, transitions, animations, masks or stickers in previews (they're listed instead) |

pyCapCut checks its draft format against CapCut for **Windows** (versions 8.2 to 9.5). CapCut for
macOS should work too, but it hasn't been checked; the server writes both of the file names
CapCut uses (`draft_content.json` and `draft_info.json`) on a Mac.

## Install

You need Python 3.10 or newer and CapCut desktop. The simplest route uses
[uv](https://docs.astral.sh/uv/getting-started/installation/).

**With uv**, straight from GitHub:

```bash
uv tool install git+https://github.com/jaimeavellano30-hue/capcut-mcp
```

This puts a `capcut-mcp` command on your PATH. To update to the latest version later, add
`--reinstall`. If you have cloned the repository, run `uv tool install .` inside it instead.

**With plain pip** (Windows), after cloning the repository:

```bash
git clone https://github.com/jaimeavellano30-hue/capcut-mcp
```

```bash
cd capcut-mcp
```

```bash
python -m venv .venv
```

```bash
.venv\Scripts\pip install .
```

The command is then `.venv\Scripts\capcut-mcp.exe` inside this folder. On macOS, use
`.venv/bin/pip` and `.venv/bin/capcut-mcp`.

## Add it to Claude Code

```bash
claude mcp add capcut --scope user -- capcut-mcp
```

`--scope user` makes it available in all your projects. If you installed with pip, give the full
path instead of `capcut-mcp`, for example:

```bash
claude mcp add capcut --scope user -- "C:\Users\you\capcut-mcp\.venv\Scripts\capcut-mcp.exe"
```

The server finds CapCut's drafts folder at its default location:

- Windows: `%LOCALAPPDATA%\CapCut\User Data\Projects\com.lveditor.draft`
- macOS: `~/Movies/CapCut/User Data/Projects/com.lveditor.draft`

If you moved it (CapCut shows the location under **Settings → Drafts location**), say so when
you add the server:

```bash
claude mcp add capcut --scope user -e CAPCUT_DRAFTS_DIR="D:\CapCut Drafts" -- capcut-mcp
```

Check that it's connected with `claude mcp list`, or with `/mcp` inside Claude Code. Then try
"list my CapCut drafts".

## Things to ask Claude

- "Make a 9:16 CapCut draft called *Trip Reel* from the clips in `D:\Videos\Trip`, 3 seconds each, with a
  transition between them, `music.mp3` underneath at 40% volume fading out, and a title at the start."
- "Add the subtitles from `talk.srt` to *Trip Reel*, yellow and bold, near the bottom."
- "In *Trip Reel*, make the title bigger and slow every clip down to 0.8x."
- "Show me what's in my CapCut draft *Wedding*, then make a copy where the names in the
  closing text say *Sam & Alex*."
- "What glitch transitions are there?"
- "Preview *Trip Reel* and make me a rough cut I can watch on my phone."

## Tools

| Tool | What it does |
|---|---|
| `list_drafts` | Lists drafts, newest first, and shows the drafts folder |
| `probe_media` | Returns the length, size and audio track of each media file, for planning |
| `search_catalog` | Searches built-in transitions, animations, effects, filters, fonts, masks and blend modes |
| `build_draft` | Creates a draft from a timeline spec, or rebuilds one this server made (`overwrite`) |
| `get_draft_spec` | Returns the spec a draft was built from, so Claude can change it and rebuild |
| `inspect_draft` | Summarizes any draft: tracks, clips, text, media files, sticker and text-style IDs |
| `edit_draft` | Edits an existing draft: replaces text, swaps media, adds tracks; can save as a copy |
| `preview_draft` | Renders frames of a draft for Claude to look at, checks for problems, and optionally makes a rough MP4 |

Many effect names are the Chinese names CapCut uses internally. Claude searches by meaning or
browses a category with `search_catalog`. Masks and blend modes also accept English names
(`circle`, `heart`, `screen`, `multiply`, ...).

### The timeline spec

Times are in seconds. A clip with no `start` goes right after the previous clip on its track.
Video tracks stack in list order: the first is the main track, later ones are overlays.
Positions are in half-canvas units: `y: -0.8` sits near the bottom, `x: 1` is the right edge.

```json
{
  "width": 1080, "height": 1920,
  "tracks": [
    {"type": "video", "clips": [
      {"media": "D:/Videos/a.mp4", "duration": 3, "transition": {"name": "White Flash"}},
      {"media": "D:/Videos/b.mp4", "source_start": 2, "duration": 3, "speed": 0.8},
      {"media": "D:/Photos/end.jpg", "duration": 2, "background_fill": {"type": "blur"}}
    ]},
    {"type": "audio", "clips": [{"media": "D:/Music/song.mp3", "volume": 0.4, "fade_out": 2}]},
    {"type": "text", "clips": [
      {"text": "Summer 2026", "duration": 2.5, "size": 12, "bold": true, "color": "#FFD700",
       "border": {"color": "#000000"}}
    ]},
    {"type": "subtitles", "srt": "D:/Videos/talk.srt"}
  ]
}
```

The full schema, with a description on every field, is in `src/capcut_mcp/spec.py`, and Claude
sees it as part of the `build_draft` tool.

## Previews

After building or editing a draft, Claude calls `preview_draft` and looks at the result. The
tool returns one image with up to 24 labeled frames, picked across the timeline or at times
Claude chooses. Alongside it comes a list of what is on screen in each frame, and warnings
about:

- stretches with no video or image (black frames)
- text that runs past an edge of the frame
- text boxes that overlap each other
- media files that have been moved or deleted (drawn as red MISSING boxes)

With `video: true` it also renders a low-resolution MP4 with the mixed sound, so you can watch a
rough cut without opening CapCut. Previews are saved in `~/.capcut-mcp/previews/<draft name>/`
(set `CAPCUT_MCP_PREVIEW_DIR` to change that).

The preview reads the draft file itself, so it works on drafts this server built, drafts changed
with `edit_draft`, and unencrypted drafts you made in CapCut. It is an approximation:

- **Drawn:** clip timing, trimming and speed, position, scale, rotation, flips, opacity,
  keyframes for those, blurred or colored backgrounds, and text with its size, color, bold,
  underline, outline, shadow, background box, alignment and wrapping.
- **Approximate:** fonts are stand-ins (Arial or your system's CJK font), and text size follows
  CapCut's scale only roughly.
- **Not drawn:** CapCut effects, filters, transitions, animations, masks, chroma key, blend
  modes and stickers. The result lists each one with its clip and time, so you know what to
  check in CapCut.

ffmpeg comes bundled (through `imageio-ffmpeg`), so there's nothing extra to install. Set
`CAPCUT_MCP_FFMPEG` to use a different ffmpeg.

## Safety

- `build_draft` never replaces a draft that you made in CapCut. It rebuilds only drafts that it
  made itself, and only with `overwrite: true`.
- Before it rebuilds or edits a draft in place, it copies the old version to
  `~/.capcut-mcp/backups` and keeps the last 10 copies of each draft. Set `CAPCUT_MCP_BACKUP_DIR`
  to keep them somewhere else.
- `edit_draft` with `save_as` leaves the original draft untouched.
- A spec with an error fails before anything is written to disk.

Rebuilding a draft replaces any changes you made to it inside CapCut. To keep those changes,
use `edit_draft` instead.

## Troubleshooting

- **The new draft isn't in CapCut's project list.** Restart CapCut, or open and close any project
  to refresh the list.
- **Changes don't show up, or get undone.** Close the draft in CapCut before Claude rebuilds or edits it.
  If CapCut still has it open, CapCut can overwrite the files when it saves.
- **"xx failed to load" in CapCut.** CapCut downloads effects, transitions and fonts the first time
  you open a draft. Wait or reopen it. Resources marked `requires_capcut_pro` need a subscription.
- **"is not plain JSON".** Your CapCut version encrypted that draft, so it can't be read or edited.
  Drafts built by this server stay readable.
- **Clips snap to the start.** CapCut's main-track magnet closes gaps on the first video track. Put
  delayed clips on a second video track, or set `main_track_magnet: false`.
- **Media goes offline.** The draft points to your files where they are. If you move or rename
  them, CapCut can't find them.

## Development

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

The tests use ffmpeg to make sample media, build full drafts, check the JSON that CapCut will
read, and check preview pixels against solid-color media.

The server pins `pycapcut==0.0.4`, because pyCapCut 0.1.0 changes its track API.

## License

MIT. See [LICENSE](LICENSE). pyCapCut, which this server installs as a dependency, has its own license.
