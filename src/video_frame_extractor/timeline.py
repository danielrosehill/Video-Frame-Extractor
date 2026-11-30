"""Single-clip timeline: time ruler, audio waveform and playhead, editor-style.

Click or drag to scrub, wheel to scroll, Ctrl+wheel to zoom around the cursor, double-click
to fit the whole clip. While the playhead moves (playback, stepping) the view pages to keep it
visible. Zoomed in far enough, frame ticks appear on the ruler. Peaks come from
core.audio_peaks (PEAK_RATE per second); a clip without audio shows "no audio".
"""

from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import core

RULER_H = 18
TICK_STEPS = (1 / 25, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600)


class Timeline(QWidget):
    seekRequested = Signal(int)  # frame index

    def __init__(self, accent: QColor):
        super().__init__()
        self.accent = accent
        self.setMinimumHeight(84)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.fps = 25.0
        self.frames = 0
        self.position = 0  # frame index under the playhead
        self.peaks: np.ndarray | None = None
        self.peaks_state = "none"  # "none" (no clip) | "loading" | "ready" | "absent"
        self.pps = 0.0  # pixels per second; 0 = fit
        self.offset = 0.0  # seconds at the left edge
        self._hover_x: float | None = None
        self._dragging = False
        self.marks: dict[int, QColor] = {}  # frame index -> marker colour (annotated / saved frames)

    # -- model ------------------------------------------------------------------
    @property
    def duration(self) -> float:
        return self.frames / self.fps if self.fps else 0.0

    def set_clip(self, frames: int, fps: float) -> None:
        self.frames, self.fps = frames, fps or 25.0
        self.position, self.offset, self.pps = 0, 0.0, 0.0
        self.peaks, self.peaks_state = None, "loading"
        self.update()

    def set_peaks(self, peaks: np.ndarray | None) -> None:
        self.peaks = peaks
        self.peaks_state = "ready" if peaks is not None and len(peaks) else "absent"
        self.update()

    def set_marks(self, marks: dict[int, QColor]) -> None:
        """Frames to flag with a small triangle under the ruler (e.g. annotated, saved)."""
        self.marks = dict(marks)
        self.update()

    def set_position(self, frame: int) -> None:
        self.position = frame
        self._follow()
        self.update()

    # -- geometry ---------------------------------------------------------------
    def _pps(self) -> float:
        fit = self.width() / self.duration if self.duration else 1.0
        return max(self.pps, fit) if self.pps else fit

    def _x(self, t: float) -> float:
        return (t - self.offset) * self._pps()

    def _t(self, x: float) -> float:
        return self.offset + x / self._pps()

    def _clamp_offset(self) -> None:
        visible = self.width() / self._pps()
        self.offset = min(max(0.0, self.offset), max(0.0, self.duration - visible))

    def _follow(self) -> None:
        """Page the view so the playhead stays on screen."""
        if not self.pps:
            return
        t = self.position / self.fps
        visible = self.width() / self._pps()
        if t < self.offset or t > self.offset + visible * 0.95:
            self.offset = t - visible * 0.1
            self._clamp_offset()

    def zoom(self, factor: float, anchor_x: float | None = None) -> None:
        if not self.duration:
            return
        if anchor_x is None:  # keyboard/buttons: zoom around the playhead if on screen, else the centre
            px = self._x(self.position / self.fps)
            anchor_x = px if 0 <= px <= self.width() else self.width() / 2
        ax = anchor_x
        t = self._t(ax)
        fit = self.width() / self.duration
        new = min(max(self._pps() * factor, fit), self.fps * 40)  # at most 40 px per frame
        self.pps = 0.0 if new <= fit * 1.0001 else new
        self.offset = t - ax / self._pps()
        self._clamp_offset()
        self.update()

    def fit(self) -> None:
        self.pps, self.offset = 0.0, 0.0
        self.update()

    # -- input ------------------------------------------------------------------
    def _seek_x(self, x: float) -> None:
        if self.frames:
            f = int(round(self._t(x) * self.fps))
            self.seekRequested.emit(max(0, min(f, self.frames - 1)))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._seek_x(e.position().x())

    def mouseMoveEvent(self, e):
        self._hover_x = e.position().x()
        if self._dragging:
            self._seek_x(e.position().x())
        self.update()

    def mouseReleaseEvent(self, e):
        self._dragging = False

    def mouseDoubleClickEvent(self, e):
        self.fit()

    def leaveEvent(self, e):
        self._hover_x = None
        self.update()

    def wheelEvent(self, e):
        d = e.angleDelta()
        steps = (d.y() or d.x()) / 120
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.zoom(1.25**steps, e.position().x())
        else:
            self.offset -= steps * (self.width() / self._pps()) * 0.1
            self._clamp_offset()
            self.update()

    def resizeEvent(self, e):
        self._clamp_offset()
        super().resizeEvent(e)

    # -- painting ---------------------------------------------------------------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        w, h = self.width(), self.height()
        pal = self.palette()
        p.fillRect(0, 0, w, h, QColor(30, 30, 30))
        p.fillRect(0, 0, w, RULER_H, QColor(44, 44, 44))
        if not self.frames:
            return
        pps = self._pps()
        end_x = self._x(self.duration)
        if end_x < w:
            p.fillRect(QRectF(end_x, RULER_H, w - end_x, h - RULER_H), QColor(20, 20, 20))

        # ruler: pick the smallest step that leaves ~70 px between labels
        step = next((s for s in TICK_STEPS if s * pps >= 70), TICK_STEPS[-1])
        font = QFont(self.font())
        font.setPointSizeF(max(7.0, font.pointSizeF() * 0.8))
        p.setFont(font)
        p.setPen(QColor(150, 150, 150))
        t = math.floor(self.offset / step) * step
        while (x := self._x(t)) < w:
            if t >= 0:
                p.drawLine(QPointF(x, RULER_H - 6), QPointF(x, RULER_H))
                label = core.format_timecode(t)
                label = label[3:] if self.duration < 3600 else label
                label = label if step < 1 else label.split(".")[0]
                p.drawText(QPointF(x + 3, RULER_H - 6), label)
            t += step
        if pps / self.fps >= 6:  # frame ticks
            p.setPen(QColor(90, 90, 90))
            f = int(self.offset * self.fps)
            while (x := self._x(f / self.fps)) < w:
                p.drawLine(QPointF(x, RULER_H - 3), QPointF(x, RULER_H))
                f += 1

        # waveform
        mid = RULER_H + (h - RULER_H) / 2
        amp = (h - RULER_H) / 2 - 4
        wave = QColor(self.accent)
        wave.setAlpha(170)
        if self.peaks_state == "ready":
            n = len(self.peaks)
            path = QPainterPath()
            top, bottom = [], []
            for px in range(0, min(w, int(end_x) + 1)):
                a = int(self._t(px) * core.PEAK_RATE)
                b = max(a + 1, int(self._t(px + 1) * core.PEAK_RATE))
                if a >= n:
                    break
                v = float(self.peaks[max(a, 0):min(b, n)].max()) if b > 0 else 0.0
                v = min(1.0, v ** 0.7)  # lift quiet audio a little, like most editors
                top.append(QPointF(px, mid - v * amp))
                bottom.append(QPointF(px, mid + v * amp))
            if top:
                path.moveTo(top[0])
                for q in top[1:]:
                    path.lineTo(q)
                for q in reversed(bottom):
                    path.lineTo(q)
                path.closeSubpath()
                p.fillPath(path, wave)
        else:
            p.setPen(QPen(QColor(80, 80, 80), 1))
            p.drawLine(QPointF(0, mid), QPointF(min(w, end_x), mid))
            p.setPen(pal.placeholderText().color())
            text = {"loading": "reading audio…", "absent": "no audio"}.get(self.peaks_state, "")
            p.drawText(QRectF(0, RULER_H, w, h - RULER_H), Qt.AlignmentFlag.AlignCenter, text)

        # frame markers (annotated / saved frames)
        p.setPen(Qt.PenStyle.NoPen)
        for f, color in self.marks.items():
            mx = self._x(f / self.fps)
            if -6 <= mx <= w + 6:
                tri = QPainterPath()
                tri.moveTo(mx, RULER_H)
                tri.lineTo(mx - 5, RULER_H + 9)
                tri.lineTo(mx + 5, RULER_H + 9)
                tri.closeSubpath()
                p.fillPath(tri, color)

        # hover line and playhead
        if self._hover_x is not None and not self._dragging:
            p.setPen(QPen(QColor(255, 255, 255, 60), 1))
            p.drawLine(QPointF(self._hover_x, RULER_H), QPointF(self._hover_x, h))
        x = self._x(self.position / self.fps)
        p.setPen(QPen(self.accent, 2))
        p.drawLine(QPointF(x, 0), QPointF(x, h))
        p.setBrush(self.accent)
        p.setPen(Qt.PenStyle.NoPen)
        head = QPainterPath()
        head.moveTo(x - 6, 0)
        head.lineTo(x + 6, 0)
        head.lineTo(x, 8)
        head.closeSubpath()
        p.drawPath(head)
