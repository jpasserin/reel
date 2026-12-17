# Reel

Turn a set of drawings into an Instagram reel, without video editing software.

Reel is a small app that runs on your PC: a Python program does the work and
you use it from a page in your browser. You add drawings, order and frame them,
set the rhythm, add a title card, an end card and one audio track, and it
renders a 1080×1920 MP4 ready to post.

Nothing leaves your computer: the page only talks to `127.0.0.1`.

## Install

You need three things on the PC:

- **Python 3.10+**
- **ffmpeg** on the PATH (`winget install Gyan.FFmpeg`, or `choco install ffmpeg`)
- the two Python packages: `pip install -r requirements.txt`

Then double-click **Reel.bat** (or run `python reel_server.py`). Your browser
opens on the editor. Close the console window to stop it.

Options: `--port 8765`, `--projects <folder>`, `--no-browser`.

## Projects

A project is a folder inside the projects folder (`Documents\Reel` by default,
or wherever `--projects` / the `REEL_PROJECTS` variable points):

```
Documents\Reel\
  My reel\
    project.json     order, timings, framing, cards, settings
    images\          the drawings you added
    audio\           the music you added
    removed\         images you deleted from the project (never erased)
```

In **Settings → Project** you can rename the project, open another one, start a
new one, and pick the **export folder**. The video is saved there as
`<project name>.mp4` (in the project folder when no export folder is set).

**Montage file** saves or loads everything except the images themselves
(order, beats, framing, cards, settings) as one JSON file. Loading one into a
project matches drawings by file name, so add the images first.

## Building a reel

- **Add images** with the button, or drop files on the page (JPG, PNG, GIF,
  WebP, BMP). An animated GIF plays as a short loop.
- Drawings are grouped **by month**, read from names like
  `Character_2026-03_A_01` (`_YYYY-MM`). Others go in an *Undated* group at the
  end. Drag a drawing to reorder it inside its month, or onto a drawing of
  another month to move it there; the *Month* field in the side panel moves it
  to any month (*Reset* puts it back). A moved drawing plays, and is labelled,
  with its new month; its file is not renamed.
- Click a drawing to **frame** it: drag to move, scroll to zoom. Space above and
  below a drawing is filled with the drawing's own background.
- Each drawing stays on screen for a **number of beats** of the music: − and +
  on the thumbnail, or the slider (1 to 8) and the box next to it in the side
  panel, where any value such as 1.5 can be typed. Keys **1** to **9** set it
  too. The reel's length is the sum of it all.
- Per drawing: a **slow zoom** — click the magnifier on the thumbnail to go
  round *zoom in → zoom out → off* — and a **crossfade or hard cut** into it
  (the round button between two drawings).
- **Duplicate** shows a drawing a second time with its own framing.
- The **×** takes a drawing out of the reel but keeps it in the project;
  *Delete from project* moves its file to `removed\`.

### Title card and end card

The first and last cards of the grid. Each has a heading, an Instagram handle,
a time on screen, and optionally:

- an **avatar**: any image of the project, shown in a circle, with its own zoom
- a **background image**: any image of the project, framed (drag and zoom),
  **blurred** and **darkened** so the text stays readable

When a card has both, *Dragging moves* chooses which one the pointer moves.
*Copy from the end card* / *Copy from the title card* makes one card look like
the other (text, avatar, background, time).

### Music and rhythm

**Settings → Music**: choose one audio file (MP3, M4A, WAV, AAC, OGG, FLAC,
Opus). It plays from its start — or from **Start at** seconds into the
track; a negative value lets the reel run that long before the music comes in
(the same field is in the timeline bar as *Music starts at*, where the waveform
slides under the drawings as you change it) — stops at the end of the reel with a **fade-out**
whose length you set (0 = a plain cut), and is heard in *Play preview*. There
is no other audio editing. *Render video* asks which
version to write: **without audio** (`<name>.mp4`, silent, for adding the music
in Instagram), **with audio** (`<name>_audio.mp4`), or **both** from one render.

Enter the track's **tempo (BPM)**: one beat lasts 60 / BPM seconds, and every
drawing timed in beats follows it (120 BPM until you set one). *Settings →
Rhythm → Set for all* gives every drawing the same number of beats.

A project made before beats existed (Fast / Normal / Slow sharing out a reel
length) is converted when opened: each drawing gets the whole number of beats
closest to the time it had, at the project's tempo.

### Timeline: times set by hand

Beats give a quick first pass. The **Timeline** button switches
the grid for a timeline: every drawing as a block as wide as its time on
screen, over the **waveform** of the music, with a line on every beat when a
BPM is set (*First beat at* shifts the lines onto the track's first beat).

- **Drag a drawing** left or right to move the moment it appears. The drawing
  before it takes up the difference and this one gives it back, so the cuts
  after it and the reel's length do not move.
- Tick **Maintain next image duration** to keep the dragged drawing's own
  length instead: everything after it is pushed along and the reel gets longer
  or shorter. **Shift** does the opposite of the tick box while you hold it.
- The **BPM** field in the timeline bar is the same tempo as in Settings: change
  it and watch the beat lines move against the waveform.
- Cuts **snap to the beats** when you come close; hold **Alt**, or untick
  *Snap to beats*, to place them freely.
- Each drawing carries its two switches, top left: **crossfade / hard cut**
  into it, and **zoom in / out / off**. Click to change them.
- **Space** or *Play* plays from the playhead; click the ruler or the waveform
  to move it.

A time set by hand shows on the drawing and in *Exact time* in the side panel,
where you can also type it. The drawing keeps its number of beats underneath:
*Auto*, a new number of beats, or *Reset all times* goes back to it.

### Preview and render

**Play preview** plays the reel at its real timing, with zoom, crossfades and
music, starting from the selected drawing. **Render video** writes the MP4:
H.264, 30 fps, a full picture every half second so phone editors scrub it
smoothly, AAC audio (silent when there is no music).

## Files

| File | |
|---|---|
| `reel_server.py` | the local server: projects, uploads, previews, render jobs |
| `reel_render.py` | the renderer: framing, cards, timeline, ffmpeg |
| `index.html` | the editor page |
| `test.py` | `python test.py` — rules, project files, cards, one small render |
| `Reel.bat` | Windows launcher |

Fonts: the cards and the month label use Segoe UI (Windows). Elsewhere Pillow's
built-in font is used.
