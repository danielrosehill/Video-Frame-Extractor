"""Annotations burned into saved frames: arrow, ellipse, rectangle, filled box, blur, text.

No Qt here: the GUI previews by calling `render` on the frame on screen, so what is saved is
exactly what was shown, and the CLI / plugin skills can reuse it.

An annotation is a plain dict (it goes into manifest.json as is), coordinates in source pixels
of the full frame (after rotation), before any crop:

    {"kind": "arrow", "x1": 10, "y1": 20, "x2": 200, "y2": 120, "color": "#ff2020", "width": 6}
    {"kind": "text", ..., "text": "Crack in wall", "size": 36, "background": true}

kind: arrow (tail x1,y1 -> head x2,y2), ellipse, rect (outline), box (filled), blur, text.
For the box kinds (x1, y1)-(x2, y2) are opposite corners. Text sits at the top-left corner of
its box; the drawn label grows to fit the text, so `bounds()` is what was actually drawn.
"""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

KINDS = ("arrow", "ellipse", "rect", "box", "blur", "text")
LABELS = {"arrow": "Arrow", "ellipse": "Ellipse", "rect": "Rectangle", "box": "Filled box", "blur": "Blur", "text": "Text"}
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
)

try:  # Pillow draws real (Unicode, anti-aliased) text; without it OpenCV's Hershey font is used
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover
    Image = None


def bgr(color: str) -> tuple[int, int, int]:
    c = color.lstrip("#")
    return int(c[4:6], 16), int(c[2:4], 16), int(c[0:2], 16)


def rect(a: dict) -> tuple[int, int, int, int]:
    """Normalised (x, y, w, h) of the box between the two corners."""
    x, y = min(a["x1"], a["x2"]), min(a["y1"], a["y2"])
    return int(x), int(y), int(abs(a["x2"] - a["x1"])), int(abs(a["y2"] - a["y1"]))


@lru_cache(maxsize=32)
def _font(size: int):
    for p in FONT_CANDIDATES:
        if Path(p).is_file():
            return ImageFont.truetype(p, size)
    try:
        return ImageFont.load_default(size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def text_padding(size: int) -> int:
    return max(2, size // 4)


def text_rect(a: dict) -> tuple[int, int, int, int]:
    """Where a text annotation is drawn, background included: (x, y, w, h)."""
    size = int(a.get("size", 32))
    pad = text_padding(size)
    text = a.get("text") or " "
    x, y, _, _ = rect(a)
    if Image is not None:
        l, t, r, b = ImageDraw.Draw(Image.new("RGB", (1, 1))).multiline_textbbox((0, 0), text, font=_font(size))
        w, h = r, max(b, size)
    else:
        scale = size / 30
        (w, h), base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, max(1, size // 15))
        h += base
    return x, y, int(w + 2 * pad), int(h + 2 * pad)


def bounds(a: dict) -> tuple[int, int, int, int]:
    """Area the annotation covers on the image (for selection and hit testing)."""
    if a["kind"] == "text":
        return text_rect(a)
    x, y, w, h = rect(a)
    m = int(a.get("width", 4)) // 2 + (int(a.get("width", 4)) * 2 if a["kind"] == "arrow" else 0)
    return x - m, y - m, w + 2 * m, h + 2 * m


def default_text_size(box_h: int) -> int:
    """Font size for a text box dragged to box_h pixels tall (T-15: size follows the box)."""
    return max(10, int(box_h * 0.6))


def _arrow(img: np.ndarray, a: dict) -> None:
    color, w = bgr(a["color"]), max(1, int(a.get("width", 6)))
    p1, p2 = np.array([a["x1"], a["y1"]], float), np.array([a["x2"], a["y2"]], float)
    d = p2 - p1
    length = float(np.hypot(*d))
    if length < 1:
        return
    u = d / length
    head = min(max(w * 4.5, 14.0), length * 0.6)
    base = p2 - u * head
    n = np.array([-u[1], u[0]])
    tri = np.array([p2, base + n * head * 0.55, base - n * head * 0.55], np.int32)
    cv2.line(img, tuple(p1.astype(int)), tuple((p2 - u * head * 0.8).astype(int)), color, w, cv2.LINE_AA)
    cv2.fillPoly(img, [tri], color, cv2.LINE_AA)


def _blur(img: np.ndarray, a: dict) -> None:
    """Pixelate then soften: strong enough to hide faces and plates, and not reversible like a light blur."""
    x, y, w, h = rect(a)
    H, W = img.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return
    roi = img[y0:y1, x0:x1]
    cell = max(6, min(x1 - x0, y1 - y0) // 8)
    small = cv2.resize(roi, (max(1, (x1 - x0) // cell), max(1, (y1 - y0) // cell)), interpolation=cv2.INTER_AREA)
    big = cv2.resize(small, (x1 - x0, y1 - y0), interpolation=cv2.INTER_LINEAR)
    k = max(3, (cell // 2) | 1)
    img[y0:y1, x0:x1] = cv2.GaussianBlur(big, (k, k), 0)


def _text_pil(img: np.ndarray, texts: list[dict]) -> np.ndarray:
    pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil)
    for a in texts:
        size = int(a.get("size", 32))
        pad = text_padding(size)
        x, y, w, h = text_rect(a)
        if a.get("background", True):
            draw.rectangle([x, y, x + w - 1, y + h - 1], fill=(255, 255, 255))
        if a.get("text"):
            draw.multiline_text((x + pad, y + pad), a["text"], font=_font(size), fill=a.get("color", "#000000"))
    return cv2.cvtColor(np.asarray(pil), cv2.COLOR_RGB2BGR)


def _text_cv(img: np.ndarray, a: dict) -> None:
    size = int(a.get("size", 32))
    pad = text_padding(size)
    x, y, w, h = text_rect(a)
    if a.get("background", True):
        cv2.rectangle(img, (x, y), (x + w - 1, y + h - 1), (255, 255, 255), -1)
    scale, thick = size / 30, max(1, size // 15)
    cv2.putText(img, a.get("text", ""), (x + pad, y + h - pad - cv2.getTextSize("g", cv2.FONT_HERSHEY_SIMPLEX, scale, thick)[1]),
                cv2.FONT_HERSHEY_SIMPLEX, scale, bgr(a.get("color", "#000000")), thick, cv2.LINE_AA)


def render(img: np.ndarray, anns: list[dict]) -> np.ndarray:
    """Return a copy of the BGR frame with `anns` drawn in order (later ones on top).
    Blur regions are applied first, so marks drawn over a blurred area stay sharp."""
    if not anns:
        return img
    out = img.copy()
    for a in anns:
        if a["kind"] == "blur":
            _blur(out, a)
    pending_text: list[dict] = []

    def flush():
        nonlocal out
        if pending_text:
            if Image is not None:
                out = _text_pil(out, pending_text)
            else:
                for t in pending_text:
                    _text_cv(out, t)
            pending_text.clear()

    for a in anns:
        kind = a["kind"]
        if kind == "blur":
            continue
        if kind == "text":
            pending_text.append(a)
            continue
        flush()
        color, w = bgr(a.get("color", "#ff2020")), max(1, int(a.get("width", 6)))
        x, y, rw, rh = rect(a)
        if kind == "arrow":
            _arrow(out, a)
        elif kind == "ellipse":
            cv2.ellipse(out, (x + rw // 2, y + rh // 2), (max(1, rw // 2), max(1, rh // 2)), 0, 0, 360, color, w, cv2.LINE_AA)
        elif kind == "rect":
            cv2.rectangle(out, (x, y), (x + rw, y + rh), color, w, cv2.LINE_AA)
        elif kind == "box":
            cv2.rectangle(out, (x, y), (x + rw, y + rh), color, -1)
    flush()
    return out


def describe(a: dict) -> str:
    """One line for lists and logs."""
    x, y, w, h = rect(a)
    if a["kind"] == "text":
        return f'Text "{a.get("text", "")}" {a.get("size", 32)} px'
    if a["kind"] == "arrow":
        ang = math.degrees(math.atan2(a["y2"] - a["y1"], a["x2"] - a["x1"]))
        return f"Arrow to ({int(a['x2'])}, {int(a['y2'])}), {ang:.0f}°"
    return f"{LABELS[a['kind']]} {w}×{h} at ({x}, {y})"
