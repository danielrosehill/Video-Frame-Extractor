"""Structured, human-readable metadata for the Metadata page and text reports. No Qt.

Built from ffprobe (`core.probe`) plus the file system. Groups follow what forensic video
tools (MediaInfo, ExifTool, Amped FIVE's file info) put first: file and integrity, recording
(when, which device, where), then container, video and audio streams.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from . import core

Section = tuple[str, list[tuple[str, str]]]

DEVICE_TAGS = (
    ("Make", ("com.apple.quicktime.make", "com.android.manufacturer", "make", "manufacturer")),
    ("Model", ("com.apple.quicktime.model", "com.android.model", "model")),
    ("Software", ("com.apple.quicktime.software", "software")),
    ("Android version", ("com.android.version",)),
    ("Encoder", ("encoder",)),
)
LOCATION_TAGS = ("com.apple.quicktime.location.ISO6709", "location", "location-eng")


def parse_iso6709(text: str) -> tuple[float, float, float | None] | None:
    """'+31.7767+035.2345+0765.000/' -> (lat, lon, alt). Decimal-degree form only."""
    m = re.match(r"\s*([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)?", text or "")
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon, float(m.group(3)) if m.group(3) else None


def _ratio(text: str | None) -> float | None:
    try:
        a, b = (text or "").split("/")
        return float(a) / float(b) if float(b) else None
    except ValueError:
        return None


def _join(*parts) -> str:
    return " ".join(str(p) for p in parts if p not in (None, "", "unknown")) or "?"


def streams(probe: dict, kind: str) -> list[dict]:
    return [s for s in probe.get("streams", []) if s.get("codec_type") == kind]


def rotation(video: dict) -> int | None:
    r = next((sd.get("rotation") for sd in video.get("side_data_list", []) if "rotation" in sd), None)
    if r is None and "rotate" in video.get("tags", {}):
        r = video["tags"]["rotate"]
    return int(float(r)) if r is not None else None


def location(probe: dict) -> tuple[str, tuple[float, float, float | None]] | None:
    tags = probe.get("format", {}).get("tags", {})
    for key in LOCATION_TAGS:
        if key in tags and (loc := parse_iso6709(tags[key])):
            return key, loc
    return None


def sections(source: core.VideoSource) -> list[Section]:
    """Summary sections for `source`. Hashes are not included (they are computed in the
    background; see VideoSource.hashes)."""
    info, probe = source.info, source.probe()
    fmt = probe.get("format", {})
    tags = fmt.get("tags", {})
    st = source.path.stat()
    out: list[Section] = []

    out.append(("File", [
        ("Name", source.path.name),
        ("Folder", str(source.path.parent)),
        ("Size", f"{st.st_size:,} bytes ({st.st_size / 1e6:.1f} MB)"),
        ("Modified (file system)", datetime.fromtimestamp(st.st_mtime).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")),
    ]))

    rec_rows: list[tuple[str, str]] = []
    rec = source.recorded_at()
    dur = float(fmt.get("duration") or info.duration_s)
    if rec:
        start, basis = rec
        rec_rows += [
            ("Start", f"{start.astimezone():%Y-%m-%d %H:%M:%S %z}"),
            ("End", f"{(start + timedelta(seconds=dur)).astimezone():%Y-%m-%d %H:%M:%S %z}"),
            ("Basis", basis),
        ]
    else:
        rec_rows.append(("Start", "not in metadata"))
    for k in ("creation_time", "com.apple.quicktime.creationdate"):
        if k in tags:
            rec_rows.append((k, tags[k]))
    for label, keys in DEVICE_TAGS:
        v = next((tags[k] for k in keys if k in tags), None)
        if v:
            rec_rows.append((label, v))
    loc = location(probe)
    if loc:
        key, (lat, lon, alt) = loc
        rec_rows.append(("Location", f"{lat:.6f}, {lon:.6f}" + (f", {alt:.0f} m" if alt is not None else "") + f"  ({key})"))
    else:
        rec_rows.append(("Location", "none in metadata"))
    out.append(("Recording", rec_rows))

    vids = streams(probe, "video")
    v = vids[0] if vids else {}
    rot = rotation(v)
    avg, nominal = _ratio(v.get("avg_frame_rate")), _ratio(v.get("r_frame_rate"))
    vrows = [
        ("Codec", _join(v.get("codec_long_name") or v.get("codec_name"), f"({v.get('profile')})" if v.get("profile") else "")),
        ("Displayed size", f"{info.width}×{info.height}"),
        ("Stored size", f"{v.get('width', '?')}×{v.get('height', '?')}" + (f", rotation {rot}°" if rot else ", no rotation")),
        ("Frame rate", f"{info.fps:.3f} fps, {core.frame_rate_mode(probe)}"
         + (f" (avg {avg:.3f}, nominal {nominal:.3f})" if avg and nominal and abs(avg - nominal) > 0.01 else "")),
        ("Frames", f"{info.frame_count:,}" + (f" (stream says {int(v['nb_frames']):,})" if v.get("nb_frames", "").isdigit()
                                              and int(v["nb_frames"]) != info.frame_count else "")),
        ("Duration", core.format_timecode(float(v.get("duration") or dur))),
        ("Bit rate", f"{int(v['bit_rate']) / 1e6:.2f} Mb/s" if str(v.get("bit_rate", "")).isdigit() else "?"),
        ("Pixel format", _join(v.get("pix_fmt"), f"{v.get('bits_per_raw_sample')}-bit" if v.get("bits_per_raw_sample") else "")),
        ("Colour", _join(v.get("color_range"), v.get("color_space"), v.get("color_primaries"), v.get("color_transfer"))),
        ("Sample aspect", v.get("sample_aspect_ratio", "?")),
        ("Level / refs", _join(v.get("level"), f"refs {v.get('refs')}" if v.get("refs") else "")),
    ]
    out.append(("Video stream" + (f" ({len(vids)})" if len(vids) > 1 else ""), vrows))

    auds = streams(probe, "audio")
    if auds:
        a = auds[0]
        out.append(("Audio stream" + (f" ({len(auds)})" if len(auds) > 1 else ""), [
            ("Codec", _join(a.get("codec_long_name") or a.get("codec_name"), f"({a.get('profile')})" if a.get("profile") else "")),
            ("Sample rate", f"{a.get('sample_rate', '?')} Hz"),
            ("Channels", _join(a.get("channels"), a.get("channel_layout"))),
            ("Bit rate", f"{int(a['bit_rate']) / 1000:.0f} kb/s" if str(a.get("bit_rate", "")).isdigit() else "?"),
            ("Duration", core.format_timecode(float(a.get("duration") or 0))),
        ]))
    else:
        out.append(("Audio stream", [("Audio", "none")]))

    out.append(("Container", [
        ("Format", _join(fmt.get("format_long_name") or fmt.get("format_name"))),
        ("Brand", _join(tags.get("major_brand"), tags.get("minor_version"), f"[{tags['compatible_brands']}]" if tags.get("compatible_brands") else "")),
        ("Duration", core.format_timecode(dur)),
        ("Overall bit rate", f"{int(fmt['bit_rate']) / 1e6:.2f} Mb/s" if str(fmt.get("bit_rate", "")).isdigit() else "?"),
        ("Streams", ", ".join(f"#{s.get('index')} {s.get('codec_type')} {s.get('codec_name', '')}" for s in probe.get("streams", [])) or "?"),
    ]))
    return out


def report(source: core.VideoSource, hashes: dict[str, str] | None = None) -> str:
    """Plain-text report of `sections` (plus hashes if given), for the clipboard or a file."""
    lines = [f"Video Frame Extractor metadata report, {datetime.now().astimezone():%Y-%m-%d %H:%M:%S %z}", ""]
    for title, rows in sections(source):
        lines.append(f"[{title}]")
        if title == "File" and hashes:
            rows = rows + [(k.upper().replace("SHA", "SHA-"), v) for k, v in hashes.items()]
        width = max(len(k) for k, _ in rows)
        lines += [f"  {k.ljust(width)}  {v}" for k, v in rows]
        lines.append("")
    return "\n".join(lines)
