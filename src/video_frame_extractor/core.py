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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable

import cv2
import numpy as np

from . import __version__
from . import annotations as annotate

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


def file_hashes(path: Path, chunk: int = 4 * 1024 * 1024) -> dict[str, str]:
    """MD5, SHA-1 and SHA-256 in one read (forensic reports quote all three)."""
    hs = {name: hashlib.new(name) for name in ("md5", "sha1", "sha256")}
    with open(path, "rb") as f:
        while block := f.read(chunk):
            for h in hs.values():
                h.update(block)
    return {name: h.hexdigest() for name, h in hs.items()}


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


def probe(path: str | os.PathLike) -> dict:
    """ffprobe -show_format -show_streams as a dict; {} if ffprobe is missing or fails."""
    if not shutil.which("ffprobe"):
        return {}
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True,
    )
    try:
        return json.loads(r.stdout) if r.returncode == 0 else {}
    except ValueError:
        return {}


def frame_rate_mode(info: dict) -> str:
    """'CFR', 'VFR' or '?' for a probe() result: avg_frame_rate differing from r_frame_rate by more
    than 0.5% means the timestamps are not evenly spaced (typical phone video)."""
    for st in info.get("streams", []):
        if st.get("codec_type") == "video":
            def rate(t):
                n, _, d = (t or "0/0").partition("/")
                return float(n) / float(d) if d and float(d) else 0.0
            r, a = rate(st.get("r_frame_rate")), rate(st.get("avg_frame_rate"))
            if not r or not a:
                return "?"
            return "CFR" if abs(r - a) / r < 0.005 else "VFR"
    return "?"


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
        self._sha: Future[dict[str, str]] = _hash_pool.submit(file_hashes, self.path)

    # -- metadata ---------------------------------------------------------
    def probe(self) -> dict:
        """ffprobe format + streams as a dict (cached; {} if ffprobe is missing or fails)."""
        if not hasattr(self, "_probe"):
            self._probe = probe(self.path)
        return self._probe

    def recorded_at(self) -> tuple[datetime, str] | None:
        """(recording start, how it was derived) from container metadata, or None.

        Android writes creation_time when recording stops (confirmed 2026-11-30 on a OnePlus Nord 3,
        Android 16: file VID20261130160050, creation_time 14:02:23Z = 16:00:50 local start + 91 s),
        so for files with a com.android.version tag the start is creation_time - duration.
        Apple's com.apple.quicktime.creationdate is the start, with its own UTC offset.
        Anything else is taken as the start, which is assumed, and labelled as such."""
        tags = self.probe().get("format", {}).get("tags", {})
        raw, basis = tags.get("com.apple.quicktime.creationdate"), "QuickTime creationdate (start)"
        if not raw:
            raw, basis = tags.get("creation_time"), "container creation_time, assumed start"
        if not raw:
            return None
        try:
            t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        if "com.android.version" in tags and "creationdate" not in basis:
            dur = float(self.probe().get("format", {}).get("duration") or self.info.duration_s)
            t -= timedelta(seconds=dur)
            basis = f"Android creation_time (end) minus {dur:.1f} s duration"
        return t, basis

    def sha256(self) -> str:
        """Source hash; computed in the background from open, blocks until done."""
        return self._sha.result()["sha256"]

    def hashes(self) -> dict[str, str]:
        """{"md5", "sha1", "sha256"} of the source file; blocks until the background read is done."""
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


def frame_filename(video: Path, index: int, fps: float, fmt: str, crop: Crop | None = None,
                   annotated: bool = False) -> str:
    tc = format_timecode(index / fps).replace(":", "-")
    suffix = f"_crop{crop[0]}-{crop[1]}-{crop[2]}x{crop[3]}" if crop else ""
    suffix += "_annotated" if annotated else ""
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

    def add(self, file: Path, index: int, timestamp_s: float, crop: Crop | None = None,
            caption: list[str] | None = None, annotations: list[dict] | None = None) -> None:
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
        if caption:
            entry["caption"] = caption
        if annotations:
            entry["annotations"] = annotations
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


def evidence_lines(source: VideoSource, index: int, crop: Crop | None = None) -> list[str]:
    """Caption text for the evidence overlay (ASCII only: OpenCV's fonts have no other glyphs)."""
    info = source.info
    t = source.frame_to_seconds(index)
    lines = [f"{source.path.name} | frame {index} / {max(info.frame_count - 1, 0)} | {format_timecode(t)} into clip"]
    rec = source.recorded_at()
    if rec:
        start, basis = rec
        at = (start + timedelta(seconds=t)).astimezone()
        lines.append(f"Recorded {at:%Y-%m-%d %H:%M:%S.%f}"[:-3] + f" {at:%z} (start {start.astimezone():%H:%M:%S} + {t:.3f} s; {basis})")
    region = f"crop x{crop[0]} y{crop[1]} {crop[2]}x{crop[3]} of {info.width}x{info.height}" if crop else f"full frame {info.width}x{info.height}"
    lines.append(f"{region} | source SHA-256 {source.sha256()[:16]}...")
    lines.append(f"Extracted {datetime.now().astimezone():%Y-%m-%d %H:%M %z} with {TOOL_NAME} {__version__}")
    return lines


def _wrap(lines: list[str], width_of, max_w: int) -> list[str]:
    """Word-wrap each line so width_of(text) <= max_w; continuation lines are indented."""
    out = []
    for line in lines:
        cur = ""
        for word in line.split(" "):
            trial = f"{cur} {word}" if cur else word
            if cur and width_of(trial) > max_w:
                out.append(cur)
                cur = "  " + word
            else:
                cur = trial
        out.append(cur)
    return out


def add_caption(img: np.ndarray, lines: list[str]) -> np.ndarray:
    """Append a white caption strip with `lines` in black below the image, so nothing in the
    picture is covered. Text is scaled to the image width (and the strip grows to match)."""
    h, w = img.shape[:2]
    font, thick = cv2.FONT_HERSHEY_SIMPLEX, 1
    widest = max(cv2.getTextSize(line, font, 1.0, thick)[0][0] for line in lines)
    pad = max(6, w // 100)
    # Fit the longest line if that keeps the text readable (>= 0.4), else wrap at 0.4.
    scale = min(max((w - 2 * pad) / widest, 0.4), max(0.5, w / 1800))
    thick = max(1, round(scale * 1.6))
    lines = _wrap(lines, lambda t: cv2.getTextSize(t, font, scale, thick)[0][0], w - 2 * pad)
    line_h = int(cv2.getTextSize("Ag", font, scale, thick)[0][1] * 1.9)
    strip = np.full((line_h * len(lines) + pad * 2, w, 3), 255, np.uint8)
    for i, line in enumerate(lines):
        y = pad + line_h * (i + 1) - line_h // 4
        cv2.putText(strip, line, (pad, y), font, scale, (0, 0, 0), thick, cv2.LINE_AA)
    return np.vstack([img if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR), strip])


def write_frame(
    source: VideoSource, frame: np.ndarray, index: int, out_dir: Path, fmt: str, crop: Crop | None = None,
    caption: list[str] | None = None, annotations: list[dict] | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    if annotations:  # drawn on the full frame, so the crop cuts through them like it cuts the picture
        frame = annotate.render(frame, annotations)
    if crop:
        x, y, w, h = crop
        frame = frame[y : y + h, x : x + w]
    if caption:
        frame = add_caption(frame, caption)
    path = out_dir / frame_filename(source.path, index, source.info.fps, fmt, crop, bool(annotations))
    if not cv2.imwrite(str(path), frame, IMAGE_FORMATS[fmt]):
        raise IOError(f"failed to write {path}")
    return path


def save_single(
    source: VideoSource, index: int, out_dir: Path | None = None, fmt: str = "png", crop: Crop | None = None,
    overlay: bool = False, annotations: list[dict] | None = None,
) -> Path:
    """Save one frame, or a crop of it, and record it in the manual manifest.
    `annotations` (see annotations.py) are burned in and recorded on the frame entry; the
    file gets an `_annotated` suffix so it never replaces the clean save of the same frame."""
    frame = source.read_at(index)
    if frame is None:
        raise IOError(f"cannot decode frame {index}")
    if crop:
        crop = clamp_crop(crop, frame.shape[1], frame.shape[0])
    out_dir = out_dir or default_output_dir(source.path, "manual")
    manifest = Manifest.open(out_dir, source, "manual", {"format": fmt})
    caption = evidence_lines(source, index, crop) if overlay else None
    annotations = [dict(a) for a in annotations] if annotations else None
    path = write_frame(source, frame, index, out_dir, fmt, crop, caption, annotations)
    manifest.add(path, index, source.frame_to_seconds(index), crop, caption, annotations)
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
    overlay: bool = False,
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
            caption = evidence_lines(source, idx, crop) if overlay else None
            path = write_frame(source, frame, idx, out_dir, fmt, crop, caption)
            manifest.add(path, idx, source.frame_to_seconds(idx), crop, caption)
            written.append(path)
            if progress and progress(done, total) is False:
                break
    finally:
        manifest.save()
    return out_dir, written
