# Ideas for later

Not planned for a release yet. Recorded 2026-11-30.

## AI-assisted extraction
- **Object-triggered extraction**: run a detector (e.g. YOLO / open-vocabulary model) over the video and extract the frames where a named object appears ("excavator", "licence plate", "person"), with the bounding box recorded in the manifest.
- **Blurriness / sharpness rating**: score every frame (variance of Laplacian is the cheap baseline) and show it as a strip under the scrubber.
- **Find the sharpest still in a mostly blurry video**: "best N frames" batch mode that ranks by sharpness, optionally one per scene or per time window so results aren't all adjacent.
- **Best thumbnail**: rank frames by sharpness + face/eye-open + composition for YouTube thumbnails.
- Heavy inference must run off the laptop (Modal or a hosted API), not locally.

## Viewer
- Resize handles on the crop box (today: redraw it or drag it to move).
- Upscale a crop (e.g. Real-ESRGAN, off-laptop) for reading small text such as model plates.
- Frame-exact seeking for variable-frame-rate phone video via a packet-timestamp index (OpenCV seeks by fps-derived time; see README "Accuracy"). Frame-Extraction-Plugin `ffx.py lookup` already builds one without decoding: `ffprobe -show_packets` pts sorted into presentation order, discarded packets dropped. Reuse that approach.
- Show true per-frame PTS in the UI and manifest.
- Burn-in stamp option (source, frame number, timestamp) on export — the Frame-Extraction-Plugin `stamp-frames` skill does this with ffmpeg.
- Bookmarks/markers on the scrubber, then "extract all marked".
- Read an existing `manifest.json` and show its frames as markers.
