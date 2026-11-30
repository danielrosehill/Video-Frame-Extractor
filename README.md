# Video Frame Extractor

A small Linux desktop app that does one job: **open a video, step through it frame by frame, look closely, and save frames** (whole or cropped), one at a time or in batches. Every save records which frame it came from in a `manifest.json` that also holds SHA-256 hashes of the source and of each output, so you can show where each still came from.

Uses: pulling evidence stills from footage, picking a YouTube thumbnail, grabbing reference frames, without opening a full video editor.

![screenshot](docs/screenshot.png)

## Features

- **Scrub** with the slider, or step exactly: ±1 frame, ±1 s, ±10 s. Type a frame number or a time to jump there.
- **Zoom and pan**: mouse wheel zooms around the cursor, drag to pan, **Fit** / **1:1** buttons.
- **Magnifier** (M): a loupe that follows the cursor and shows source pixels unsmoothed. Shift+wheel changes its magnification (1.5×–32×).
- **Save frame** (S): writes the current frame at full source resolution (PNG by default, also JPG or TIFF).
- **Crop** (C, then drag on the image; drag inside the box to move it): aspect ratio **Free**, **Clip** (the video's own ratio) or a standard ratio (16:9, 9:16, 4:3, 3:4, 1:1, 4:5, 3:2, 2:3, 21:9). **Save crop** (Shift+S) writes just that region at source resolution. The box stays put while you step through frames, and **Apply crop to batches** crops every batch frame the same way. The crop rectangle is recorded in the manifest.
- **Batch extract**, optionally limited to a frame range:
  - every Nth frame
  - one frame every N seconds
  - N frames spaced evenly
  - N random frames (the seed is recorded so the same set can be pulled again)
- **Manifest**: `manifest.json` in each output folder (schema in [docs/manifest.md](docs/manifest.md)).
- Portrait phone videos display upright (the rotation tag is applied).
- Drag a video onto the window to open it.
- `frame-extract` CLI that uses the same code and writes the same manifest.

## Install

**Ubuntu 26.04 (APT, with automatic updates):**

```bash
curl -fsSL https://apps.danielrosehill.com/apt/setup.sh | sudo sh -s -- video-frame-extractor
```

This adds the signed repo at `https://apps.danielrosehill.com/apt` and installs the package, which uses Ubuntu's own `python3-pyside6.*`, `python3-opencv` and `python3-numpy`. You get the menu entry plus the `video-frame-extractor` and `frame-extract` commands. The .deb is also attached to each [GitHub release](https://github.com/danielrosehill/Video-Frame-Extractor/releases).

**From source with [uv](https://docs.astral.sh/uv/)** (any distro; the PyPI wheels bring their own codecs):

```bash
git clone https://github.com/danielrosehill/Video-Frame-Extractor
cd Video-Frame-Extractor
uv run video-frame-extractor [VIDEO] [--out DIR] [--at 00:30 | --at f750] [--demo [landscape|portrait]]
```

### Getting started

With no video open, the window shows a welcome panel with **Open video…**, **Open demo clip** and *or try the portrait phone clip*. The same demo clips are under **Help** at any time, and `video-frame-extractor --demo` (or `--demo portrait`) opens one from the command line. The demo clips are two bundled 15-second walkthroughs: a 1920x1080 underpass and a 1080x1920 phone-style cellar. They're installed to `/usr/share/video-frame-extractor/demo/` by the .deb and found in `assets/demo/` when running from source. Set `VFE_DEMO_DIR` to point elsewhere. Credits are below.

**Recent clips.** **File ▸ Open Recent Clip** lists the last five clips, newest first. A recent clip reopens at the frame you left it on. The welcome panel doubles as the home page (**File ▸ Home**, Ctrl+H). It has an **Open last clip** card with a thumbnail of that frame. The list is kept in `~/.config/video-frame-extractor/recent.json` and the thumbnails in `~/.cache/video-frame-extractor/thumbs/` (both follow `XDG_CONFIG_HOME` / `XDG_CACHE_HOME`). Clips that no longer exist drop off the list. An **Open last project** card and a recent-projects menu will join these when projects land.

### Keys

| Key | Action |
|---|---|
| Space | play / pause (pausing lands on the exact frame) |
| Ctrl+M | mute playback |
| ← / → (or , / .) | previous / next frame |
| Shift+← / → | −/+ 1 second |
| Ctrl+← / → | −/+ 10 seconds |
| Home / End | first / last frame |
| S | save current frame |
| Ctrl+Enter | **save view**: save exactly the zoomed-in part on screen |
| E | evidence caption on/off for saved frames |
| Ctrl+Shift+N | new project |
| Shift+S | save the crop |
| C | crop mode on/off (drag to draw, drag inside to move) |
| Esc | clear the crop |
| M | toggle magnifier (Shift+wheel: magnification) |
| F / 1 | fit / 100% zoom |
| + (or =, Ctrl+=) / − (Ctrl+−) | zoom in / out around the centre of the view |
| I / J / K / L (or Alt+↑ ← ↓ →) | pan up / left / down / right by 1/8 of the view; with Shift, half a view |
| V | crop to view: the crop becomes what is on screen (fitted to the Aspect preset) |
| Ctrl+I / J / K / L | move the crop 10 px; Ctrl+Shift for 1 px |
| Ctrl+O | open |
| Ctrl+H | home page (recent clips) |

**Playback and the timeline.** **▶ Play** (Space) plays the clip with sound; **Mute** (Ctrl+M) silences it. Playback runs through Qt Multimedia (FFmpeg backend). When you pause, the app shows the exact decoded frame (OpenCV), so the frame number, stepping and saves stay frame-accurate. Stepping, typing a frame or saving during playback pauses first. Under the frame is a timeline with a time ruler, the audio waveform (`no audio` for silent clips) and the playhead. Click or drag on it to scrub; dragging while playing keeps playing from there. The wheel scrolls it, Ctrl+wheel zooms (around the cursor, down to individual frame ticks) and a double-click shows the whole clip again. While zoomed in, the view pages along with the playhead. The waveform is read in the background with ffmpeg (mono 8 kHz, peak per 10 ms: `core.audio_peaks`).

**Projects.** Set a base folder once (**File ▸ Projects base folder…**, default `~/Pictures/Video-Frame-Extractor`). **File ▸ New project…** creates `<base>/<Project-Name>/` with a `project.json`, and makes it the active project. While a project is active, frames go to `<project>/<clip stem>/manual/` (batches to `<project>/<clip stem>/<mode>/`). Switch with **File ▸ Open Project**, or pick "No project" to save next to the video again. The home page has an **Open last project** card, showing the latest frame you saved, next to **Open last clip**. Opening it reopens the project's last clip. An explicit **Output folder…** still overrides everything. Settings (base folder, active project, caption on/off) live in `~/.config/video-frame-extractor/settings.json`.

**Save view (Ctrl+Enter).** Zoom in (`+`), pan (I J K L) until the screen shows what you want, and press Ctrl+Enter. The visible area is saved at source resolution as a crop, without touching any crop rectangle you drew. At Fit it saves the whole frame.

**Evidence caption (E).** When on, each saved frame or crop gets a white strip **below** the picture (nothing in the image is covered) with: file name, frame N / last, time into the clip; the recording time of that frame; the crop region and the source's SHA-256; and when and with which version it was extracted. The same lines go into `manifest.json` as `caption`. Recording time comes from the container: Android phones write `creation_time` when recording **stops** (confirmed on a OnePlus Nord 3, Android 16), so for Android files the start is `creation_time − duration`. The caption says which rule it used. Precision is about ±1 s, because `creation_time` has whole seconds. A transcode can drop this metadata; keep it with `-map_metadata 0 -movflags +use_metadata_tags`.

**Metadata tab.** It shows a summary of the clip: size, duration, displayed vs stored size and rotation, frame rate with **CFR/VFR**, codec, bitrate, audio, recording start (and how it was derived) and the SHA-256 once hashed. Below that are every format tag and stream field from ffprobe (phone model, lens, Android version and so on). CFR/VFR is also shown next to the fps under the frame.

**Cropping by zoom and pan.** Zoom in with `+` and pan with I J K L until the screen shows exactly the part you want, then press `V` (Crop to view) and `Shift+S` to save the crop. Fine-tune with Ctrl+I J K L first if needed. Plain arrow keys stay on frame stepping, which is why panning uses I J K L.

The Time box accepts `HH:MM:SS.mmm`, `MM:SS`, plain seconds, or `f<frame>`.

## Output

By default frames go next to the video in `<stem>_frames/<mode>/` (`manual/` for single saves). If the video's folder is read-only, for example the installed demo clips, they go to `~/Pictures/Video-Frame-Extractor/<stem>_frames/<mode>/` instead. **Output folder…** changes this: single saves go into the chosen folder itself and batches into `<folder>/<mode>/`. File names carry the frame number and timecode, plus the crop rectangle for crops: `clip_f0000856_t00-00-30.015.png`, `clip_f0000856_t00-00-30.015_crop300-150-600x338.png`.

## CLI

```bash
uv run frame-extract info VIDEO
uv run frame-extract at VIDEO --time 1:18.5 [--out DIR] [--format png]
uv run frame-extract at VIDEO --frame 856 --crop 300,150,600,338   # x,y,w,h
uv run frame-extract batch VIDEO --mode every_n_seconds --value 3 [--start F --end F] [--out DIR]
uv run frame-extract batch VIDEO --mode random --value 20 --seed 7
```

Output is JSON.

## Accuracy

- Decoding uses OpenCV's FFmpeg backend. Moving forward up to 300 frames decodes each frame in turn, so stepping is exact. Longer or backward jumps seek. Tests check that seeks land on the right frame for constant-frame-rate H.264 (including backward seeks across keyframes).
- **Variable frame rate** (common in phone video): frame numbers and timestamps are worked out from the *average* fps, so a seek or a `timestamp_s` can be a few frames away from the container's real timestamps. If a frame's exact presentation time matters as evidence, step to it with ±1 frame and check against `ffprobe -show_frames`. A PTS-exact index is in [IDEAS.md](IDEAS.md).
- Saved frames are the decoded pixels written losslessly (PNG/TIFF), with nothing resized or filtered. JPG is quality 95.

## Development

```bash
uv run pytest
```

Releases: bump `__version__` in `src/video_frame_extractor/__init__.py`, then push a tag `v<that version>`. `.github/workflows/release.yml` builds the .deb (`packaging/build-deb.sh`), installs and tests it in an `ubuntu:26.04` container and attaches it to a GitHub release. The APT repo serves it after its next publish (`gh workflow run publish.yml -R danielrosehill/APT-Public-Repo`).

Ideas for later (AI-assisted object-triggered extraction, sharpness scoring, finding the sharpest still): [IDEAS.md](IDEAS.md).

License: MIT.

## Demo clip credits

The bundled demo clips in `assets/demo/` are third-party footage with their own licences (see `assets/demo/README.md`): "A Walk Through the Rongankatu Underpass, Tampere" by Laura Vaara, soundsofchanges.eu, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/), trimmed; and a Munich apartment-block cellar walk by Pittigrilli, [CC0](https://creativecommons.org/publicdomain/zero/1.0/).
