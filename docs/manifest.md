# manifest.json

Written into every output folder (manual saves and each batch). Shared with
[Frame-Extraction-Plugin](https://github.com/danielrosehill/Frame-Extraction-Plugin) (agreed 2026-11-30).

Default folders: `<video dir>/<video stem>_frames/<mode>/`, where mode is
`manual`, `every_n_frames`, `every_n_seconds`, `evenly_spaced` or `random`.
With a custom output folder in the GUI, manual saves go in that folder itself and batches in `<folder>/<mode>/`.

```json
{
  "tool": "video-frame-extractor",
  "tool_version": "1.0",
  "source_path": "/abs/path/clip.mp4",
  "source_sha256": "…",
  "source_size_bytes": 123,
  "source_fps": 28.518,
  "source_frame_count": 2596,
  "source_width": 2160,
  "source_height": 3840,
  "extraction_date": "2026-11-30T16:40:00+00:00",
  "mode": "every_n_seconds",
  "params": {"value": 3, "start_frame": 0, "end_frame": 2595, "format": "png"},
  "frames": [
    {"file": "clip_f0000085_t00-00-02.980.png", "frame_number": 85,
     "timestamp_s": 2.980515, "timecode": "00:00:02.981", "sha256": "…"}
  ]
}
```

- `random` mode adds `params.seed`, so the selection is reproducible.
- A cropped frame has `"crop": {"x", "y", "w", "h"}` (source pixels, after rotation) on its frame entry; a cropped batch also has `params.crop`.
- Width/height are as displayed (rotation tag applied), not as stored.
- Saving again into a folder whose manifest has the same `source_path` and `mode` appends (a re-saved frame replaces its entry); otherwise a new manifest replaces it.
- With the evidence caption on (GUI `E`, or `overlay=True` in `core.save_single` / `core.run_batch`), the frame entry has `"caption": [lines]`: the exact text drawn in a strip below the image (added 2026-11-30, v1.6). `sha256` is of the file as written, caption included. Optional; readers that don't know it can ignore it.
- With annotations (GUI tool strip, or `annotations=[...]` in `core.save_single`), the frame entry has `"annotations": [...]`: each mark as drawn, in source pixels of the full frame before any crop, e.g. `{"kind": "arrow", "x1": 100, "y1": 80, "x2": 400, "y2": 300, "color": "#ff2020", "width": 6}`. Kinds: `arrow` (tail x1,y1 to head x2,y2), `ellipse`, `rect`, `box` (filled), `blur`, `text` (adds `text`, `size` in px and `background`). The file name gets an `_annotated` suffix so it never replaces the clean save of the same frame. Added 2026-11-30 (v1.7); optional. Renderer: `src/video_frame_extractor/annotations.py`.
- With a project active in the GUI, folders are `<project>/<clip stem>/<mode>/` instead of `<video stem>_frames/<mode>/`; the manifest itself is unchanged.
- `timestamp_s` = `frame_number / source_fps` (see README "Accuracy").
