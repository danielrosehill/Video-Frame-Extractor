# Video-Frame-Extractor

Release tier: **small** (tags `v1.0`, `v1.1`, …; see release-versioning habit).

- Python, run with `uv`. Qt GUI in `src/video_frame_extractor/gui.py`; all extraction logic in `core.py` (no Qt) so `cli.py` and the Frame-Extraction-Plugin skills reuse it.
- Tests: `uv run pytest` (generates a tiny lossless clip with ffmpeg; frame-accuracy is checked via per-frame brightness).
- GUI check without a display: `QT_QPA_PLATFORM=offscreen` and `MainWindow.grab().save(...)`.
- Manifest schema is shared with danielrosehill/Frame-Extraction-Plugin: change `docs/manifest.md` and tell that repo if you change it.
- Future ideas live in `IDEAS.md`, not in issues.
