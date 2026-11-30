"""Headless extraction with the same logic and manifest as the GUI.
Prints JSON to stdout."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, core


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="frame-extract", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    info = sub.add_parser("info", help="print video metadata")
    info.add_argument("video")

    at = sub.add_parser("at", help="save one frame by frame number or time")
    at.add_argument("video")
    g = at.add_mutually_exclusive_group(required=True)
    g.add_argument("--frame", type=int)
    g.add_argument("--time", help="HH:MM:SS.mmm, MM:SS or seconds")
    at.add_argument("--out", type=Path, help="default: <video>_frames/manual/")
    at.add_argument("--format", default="png", choices=sorted(core.IMAGE_FORMATS))
    at.add_argument("--crop", type=core.parse_crop, help="x,y,w,h in source pixels")

    b = sub.add_parser("batch", help="batch extraction")
    b.add_argument("video")
    b.add_argument("--mode", required=True, choices=sorted(core.BATCH_MODES))
    b.add_argument("--value", type=float, required=True, help="N frames / N seconds / frame count")
    b.add_argument("--start", type=int, default=0, help="first frame of range")
    b.add_argument("--end", type=int, help="last frame of range (inclusive)")
    b.add_argument("--seed", type=int, help="random mode seed (recorded in manifest)")
    b.add_argument("--out", type=Path, help="default: <video>_frames/<mode>/")
    b.add_argument("--format", default="png", choices=sorted(core.IMAGE_FORMATS))
    b.add_argument("--crop", type=core.parse_crop, help="x,y,w,h in source pixels, applied to every frame")

    a = p.parse_args(argv)
    src = core.VideoSource(a.video)
    try:
        i = src.info
        if a.cmd == "info":
            out = {
                "path": str(i.path),
                "fps": i.fps,
                "frame_count": i.frame_count,
                "width": i.width,
                "height": i.height,
                "duration_s": round(i.duration_s, 6),
            }
        elif a.cmd == "at":
            idx = a.frame if a.frame is not None else src.seconds_to_frame(core.parse_timecode(a.time))
            path = core.save_single(src, idx, a.out, a.format, a.crop)
            out = {"file": str(path), "frame_number": src.clamp(idx), "manifest": str(path.parent / core.MANIFEST_NAME)}
        else:
            d, files = core.run_batch(src, a.mode, a.value, a.out, a.format, a.start, a.end, a.seed, crop=a.crop)
            out = {"out_dir": str(d), "count": len(files), "manifest": str(d / core.MANIFEST_NAME)}
    finally:
        src.close()
    json.dump(out, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
