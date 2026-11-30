"""Recently opened clips and projects, with a thumbnail per entry (no Qt).

Store: $XDG_CONFIG_HOME/video-frame-extractor/recent.json (default ~/.config/...), schema
{"clips": [Entry...], "projects": [Entry...]}, newest first, at most MAX per kind.
Thumbnails: $XDG_CACHE_HOME/video-frame-extractor/thumbs/<sha1 of path>.jpg (default ~/.cache/...),
written from the frame on screen when the clip is left, so "Open last clip" shows where you were.
Entries whose file no longer exists are dropped on read. `VFE_CONFIG_DIR` / `VFE_CACHE_DIR` override
both locations (used by the tests).
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import cv2
import numpy as np

KINDS = ("clips", "projects")
MAX = 5
THUMB_W = 320


def _xdg(var: str, override: str, default: str) -> Path:
    if env := os.environ.get(override):
        return Path(env)
    base = os.environ.get(var) or str(Path.home() / default)
    return Path(base) / "video-frame-extractor"


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", "VFE_CONFIG_DIR", ".config")


def cache_dir() -> Path:
    return _xdg("XDG_CACHE_HOME", "VFE_CACHE_DIR", ".cache")


@dataclass
class Entry:
    path: str
    opened: float  # unix time
    position: int = 0  # last frame index on screen (clips)
    thumb: str = ""  # absolute path of the thumbnail JPEG, "" if none

    @property
    def name(self) -> str:
        return Path(self.path).name


def _store() -> Path:
    return config_dir() / "recent.json"


def _load_raw() -> dict:
    try:
        data = json.loads(_store().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_raw(data: dict) -> None:
    p = _store()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(p)


def entries(kind: str) -> list[Entry]:
    """Recent entries of `kind`, newest first, skipping ones whose path is gone."""
    out = []
    for e in _load_raw().get(kind, []):
        try:
            entry = Entry(**e)
        except TypeError:
            continue
        if Path(entry.path).exists():
            out.append(entry)
    return out[:MAX]


def last(kind: str) -> Entry | None:
    items = entries(kind)
    return items[0] if items else None


def get(kind: str, path: str | os.PathLike) -> Entry | None:
    key = str(Path(path).resolve())
    return next((e for e in entries(kind) if e.path == key), None)


def thumb_path(path: str | os.PathLike) -> Path:
    key = hashlib.sha1(str(Path(path).resolve()).encode()).hexdigest()
    return cache_dir() / "thumbs" / f"{key}.jpg"


def write_thumb(path: str | os.PathLike, frame_bgr: np.ndarray) -> str:
    """Scale a BGR frame to THUMB_W wide and cache it as the thumbnail for `path`."""
    h, w = frame_bgr.shape[:2]
    small = cv2.resize(frame_bgr, (THUMB_W, max(1, round(h * THUMB_W / w))), interpolation=cv2.INTER_AREA)
    out = thumb_path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), small, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return str(out)


def touch(kind: str, path: str | os.PathLike, position: int | None = None, thumb: str | None = None) -> Entry:
    """Move `path` to the top of `kind`, keeping its stored position/thumb unless new ones are given."""
    assert kind in KINDS, kind
    key = str(Path(path).resolve())
    data = _load_raw()
    items = [e for e in data.get(kind, []) if isinstance(e, dict)]
    old = next((e for e in items if e.get("path") == key), {})
    entry = Entry(
        path=key,
        opened=time.time(),
        position=old.get("position", 0) if position is None else int(position),
        thumb=old.get("thumb", "") if thumb is None else thumb,
    )
    data[kind] = [asdict(entry)] + [e for e in items if e.get("path") != key][: MAX - 1]
    _save_raw(data)
    return entry


def clear(kind: str) -> None:
    data = _load_raw()
    data[kind] = []
    _save_raw(data)
