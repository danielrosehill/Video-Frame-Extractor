"""Frame access, batch selection and manifest writing. No Qt here, so the CLI,
tests and other tools can reuse it."""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import subprocess
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

import cv2
import numpy as np

from . import __version__

TOOL_NAME = "video-frame-extractor"
MANIFEST_NAME = "manifest.json"
# When the next wanted frame is further than this, seek instead of decoding through.
SEEK_THRESHOLD_FRAMES = 300

_hash_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sha256")


def sha256_file(path: Path, chunk: int = 4 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


def format_timecode(seconds: float) -> str:
    """HH:MM:SS.mmm"""
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def parse_timecode(text: str) -> float:
    """Accepts 'SS', 'SS.mmm', 'MM:SS(.mmm)', 'HH:MM:SS(.mmm)'."""
    parts = text.strip().split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"bad timecode: {text!r}")
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return total


@dataclass
class VideoInfo:
    path: Path
    fps: float
    frame_count: int
    width: int
    height: int

    @property
    def duration_s(self) -> float:
        return self.frame_count / self.fps if self.fps else 0.0


PEAK_RATE = 100  # waveform peaks per second of audio (10 ms buckets)
PEAK_SAMPLE_RATE = 8000  # decode rate for peaks: plenty for a waveform, fast to decode


def has_audio(path: str | os.PathLike) -> bool:
    """True if ffprobe finds an audio stream (False if there is none or ffprobe is missing)."""
    if not shutil.which("ffprobe"):
        return False
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    return r.returncode == 0 and bool(r.stdout.strip())


def audio_peaks(path: str | os.PathLike, rate: int = PEAK_RATE) -> np.ndarray | None:
    """Waveform peaks of the first audio stream: max |sample| per 1/rate s, float32 in 0..1.

    None if the file has no audio or ffmpeg is not installed. Decodes to mono 8 kHz s16 via ffmpeg
    (approach borrowed from My-Weird-Prompts pipeline/generators/waveform_peaks.py).
    """
    if not shutil.which("ffmpeg") or not has_audio(path):
        return None
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1",
         "-ar", str(PEAK_SAMPLE_RATE), "-f", "s16le", "-"],
        capture_output=True,
    )
    if r.returncode != 0 or not r.stdout:
        return None
    samples = np.abs(np.frombuffer(r.stdout, dtype="<i2").astype(np.float32)) / 32768.0
    per = PEAK_SAMPLE_RATE // rate
    n = len(samples) // per
    if n == 0:
        return np.zeros(0, np.float32)
    return samples[: n * per].reshape(n, per).max(axis=1)


class VideoSource:
    """Random and sequential frame access over one video file (OpenCV/FFmpeg)."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path).resolve()
        self.cap = cv2.VideoCapture(str(self.path))
        if not self.cap.isOpened():
            raise IOError(f"cannot open video: {self.path}")
        fps = self.cap.get(cv2.CAP_PROP_FPS) or 0.0
        count = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        self.info = VideoInfo(
            path=self.path,
            fps=fps if fps > 0 else 25.0,
            frame_count=max(count, 0),
            width=int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
            height=int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
        )
        self._pos = 0  # index of the frame the next read() returns
        # OpenCV applies the rotation tag (portrait phone video) when decoding but
        # reports the stored size, so take width/height from a decoded frame.
        first = self.read_at(0)
        if first is not None:
            self.info.height, self.info.width = first.shape[:2]
        self._sha: Future[str] = _hash_pool.submit(sha256_file, self.path)

    # -- metadata ---------------------------------------------------------
    def sha256(self) -> str:
        """Source hash; computed in the background from open, blocks until done."""
        return self._sha.result()

    def frame_to_seconds(self, index: int) -> float:
        return index / self.info.fps

    def seconds_to_frame(self, seconds: float) -> int:
        return self.clamp(int(round(seconds * self.info.fps)))

    def clamp(self, index: int) -> int:
        return max(0, min(index, max(self.info.frame_count - 1, 0)))

    # -- access -----------------------------------------------------------
    def read_at(self, index: int) -> np.ndarray | None:
        """Decode exactly frame `index` (BGR). Seeks if not already there."""
        index = self.clamp(index)
        if index != self._pos:
            if 0 < index - self._pos <= SEEK_THRESHOLD_FRAMES:
                while self._pos < index:
                    if not self.cap.grab():
                        return None
                    self._pos += 1
            else:
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, index)
                self._pos = index
        ok, frame = self.cap.read()
        if not ok:
            return None
        self._pos = index + 1
        return frame

    def iter_frames(self, indices: Iterable[int]):
        """Yield (index, frame) for sorted unique indices, decoding sequentially
        across short gaps and seeking across long ones."""
        for idx in sorted(set(indices)):
            frame = self.read_at(idx)
            if frame is None:
                break
            yield idx, frame

    def close(self) -> None:
        self.cap.release()


# -- batch selection ------------------------------------------------------
BATCH_MODES = {
    "every_n_frames": "Every Nth frame",
    "every_n_seconds": "One frame every N seconds",
    "evenly_spaced": "N frames, evenly spaced",
    "random": "N random frames",
}


def select_frames(
    info: VideoInfo,
    mode: str,
    value: float,
    start: int = 0,
    end: int | None = None,
    seed: int | None = None,
) -> list[int]:
    """Frame indices for a batch mode within [start, end] inclusive."""
    last = info.frame_count - 1
    end = last if end is None else min(end, last)
    start = max(0, start)
    if end < start or info.frame_count == 0:
        return []
    span = end - start + 1
    if mode == "every_n_frames":
        n = max(1, int(value))
        return list(range(start, end + 1, n))
    if mode == "every_n_seconds":
        if value <= 0:
            raise ValueError("interval must be > 0")
        out, t = [], start / info.fps
        while True:
            idx = int(round(t * info.fps))
            if idx > end:
                break
            if not out or idx != out[-1]:
                out.append(idx)
            t += value
        return out
    if mode == "evenly_spaced":
        n = max(1, min(int(value), span))
        if n == 1:
            return [start + span // 2]
        return sorted({start + round(i * (span - 1) / (n - 1)) for i in range(n)})
    if mode == "random":
        n = max(1, min(int(value), span))
        rng = random.Random(seed)
        return sorted(rng.sample(range(start, end + 1), n))
    raise ValueError(f"unknown mode: {mode}")


# -- saving + manifest ----------------------------------------------------
IMAGE_FORMATS = {"png": [], "jpg": [cv2.IMWRITE_JPEG_QUALITY, 95], "tiff": []}


def default_output_dir(video: Path, mode: str) -> Path:
    """<video>_frames/<mode>/ next to the video, or under ~/Pictures/Video-Frame-Extractor/ when the
    video's folder is read-only (e.g. the bundled demo clips in /usr/share)."""
    parent = video.parent
    if not os.access(parent, os.W_OK):
        parent = Path.home() / "Pictures" / "Video-Frame-Extractor"
    return parent / f"{video.stem}_frames" / mode


Crop = tuple[int, int, int, int]  # x, y, w, h in source pixels

ASPECT_PRESETS = {
    "Free": None,
    "Clip": "clip",
    "16:9": (16, 9),
    "9:16": (9, 16),
    "4:3": (4, 3),
    "3:4": (3, 4),
    "1:1": (1, 1),
    "4:5": (4, 5),
    "3:2": (3, 2),
    "2:3": (2, 3),
    "21:9": (21, 9),
}


def parse_crop(text: str) -> Crop:
    """'x,y,w,h' -> Crop"""
    parts = [int(round(float(v))) for v in text.replace("x", ",").split(",")]
    if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
        raise ValueError(f"crop must be x,y,w,h with positive w,h: {text!r}")
    return tuple(parts)  # type: ignore[return-value]


def clamp_crop(crop: Crop, width: int, height: int) -> Crop:
    x, y, w, h = crop
    x, y = max(0, min(x, width - 1)), max(0, min(y, height - 1))
    w, h = max(1, min(w, width - x)), max(1, min(h, height - y))
    return x, y, w, h


def frame_filename(video: Path, index: int, fps: float, fmt: str, crop: Crop | None = None) -> str:
    tc = format_timecode(index / fps).replace(":", "-")
    suffix = f"_crop{crop[0]}-{crop[1]}-{crop[2]}x{crop[3]}" if crop else ""
    return f"{video.stem}_f{index:07d}_t{tc}{suffix}.{fmt}"


@dataclass
class Manifest:
    """manifest.json in an output folder. Schema shared with the
    Frame-Extraction-Plugin skills; see docs/manifest.md."""

    out_dir: Path
    data: dict = field(default_factory=dict)

    @classmethod
    def open(cls, out_dir: Path, source: VideoSource, mode: str, params: dict) -> "Manifest":
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / MANIFEST_NAME
        existing = None
        if path.exists():
            try:
                existing = json.loads(path.read_text())
            except json.JSONDecodeError:
                existing = None
        # Append only to a manifest for the same source and mode, else start fresh.
        if existing and existing.get("source_path") == str(source.path) and existing.get("mode") == mode:
            m = cls(out_dir, existing)
            m.data["params"] = params
            m.data["extraction_date"] = _now()
            return m
        info = source.info
        return cls(
            out_dir,
            {
                "tool": TOOL_NAME,
                "tool_version": __version__,
                "source_path": str(source.path),
                "source_sha256": source.sha256(),
                "source_size_bytes": source.path.stat().st_size,
                "source_fps": info.fps,
                "source_frame_count": info.frame_count,
                "source_width": info.width,
                "source_height": info.height,
                "extraction_date": _now(),
                "mode": mode,
                "params": params,
                "frames": [],
            },
        )

    def add(self, file: Path, index: int, timestamp_s: float, crop: Crop | None = None) -> None:
        frames = [f for f in self.data["frames"] if f["file"] != file.name]
        entry = {
            "file": file.name,
            "frame_number": index,
            "timestamp_s": round(timestamp_s, 6),
            "timecode": format_timecode(timestamp_s),
            "sha256": sha256_file(file),
        }
        if crop:
            entry["crop"] = {"x": crop[0], "y": crop[1], "w": crop[2], "h": crop[3]}
        frames.append(entry)
        frames.sort(key=lambda f: f["frame_number"])
        self.data["frames"] = frames

    def save(self) -> Path:
        path = self.out_dir / MANIFEST_NAME
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, indent=2) + "\n")
        tmp.replace(path)
        return path


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_frame(
    source: VideoSource, frame: np.ndarray, index: int, out_dir: Path, fmt: str, crop: Crop | None = None
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    if crop:
        x, y, w, h = crop
        frame = frame[y : y + h, x : x + w]
    path = out_dir / frame_filename(source.path, index, source.info.fps, fmt, crop)
    if not cv2.imwrite(str(path), frame, IMAGE_FORMATS[fmt]):
        raise IOError(f"failed to write {path}")
    return path


def save_single(
    source: VideoSource, index: int, out_dir: Path | None = None, fmt: str = "png", crop: Crop | None = None
) -> Path:
    """Save one frame, or a crop of it, and record it in the manual manifest."""
    frame = source.read_at(index)
    if frame is None:
        raise IOError(f"cannot decode frame {index}")
    if crop:
        crop = clamp_crop(crop, frame.shape[1], frame.shape[0])
    out_dir = out_dir or default_output_dir(source.path, "manual")
    manifest = Manifest.open(out_dir, source, "manual", {"format": fmt})
    path = write_frame(source, frame, index, out_dir, fmt, crop)
    manifest.add(path, index, source.frame_to_seconds(index), crop)
    manifest.save()
    return path


def run_batch(
    source: VideoSource,
    mode: str,
    value: float,
    out_dir: Path | None = None,
    fmt: str = "png",
    start: int = 0,
    end: int | None = None,
    seed: int | None = None,
    progress: Callable[[int, int], bool] | None = None,
    crop: Crop | None = None,
) -> tuple[Path, list[Path]]:
    """Extract a batch. `progress(done, total)` returning False cancels.
    Returns (output dir, written files)."""
    if mode == "random" and seed is None:
        seed = random.randrange(2**31)
    indices = select_frames(source.info, mode, value, start, end, seed)
    out_dir = out_dir or default_output_dir(source.path, mode)
    params = {"value": value, "start_frame": start, "end_frame": end, "format": fmt}
    if mode == "random":
        params["seed"] = seed
    if crop:
        crop = clamp_crop(crop, source.info.width, source.info.height)
        params["crop"] = {"x": crop[0], "y": crop[1], "w": crop[2], "h": crop[3]}
    manifest = Manifest.open(out_dir, source, mode, params)
    written: list[Path] = []
    total = len(indices)
    try:
        for done, (idx, frame) in enumerate(source.iter_frames(indices), 1):
            path = write_frame(source, frame, idx, out_dir, fmt, crop)
            manifest.add(path, idx, source.frame_to_seconds(idx), crop)
            written.append(path)
            if progress and progress(done, total) is False:
                break
    finally:
        manifest.save()
    return out_dir, written
