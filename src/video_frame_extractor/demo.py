"""Locate the bundled demo clips (no Qt, so the CLI and tests can use it too).

Search order: $VFE_DEMO_DIR, the .deb install path /usr/share/video-frame-extractor/demo,
then assets/demo/ in a source checkout. Clips and credits: assets/demo/README.md.
"""

from __future__ import annotations

import os
from pathlib import Path

CLIPS = {
    "landscape": "tampere-underpass-16x9.mp4",
    "portrait": "munich-cellar-portrait.mp4",
}
SYSTEM_DIR = Path("/usr/share/video-frame-extractor/demo")
SOURCE_DIR = Path(__file__).resolve().parents[2] / "assets" / "demo"


def candidate_dirs() -> list[Path]:
    dirs = [SYSTEM_DIR, SOURCE_DIR]
    if env := os.environ.get("VFE_DEMO_DIR"):
        dirs.insert(0, Path(env))
    return dirs


def find(kind: str = "landscape") -> Path | None:
    """Path of the demo clip `kind` ("landscape" or "portrait"), or None if not installed."""
    name = CLIPS[kind]
    for d in candidate_dirs():
        if (d / name).is_file():
            return d / name
    return None
