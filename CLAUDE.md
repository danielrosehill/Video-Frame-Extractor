# Video-Frame-Extractor

Release tier: **small** (tags `v1.0`, `v1.1`, …; see release-versioning habit).

- Python, run with `uv`. Qt GUI in `src/video_frame_extractor/gui.py`; all extraction logic in `core.py` (no Qt) so `cli.py` and the Frame-Extraction-Plugin skills reuse it.
- Playback: `QMediaPlayer` + `QVideoSink` in `gui.py` is display-only; pausing snaps to the exact frame via `core.VideoSource` (OpenCV). Never take frame numbers for saves from the player. Timeline widget: `timeline.py`. Settings + projects: `projects.py` (no Qt). Evidence caption: `core.evidence_lines` / `core.add_caption`. Waveform peaks: `core.audio_peaks` (ffmpeg). Annotations: `annotations.py` (no Qt; OpenCV shapes + Pillow text, the GUI preview calls the same `render`). Metadata page: `metadata_page.py` (Qt) over `mediainfo.py` (no Qt). Shortcuts: one table, `MainWindow.shortcut_table()`, drives the QShortcuts and the F1 sheet; add keys there, never as loose QShortcuts. Offscreen tests of background threads need `app.exec()`, not `QTest.qWait` (qWait starves the thread).
- Tests: `uv run pytest` (generates a tiny lossless clip with ffmpeg; frame-accuracy is checked via per-frame brightness).
- GUI check without a display: `QT_QPA_PLATFORM=offscreen` and `MainWindow.grab().save(...)`.
- Manifest schema is shared with danielrosehill/Frame-Extraction-Plugin: change `docs/manifest.md` and tell that repo if you change it.
- Future ideas live in `IDEAS.md`, not in issues.
- Distribution: `.deb` (Package `video-frame-extractor`, Architecture all, depends on Ubuntu's python3-pyside6.* (incl. qtmultimedia)/python3-opencv/python3-pil/fonts-dejavu-core/ffmpeg) built only in CI by `.github/workflows/release.yml` on a `v*` tag; tag must equal `__version__`. Listed in danielrosehill/APT-Public-Repo `packages.yml`; after a release run that repo's `publish.yml`. Never build the .deb on the laptop.

## Flow control

Private planning lives in `planning/`, which is **gitignored** and local only. Never commit it. Read `planning/README.md` for the conventions and `planning/policy.md` for standing instructions. Sprints are in `planning/sprints/`, indexed in `planning/sprints/README.md`.

- If the user mentions something outside the current task, file it in `planning/` (inbox or backlog) and carry on with the task.
- "What's next", "where are we": check the open sprint file and `planning/backlog.md`.
