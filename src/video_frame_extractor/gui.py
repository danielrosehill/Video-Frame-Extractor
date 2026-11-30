"""PySide6 GUI: open a video, scrub frame-accurately, zoom/pan, magnifier loupe,
crop with aspect presets, save the current frame or crop, run batch extractions."""

from __future__ import annotations

import argparse
import sys
import threading
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QShortcut,
    QTransform,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import __version__, core, demo, projects, recent
from .timeline import Timeline

try:  # playback is optional: without Qt Multimedia the app still scrubs and saves
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
except ImportError:  # pragma: no cover
    QMediaPlayer = None

VIDEO_FILTER = "Video files (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.mts *.ts *.wmv *.flv *.3gp);;All files (*)"
ACCENT = QColor(255, 204, 0)


def bgr_to_qimage(frame: np.ndarray) -> QImage:
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    return QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888).copy()


# ---------------------------------------------------------------------------
class Loupe(QLabel):
    """Square magnifier that follows the cursor; nearest-neighbour so source
    pixels stay visible as pixels."""

    SIZE = 300

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setStyleSheet("border: 2px solid #ffcc00; background: black;")
        self.factor = 4.0
        self.hide()

    def render_at(self, image: QImage, scene_pos: QPointF) -> None:
        src = self.SIZE / self.factor
        rect = QRectF(scene_pos.x() - src / 2, scene_pos.y() - src / 2, src, src).toAlignedRect()
        crop = QImage(rect.size(), QImage.Format.Format_RGB888)
        crop.fill(Qt.GlobalColor.black)
        p = QPainter(crop)
        p.drawImage(QPoint(0, 0), image, rect)
        p.end()
        pm = QPixmap.fromImage(
            crop.scaled(self.SIZE, self.SIZE, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation)
        )
        p = QPainter(pm)
        p.setPen(QPen(QColor(255, 204, 0, 180), 1))
        c = self.SIZE // 2
        for a, b, x, y in ((-12, -4, 1, 0), (4, 12, 1, 0), (-12, -4, 0, 1), (4, 12, 0, 1)):
            p.drawLine(c + a * x, c + a * y, c + b * x, c + b * y)
        p.end()
        self.setPixmap(pm)


class FrameView(QGraphicsView):
    """Zoom (wheel, around cursor), pan (drag), fit / 1:1, loupe, crop rectangle."""

    zoomChanged = Signal(float)
    cursorPixel = Signal(int, int)
    cropChanged = Signal(object)  # core.Crop | None

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.item = QGraphicsPixmapItem()
        self.item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.scene().addItem(self.item)
        self.shade = QGraphicsPathItem()
        self.shade.setBrush(QBrush(QColor(0, 0, 0, 140)))
        self.shade.setPen(Qt.PenStyle.NoPen)
        self.scene().addItem(self.shade)
        self.crop_item = QGraphicsRectItem()
        pen = QPen(ACCENT, 0, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        pen.setWidth(2)
        self.crop_item.setPen(pen)
        self.scene().addItem(self.crop_item)
        self.setBackgroundBrush(QColor(24, 24, 24))
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.viewport().setMouseTracking(True)
        self.image: QImage | None = None
        self.fit_mode = True
        self.loupe = Loupe(self.viewport())
        self.loupe_on = False
        self._last_pos: QPoint | None = None
        # crop state
        self.crop_mode = False
        self.aspect: tuple[float, float] | None = None
        self.crop: QRectF | None = None
        self._drag: tuple[str, QPointF, QRectF | None] | None = None  # (kind, anchor, rect at start)

    # -- image / zoom ------------------------------------------------------
    def set_image(self, image: QImage) -> None:
        first = self.image is None or image.size() != self.image.size()
        self.image = image
        self.item.setPixmap(QPixmap.fromImage(image))
        self.scene().setSceneRect(QRectF(image.rect()))
        if first:
            self.set_crop(None)
        if first or self.fit_mode:
            self.fit()
        self._update_loupe()

    def zoom(self) -> float:
        return self.transform().m11()

    def fit(self) -> None:
        if self.image is None:
            return
        self.fit_mode = True
        self.fitInView(self.item, Qt.AspectRatioMode.KeepAspectRatio)
        self.zoomChanged.emit(self.zoom())

    def set_zoom(self, z: float) -> None:
        self.fit_mode = False
        z = max(0.02, min(z, 64.0))
        self.setTransform(self.transform().fromScale(z, z))
        self.zoomChanged.emit(self.zoom())

    def wheelEvent(self, e):
        if self.image is None:
            return
        steps = e.angleDelta().y() / 120
        if e.modifiers() & Qt.KeyboardModifier.ShiftModifier and self.loupe_on:
            self.loupe.factor = max(1.5, min(self.loupe.factor * (1.25**steps), 32.0))
            self._update_loupe()
            self.zoomChanged.emit(self.zoom())
            return
        self.fit_mode = False
        f = 1.25**steps
        if 0.02 <= self.zoom() * f <= 64:
            self.scale(f, f)
        self.zoomChanged.emit(self.zoom())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.fit_mode:
            self.fit()

    # -- keyboard zoom / pan / crop nudge ---------------------------------------
    def zoom_by(self, f: float) -> None:
        """Zoom by factor f around the centre of the view (keyboard and buttons)."""
        if self.image is None or not 0.02 <= self.zoom() * f <= 64:
            return
        self.fit_mode = False
        old = self.transformationAnchor()
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.scale(f, f)
        self.setTransformationAnchor(old)
        self.zoomChanged.emit(self.zoom())

    def pan(self, dx: float, dy: float) -> None:
        """Pan by a fraction of the visible area (dx=-0.125 moves the view left by 1/8 of its width)."""
        h, v = self.horizontalScrollBar(), self.verticalScrollBar()
        h.setValue(h.value() + round(dx * self.viewport().width()))
        v.setValue(v.value() + round(dy * self.viewport().height()))
        self._update_loupe()

    def visible_rect(self) -> QRectF:
        """The part of the image currently on screen, in source pixels."""
        r = self.mapToScene(self.viewport().rect()).boundingRect()
        return r.intersected(self._bounds())

    def crop_to_view(self) -> None:
        """Set the crop to what is on screen (shrunk to the aspect preset if one is set)."""
        if self.image is None:
            return
        self.set_crop(self.visible_rect())
        if self.aspect:
            self.set_aspect(self.aspect)

    def nudge_crop(self, dx: int, dy: int) -> None:
        """Move the crop rectangle by (dx, dy) source pixels, kept inside the image."""
        if self.crop is not None:
            self.set_crop(self._fit_inside(self.crop.translated(dx, dy)))

    # -- crop --------------------------------------------------------------
    def set_crop_mode(self, on: bool) -> None:
        self.crop_mode = on
        self.setDragMode(QGraphicsView.DragMode.NoDrag if on else QGraphicsView.DragMode.ScrollHandDrag)
        self.viewport().setCursor(Qt.CursorShape.CrossCursor if on else Qt.CursorShape.OpenHandCursor)

    def set_aspect(self, aspect: tuple[float, float] | None) -> None:
        self.aspect = aspect
        if self.crop is not None and aspect:
            c = self.crop.center()
            w, h = self.crop.width(), self.crop.height()
            r = aspect[0] / aspect[1]
            if w / h > r:
                w = h * r
            else:
                h = w / r
            self.set_crop(self._fit_inside(QRectF(c.x() - w / 2, c.y() - h / 2, w, h)))

    def set_crop(self, rect: QRectF | None) -> None:
        if rect is not None and (rect.width() < 2 or rect.height() < 2):
            rect = None
        if rect is not None:
            rect = QRectF(round(rect.x()), round(rect.y()), round(rect.width()), round(rect.height()))
        self.crop = rect
        self.crop_item.setRect(rect or QRectF())
        self.crop_item.setVisible(rect is not None)
        path = QPainterPath()
        if rect is not None and self.image is not None:
            path.addRect(QRectF(self.image.rect()))
            path.addRect(rect)
        self.shade.setPath(path)
        self.cropChanged.emit(self.crop_tuple())

    def crop_tuple(self) -> core.Crop | None:
        if self.crop is None:
            return None
        r = self.crop
        return int(r.x()), int(r.y()), int(r.width()), int(r.height())

    def _bounds(self) -> QRectF:
        return QRectF(self.image.rect()) if self.image else QRectF()

    def _fit_inside(self, r: QRectF) -> QRectF:
        """Shrink (keeping aspect) then shift r so it lies inside the image."""
        b = self._bounds()
        s = min(1.0, b.width() / r.width(), b.height() / r.height())
        r = QRectF(r.x(), r.y(), r.width() * s, r.height() * s)
        r.moveLeft(max(b.left(), min(r.left(), b.right() - r.width())))
        r.moveTop(max(b.top(), min(r.top(), b.bottom() - r.height())))
        return r

    def _rect_from_drag(self, a: QPointF, p: QPointF) -> QRectF:
        b = self._bounds()
        p = QPointF(max(b.left(), min(p.x(), b.right())), max(b.top(), min(p.y(), b.bottom())))
        dx, dy = p.x() - a.x(), p.y() - a.y()
        if self.aspect:
            r = self.aspect[0] / self.aspect[1]
            w, h = abs(dx), abs(dy)
            if h == 0 or w / h > r:
                w = h * r
            else:
                h = w / r
            dx = w if dx >= 0 else -w
            dy = h if dy >= 0 else -h
        return QRectF(a, QPointF(a.x() + dx, a.y() + dy)).normalized()

    # -- mouse -------------------------------------------------------------
    def mousePressEvent(self, e):
        if self.crop_mode and self.image is not None and e.button() == Qt.MouseButton.LeftButton:
            sp = self.mapToScene(e.position().toPoint())
            if self.crop is not None and self.crop.contains(sp):
                self._drag = ("move", sp, QRectF(self.crop))
                self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            else:
                b = self._bounds()
                sp = QPointF(max(b.left(), min(sp.x(), b.right())), max(b.top(), min(sp.y(), b.bottom())))
                self._drag = ("new", sp, None)
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        self._last_pos = e.position().toPoint()
        if self._drag:
            kind, anchor, start = self._drag
            sp = self.mapToScene(self._last_pos)
            if kind == "move":
                r = QRectF(start)
                r.translate(sp - anchor)
                self.set_crop(self._fit_inside(r))
            else:
                self.set_crop(self._rect_from_drag(anchor, sp))
        else:
            super().mouseMoveEvent(e)
        self._update_loupe()

    def mouseReleaseEvent(self, e):
        if self._drag:
            self._drag = None
            self.viewport().setCursor(Qt.CursorShape.CrossCursor)
            return
        super().mouseReleaseEvent(e)

    def leaveEvent(self, e):
        self.loupe.hide()
        super().leaveEvent(e)

    # -- loupe -------------------------------------------------------------
    def toggle_loupe(self) -> bool:
        self.loupe_on = not self.loupe_on
        if not self.loupe_on:
            self.loupe.hide()
        self._update_loupe()
        return self.loupe_on

    def _update_loupe(self) -> None:
        if self.image is None or self._last_pos is None:
            return
        sp = self.mapToScene(self._last_pos)
        if self.image.rect().contains(sp.toPoint()):
            self.cursorPixel.emit(int(sp.x()), int(sp.y()))
        if not self.loupe_on:
            return
        self.loupe.render_at(self.image, sp)
        s = Loupe.SIZE
        x, y = self._last_pos.x() + 24, self._last_pos.y() + 24
        vw, vh = self.viewport().width(), self.viewport().height()
        if x + s > vw:
            x = self._last_pos.x() - 24 - s
        if y + s > vh:
            y = self._last_pos.y() - 24 - s
        self.loupe.move(max(0, x), max(0, y))
        self.loupe.show()


# ---------------------------------------------------------------------------
class PeaksLoader(QObject):
    """Reads waveform peaks off the GUI thread; result carries the path so stale ones are dropped."""

    done = Signal(str, object)  # path, np.ndarray | None

    def load(self, path: Path) -> None:
        threading.Thread(target=lambda: self.done.emit(str(path), core.audio_peaks(path)), daemon=True).start()


class BatchWorker(QObject):
    progress = Signal(int, int)
    finished = Signal(str, int, str)  # out_dir, count, error

    def __init__(self, path: Path, kwargs: dict):
        super().__init__()
        self.path, self.kwargs = path, kwargs
        self.cancelled = False

    def run(self):
        try:
            src = core.VideoSource(self.path)  # own decoder, independent of the viewer
            try:
                out, files = core.run_batch(src, progress=self._progress, **self.kwargs)
            finally:
                src.close()
            self.finished.emit(str(out), len(files), "")
        except Exception as exc:  # surfaced in the GUI
            self.finished.emit("", 0, str(exc))

    def _progress(self, done, total):
        self.progress.emit(done, total)
        return not self.cancelled


def _button(text: str, slot, tip: str = "", checkable: bool = False) -> QPushButton:
    b = QPushButton(text)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCheckable(checkable)
    b.clicked.connect(slot)
    if tip:
        b.setToolTip(tip)
    return b


class MainWindow(QMainWindow):
    def __init__(self, video: str | None = None, out_dir: str | None = None, start: str | None = None):
        super().__init__()
        self.setWindowTitle("Video Frame Extractor")
        self.resize(1400, 900)
        self.setAcceptDrops(True)
        self.source: core.VideoSource | None = None
        self.index = 0
        self.custom_out: Path | None = Path(out_dir).resolve() if out_dir else None
        self._pending: int | None = None
        self._thread: QThread | None = None
        self._worker: BatchWorker | None = None
        self._frame: np.ndarray | None = None  # BGR frame on screen, for the recent-clip thumbnail
        self.settings = projects.load_settings()
        p = Path(self.settings.project) if self.settings.project else None
        self.project: Path | None = p if p and projects.is_project(p) else None

        self.view = FrameView()
        self.view.zoomChanged.connect(self._show_zoom)
        self.view.cursorPixel.connect(lambda x, y: self.pixel_label.setText(f"px {x},{y}"))
        self.view.cropChanged.connect(self._crop_changed)

        # -- bottom transport bar -----------------------------------------
        self.timeline = Timeline(ACCENT)
        self.timeline.setToolTip("Click or drag to scrub · wheel: scroll · Ctrl+wheel: zoom · double-click: whole clip")
        self.timeline.seekRequested.connect(self._slider_moved)
        self.peaks_loader = PeaksLoader(self)
        self.peaks_loader.done.connect(self._peaks_loaded)
        self._setup_player()
        self.decode_timer = QTimer(self, singleShot=True, interval=30)
        self.decode_timer.timeout.connect(self._decode_pending)
        self.frame_spin = QSpinBox()
        self.frame_spin.setKeyboardTracking(False)
        self.frame_spin.valueChanged.connect(self.goto)
        self.time_edit = QLineEdit()
        self.time_edit.setFixedWidth(110)
        self.time_edit.setToolTip("Type a time (HH:MM:SS.mmm, MM:SS, seconds) or f<frame> and press Enter")
        self.time_edit.returnPressed.connect(self._time_entered)
        # Hand focus back to the frame view once a value is entered, or the zoom/pan
        # keys (+ - I J K L) would be typed into the box instead.
        self.frame_spin.editingFinished.connect(lambda: self.view.setFocus())
        self.time_edit.returnPressed.connect(lambda: self.view.setFocus())
        self.total_label = QLabel("")
        self.zoom_label = QLabel("")
        self.pixel_label = QLabel("")

        nav = QHBoxLayout()
        nav.addWidget(_button("Open…", self.open_dialog, "Ctrl+O, or drop a video on the window"))
        nav.addSpacing(12)
        self.play_btn = _button("▶ Play", self.toggle_play, "Space · pausing lands on the exact frame")
        self.play_btn.setMinimumWidth(90)
        self.mute_btn = _button("Mute", self.toggle_mute, "Ctrl+M · mute playback audio", True)
        nav.addWidget(self.play_btn)
        nav.addWidget(self.mute_btn)
        nav.addSpacing(12)
        nav.addWidget(_button("−10 s", lambda: self.step_seconds(-10), "Ctrl+Left"))
        nav.addWidget(_button("−1 s", lambda: self.step_seconds(-1), "Shift+Left"))
        nav.addWidget(_button("◀ −1", lambda: self.step(-1), "Left"))
        nav.addWidget(_button("+1 ▶", lambda: self.step(1), "Right"))
        nav.addWidget(_button("+1 s", lambda: self.step_seconds(1), "Shift+Right"))
        nav.addWidget(_button("+10 s", lambda: self.step_seconds(10), "Ctrl+Right"))
        nav.addSpacing(12)
        nav.addWidget(QLabel("Frame"))
        nav.addWidget(self.frame_spin)
        nav.addWidget(self.total_label)
        nav.addSpacing(12)
        nav.addWidget(QLabel("Time"))
        nav.addWidget(self.time_edit)
        nav.addStretch()

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.stack = QStackedWidget()
        self.welcome = self._welcome_page()
        self.stack.addWidget(self.welcome)
        self.stack.addWidget(self.view)
        ll.addWidget(self.stack, 1)
        ll.addWidget(self.timeline)
        ll.addLayout(nav)

        # -- sidebar: Save -------------------------------------------------
        self.save_btn = _button("Save frame", self.save_current, "S: the whole frame at source resolution")
        self.save_btn.setStyleSheet("font-weight: bold; padding: 6px;")
        self.save_crop_btn = _button("Save crop", self.save_crop, "Shift+S: only the crop rectangle")
        self.save_crop_btn.setStyleSheet("font-weight: bold; padding: 6px;")
        self.format_combo = QComboBox()
        self.format_combo.addItems(["png", "jpg", "tiff"])
        self.format_combo.setToolTip("png/tiff are lossless; jpg is quality 95")
        self.out_label = QLabel()
        self.out_label.setWordWrap(True)
        self.out_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.out_label.setStyleSheet("color: palette(placeholder-text);")
        save_box = QGroupBox("Save")
        sg = QGridLayout(save_box)
        sg.addWidget(self.save_btn, 0, 0)
        sg.addWidget(self.save_crop_btn, 0, 1)
        sg.addWidget(QLabel("Format"), 1, 0)
        sg.addWidget(self.format_combo, 1, 1)
        sg.addWidget(_button("Output folder…", self.choose_out), 2, 0)
        sg.addWidget(_button("Open folder", self.open_out), 2, 1)
        sg.addWidget(_button("Use default folder", self.reset_out, "<video>_frames/<mode>/ next to the video"), 3, 0, 1, 2)
        sg.addWidget(self.out_label, 4, 0, 1, 2)
        self.save_view_btn = _button("Save view", self.save_view,
                                     "Ctrl+Enter · save exactly the zoomed-in part on screen")
        self.save_view_btn.setStyleSheet("font-weight: bold; padding: 6px;")
        sg.addWidget(self.save_view_btn, 5, 0, 1, 2)
        self.overlay_chk = QCheckBox("Evidence caption (E)")
        self.overlay_chk.setToolTip(
            "Adds a strip under each saved image: file, frame / total, time into clip, recording time,\n"
            "crop region, source SHA-256 and extraction time. Recorded in manifest.json.")
        self.overlay_chk.setChecked(self.settings.overlay)
        self.overlay_chk.toggled.connect(self._overlay_toggled)
        sg.addWidget(self.overlay_chk, 6, 0, 1, 2)

        # -- sidebar: View -------------------------------------------------
        self.loupe_btn = _button("Magnifier", self.toggle_loupe, "M · Shift+wheel changes magnification", True)
        view_box = QGroupBox("View")
        vg = QGridLayout(view_box)
        vg.addWidget(_button("Fit", self.view.fit, "F"), 0, 0)
        vg.addWidget(_button("1:1", lambda: self.view.set_zoom(1.0), "1 · one screen pixel per source pixel"), 0, 1)
        vg.addWidget(_button("Zoom −", lambda: self.view.zoom_by(1 / 1.25), "−"), 1, 0)
        vg.addWidget(_button("Zoom +", lambda: self.view.zoom_by(1.25), "+ or ="), 1, 1)
        vg.addWidget(self.loupe_btn, 2, 0, 1, 2)
        hint = QLabel("Wheel or + / −: zoom · drag or I J K L: pan (Shift: bigger steps)")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: palette(placeholder-text);")
        vg.addWidget(hint, 3, 0, 1, 2)

        # -- sidebar: Crop -------------------------------------------------
        self.crop_btn = _button("Draw crop", self.toggle_crop_mode, "C · drag on the image; drag inside to move", True)
        self.aspect_combo = QComboBox()
        for name in core.ASPECT_PRESETS:
            self.aspect_combo.addItem(name)
        self.aspect_combo.setToolTip("Free, the clip's own ratio, or a standard ratio")
        self.aspect_combo.currentTextChanged.connect(self._aspect_changed)
        self.crop_label = QLabel("No crop")
        self.batch_crop_chk = QCheckBox("Apply crop to batches")
        crop_box = QGroupBox("Crop")
        cg = QGridLayout(crop_box)
        cg.addWidget(self.crop_btn, 0, 0)
        cg.addWidget(_button("Clear", lambda: self.view.set_crop(None), "Esc"), 0, 1)
        cg.addWidget(QLabel("Aspect"), 1, 0)
        cg.addWidget(self.aspect_combo, 1, 1)
        cg.addWidget(_button("Crop to view", self.view.crop_to_view,
                             "V · crop to what is on screen: zoom and pan to frame it, then Shift+S"), 2, 0, 1, 2)
        cg.addWidget(self.crop_label, 3, 0, 1, 2)
        cg.addWidget(self.batch_crop_chk, 4, 0, 1, 2)

        # -- sidebar: Batch ------------------------------------------------
        self.mode_combo = QComboBox()
        for key, label in core.BATCH_MODES.items():
            self.mode_combo.addItem(label, key)
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.value_spin = QDoubleSpinBox()
        self.value_spin.setRange(0.01, 1e7)
        self.value_spin.setValue(10)
        self.start_spin = QSpinBox()
        self.end_spin = QSpinBox()
        self.seed_spin = QSpinBox()
        self.seed_spin.setRange(-1, 2**31 - 1)
        self.seed_spin.setValue(-1)
        self.seed_spin.setSpecialValueText("random")
        self.count_label = QLabel("")
        for w in (self.value_spin, self.start_spin, self.end_spin):
            w.valueChanged.connect(self._update_count)
        self.run_btn = _button("Run batch", self.run_batch)
        self.cancel_btn = _button("Cancel", self.cancel_batch)
        self.cancel_btn.setEnabled(False)
        self.progress = QProgressBar()
        batch_box = QGroupBox("Batch extract")
        form = QFormLayout(batch_box)
        form.addRow(self.mode_combo)
        self.value_label = QLabel()
        form.addRow(self.value_label, self.value_spin)
        s_row = QHBoxLayout()
        s_row.addWidget(self.start_spin, 1)
        s_row.addWidget(_button("current", lambda: self.start_spin.setValue(self.index), "Set to the current frame"))
        e_row = QHBoxLayout()
        e_row.addWidget(self.end_spin, 1)
        e_row.addWidget(_button("current", lambda: self.end_spin.setValue(self.index), "Set to the current frame"))
        form.addRow("From frame", s_row)
        form.addRow("To frame", e_row)
        self.seed_row_label = QLabel("Seed")
        form.addRow(self.seed_row_label, self.seed_spin)
        run_row = QHBoxLayout()
        run_row.addWidget(self.run_btn)
        run_row.addWidget(self.cancel_btn)
        form.addRow(run_row)
        form.addRow(self.progress)
        form.addRow(self.count_label)

        def page(*boxes):
            w = QWidget()
            pl = QVBoxLayout(w)
            for b in boxes:
                pl.addWidget(b)
            pl.addStretch()
            sc = QScrollArea()
            sc.setWidget(w)
            sc.setWidgetResizable(True)
            sc.setFrameShape(QScrollArea.Shape.NoFrame)
            sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            return sc

        self.meta_tree = QTreeWidget()
        self.meta_tree.setHeaderLabels(["Field", "Value"])
        self.meta_tree.setColumnWidth(0, 130)
        self.meta_tree.setAlternatingRowColors(True)
        self.sha_timer = QTimer(self, interval=500)
        self.sha_timer.timeout.connect(self._poll_sha)
        scroll = QTabWidget()
        scroll.addTab(page(save_box, view_box, crop_box), "Frame")
        scroll.addTab(page(batch_box), "Batch")
        scroll.addTab(self.meta_tree, "Metadata")
        scroll.setFixedWidth(340)
        self.side_tabs = scroll

        central = QWidget()
        lay = QHBoxLayout(central)
        lay.addWidget(left, 1)
        lay.addWidget(scroll)
        self.setCentralWidget(central)
        self.statusBar().addPermanentWidget(self.pixel_label)
        self.statusBar().addPermanentWidget(self.zoom_label)

        keys = {
            "Left": lambda: self.step(-1),
            ",": lambda: self.step(-1),
            "Right": lambda: self.step(1),
            ".": lambda: self.step(1),
            "Shift+Left": lambda: self.step_seconds(-1),
            "Shift+Right": lambda: self.step_seconds(1),
            "Ctrl+Left": lambda: self.step_seconds(-10),
            "Ctrl+Right": lambda: self.step_seconds(10),
            "Home": lambda: self.goto(0),
            "End": lambda: self.goto(10**9),
            "S": self.save_current,
            "Shift+S": self.save_crop,
            "C": self.toggle_crop_mode,
            "Esc": lambda: self.view.set_crop(None),
            "M": self.toggle_loupe,
            "F": self.view.fit,
            "1": lambda: self.view.set_zoom(1.0),
            "Ctrl+O": self.open_dialog,
            # zoom around the view centre
            "+": lambda: self.view.zoom_by(1.25),
            "=": lambda: self.view.zoom_by(1.25),
            "Ctrl+=": lambda: self.view.zoom_by(1.25),
            "-": lambda: self.view.zoom_by(1 / 1.25),
            "Ctrl+-": lambda: self.view.zoom_by(1 / 1.25),
            # crop to the visible area
            "V": self.view.crop_to_view,
            "Space": self.toggle_play,
            "Ctrl+Return": self.save_view,
            "Ctrl+Enter": self.save_view,
            "E": lambda: self.overlay_chk.toggle(),
            "Ctrl+M": lambda: self.mute_btn.click(),
        }
        # pan the view: I J K L (arrows stay on frame stepping), Alt+arrows as aliases;
        # Shift = half a screen. Ctrl+I J K L nudge the crop 10 px, Ctrl+Shift 1 px.
        for key, alt, (dx, dy) in (("I", "Up", (0, -1)), ("J", "Left", (-1, 0)), ("K", "Down", (0, 1)), ("L", "Right", (1, 0))):
            keys[key] = lambda dx=dx, dy=dy: self.view.pan(dx / 8, dy / 8)
            keys[f"Alt+{alt}"] = keys[key]
            keys[f"Shift+{key}"] = lambda dx=dx, dy=dy: self.view.pan(dx / 2, dy / 2)
            keys[f"Alt+Shift+{alt}"] = keys[f"Shift+{key}"]
            keys[f"Ctrl+{key}"] = lambda dx=dx, dy=dy: self.view.nudge_crop(dx * 10, dy * 10)
            keys[f"Ctrl+Shift+{key}"] = lambda dx=dx, dy=dy: self.view.nudge_crop(dx, dy)
        for seq, fn in keys.items():
            QShortcut(QKeySequence(seq), self, activated=fn)

        self._set_enabled(False)
        self._mode_changed()
        self._build_menus()
        self._crop_changed(None)
        self._update_out_label()
        if video:
            self.load(video)
            if start and self.source:
                self.goto(self._parse_position(start))

    # -- welcome and menus ----------------------------------------------------
    def _welcome_page(self) -> QWidget:
        """Shown in place of the frame view until a video is opened."""
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.addStretch()
        title = QLabel("<h2>Video Frame Extractor</h2>")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text = QLabel(
            "Step through a video frame by frame, zoom and magnify, crop, and save the frames you need.<br>"
            "Open a video, drop one on this window, or try the demo clip."
        )
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text.setWordWrap(True)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(_button("Open video…", self.open_dialog, "Ctrl+O"))
        self.demo_btn = _button("Open demo clip", lambda: self.open_demo("landscape"), "A 15 s 16:9 walkthrough bundled with the app")
        row.addWidget(self.demo_btn)
        row.addStretch()
        portrait = QLabel('<a href="portrait">or try the portrait phone clip</a>')
        portrait.setAlignment(Qt.AlignmentFlag.AlignCenter)
        portrait.linkActivated.connect(lambda _: self.open_demo("portrait"))
        has_demo = demo.find("landscape") is not None
        self.demo_btn.setVisible(has_demo)
        portrait.setVisible(demo.find("portrait") is not None)
        for w in (title, text):
            lay.addWidget(w)
        lay.addLayout(row)
        lay.addWidget(portrait)
        lay.addSpacing(24)
        self.recent_row = QHBoxLayout()
        lay.addLayout(self.recent_row)
        lay.addStretch()
        self._refresh_recent()
        return page

    def _recent_card(self, title: str, entry: recent.Entry, slot) -> QToolButton:
        """A clickable thumbnail card for the home page ("Open last clip")."""
        b = QToolButton()
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        b.setIconSize(QSize(240, 135))
        b.setAutoRaise(False)
        if entry.thumb and Path(entry.thumb).is_file():
            b.setIcon(QIcon(QPixmap(entry.thumb)))
        detail = f"frame {entry.position}" if entry.position else ""
        b.setText(f"{title}\n{entry.name}" + (f"\n{detail}" if detail else ""))
        b.setToolTip(entry.path)
        b.clicked.connect(slot)
        return b

    def _refresh_recent(self):
        """Rebuild the File ▸ Open Recent Clip menu and the home page's last-clip card."""
        while self.recent_row.count():
            item = self.recent_row.takeAt(0)
            if item.widget():
                item.widget().setParent(None)
        self.recent_row.addStretch()
        clip = recent.last("clips")
        if clip:
            self.recent_row.addWidget(self._recent_card("Open last clip", clip, lambda: self.open_recent_clip(clip.path)))
        last_proj = next((p for p in projects.list_projects(self.settings.base)), None)
        if last_proj:
            entry = recent.get("projects", last_proj) or recent.Entry(str(last_proj), 0)
            card = self._recent_card("Open last project", entry, lambda: self.open_project(last_proj, open_clip=True))
            card.setText(f"Open last project\n{projects.name(last_proj)}")
            self.recent_row.addWidget(card)
        self.recent_row.addStretch()
        if hasattr(self, "project_menu"):
            self.project_menu.clear()
            for p in projects.list_projects(self.settings.base)[:10]:
                a = self.project_menu.addAction(projects.name(p), lambda p=p: self.open_project(p, open_clip=True))
                a.setCheckable(True)
                a.setChecked(p == self.project)
                a.setToolTip(str(p))
            self.project_menu.addSeparator()
            none = self.project_menu.addAction("No project (save next to the video)", lambda: self.open_project(None))
            none.setCheckable(True)
            none.setChecked(self.project is None)
        if hasattr(self, "recent_menu"):
            self.recent_menu.clear()
            items = recent.entries("clips")
            for i, e in enumerate(items, 1):
                a = self.recent_menu.addAction(f"&{i}  {e.name}", lambda p=e.path: self.open_recent_clip(p))
                a.setToolTip(e.path)
            if items:
                self.recent_menu.addSeparator()
                self.recent_menu.addAction("Clear list", self._clear_recent_clips)
            self.recent_menu.setEnabled(bool(items))

    def _build_menus(self):
        mb = self.menuBar()
        f = mb.addMenu("&File")
        f.addAction("&Home", self.go_home, QKeySequence("Ctrl+H"))
        f.addSeparator()
        f.addAction("&Open video…", self.open_dialog)
        self.recent_menu = f.addMenu("Open &Recent Clip")
        self.recent_menu.setToolTipsVisible(True)
        f.addSeparator()
        f.addAction("&New project…", self.new_project, QKeySequence("Ctrl+Shift+N"))
        self.project_menu = f.addMenu("Open &Project")
        self.project_menu.setToolTipsVisible(True)
        f.addAction("Projects &base folder…", self.choose_base)
        f.addSeparator()
        f.addAction("&Quit", self.close)
        h = mb.addMenu("&Help")
        h.addAction("Open &demo clip (16:9)", lambda: self.open_demo("landscape"))
        h.addAction("Open demo clip (&portrait)", lambda: self.open_demo("portrait"))
        h.addSeparator()
        h.addAction("&About", self.show_about)
        self._refresh_recent()

    def go_home(self):
        """Back to the home page; the clip stays loaded underneath."""
        self._remember_clip()
        self._refresh_recent()
        self.stack.setCurrentWidget(self.welcome)

    def open_recent_clip(self, path: str):
        """Open a recent clip and resume at the frame it was left on."""
        if not Path(path).exists():
            QMessageBox.warning(self, "Clip not found", f"{path}\nno longer exists.")
            self._refresh_recent()
            return
        if self.source and self.source.path.resolve() == Path(path).resolve():
            self.stack.setCurrentWidget(self.view)
            return
        entry = recent.get("clips", path)
        self.load(path)
        if entry and self.source:
            self.goto(entry.position)

    def _clear_recent_clips(self):
        recent.clear("clips")
        self._refresh_recent()

    def _remember_clip(self):
        """Record the open clip in the recent list with its position and a thumbnail of the frame on screen."""
        if not self.source:
            return
        if self.playing():
            self.pause()  # so the thumbnail and position are the exact frame
        try:
            thumb = recent.write_thumb(self.source.path, self._frame) if self._frame is not None else None
            recent.touch("clips", self.source.path, position=max(self.index, 0), thumb=thumb)
        except OSError as exc:
            self.statusBar().showMessage(f"Could not update recent clips: {exc}", 4000)

    def open_demo(self, kind: str = "landscape"):
        path = demo.find(kind)
        if path is None:
            QMessageBox.information(
                self, "Demo clip not found",
                "The demo clips are not installed. Looked in:\n" + "\n".join(str(d) for d in demo.candidate_dirs()),
            )
            return
        self.load(str(path))

    def show_about(self):
        QMessageBox.about(
            self, "About Video Frame Extractor",
            f"<b>Video Frame Extractor {__version__}</b><br>"
            "Scrub a video frame by frame, magnify, crop and save frames.<br>"
            '<a href="https://github.com/danielrosehill/Video-Frame-Extractor">github.com/danielrosehill/Video-Frame-Extractor</a><br><br>'
            "Demo clips: \"A Walk Through the Rongankatu Underpass, Tampere\" by Laura Vaara, "
            "soundsofchanges.eu, CC BY 3.0, trimmed; Munich cellar walk by Pittigrilli, CC0.",
        )

    # -- loading -----------------------------------------------------------
    def open_dialog(self):
        start = str(self.source.path.parent) if self.source else str(Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Open video", start, VIDEO_FILTER)
        if path:
            self.load(path)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = e.mimeData().urls()
        if urls:
            self.load(urls[0].toLocalFile())

    def load(self, path: str):
        try:
            src = core.VideoSource(path)
        except Exception as exc:
            QMessageBox.critical(self, "Cannot open", str(exc))
            return
        if self.source:
            self._remember_clip()
            self.source.close()
        self.source = src
        self._frame = None
        info = src.info
        last = max(info.frame_count - 1, 0)
        self.timeline.set_clip(info.frame_count, info.fps)
        self.peaks_loader.load(src.path)
        if self.player:
            self.player.stop()
            self.player.setSource(QUrl.fromLocalFile(str(src.path)))
        for w in (self.frame_spin, self.start_spin, self.end_spin):
            w.blockSignals(True)
            w.setRange(0, last)
            w.blockSignals(False)
        self.end_spin.setValue(last)
        self.start_spin.setValue(0)
        self.total_label.setText(f"/ {last}  ({info.fps:.3f} fps {core.frame_rate_mode(src.probe())})")
        self.setWindowTitle(
            f"{info.path.name} — {info.width}×{info.height}, {core.format_timecode(info.duration_s)} — Video Frame Extractor"
        )
        self.stack.setCurrentWidget(self.view)
        self.view.image = None  # reset crop for the new clip
        self._set_enabled(True)
        self.index = -1
        self.goto(0)
        self._aspect_changed(self.aspect_combo.currentText())
        self._update_out_label()
        self._update_count()
        self._fill_metadata()
        if self.project:
            projects.set_last_clip(self.project, src.path)
        if recent.get("clips", src.path) is None:
            self._remember_clip()  # first open: thumbnail of frame 0
        else:
            recent.touch("clips", src.path)  # keep its stored position and thumbnail
        self._refresh_recent()

    def _set_enabled(self, on: bool):
        for w in (self.timeline, self.frame_spin, self.time_edit, self.save_btn, self.run_btn, self.crop_btn, self.play_btn):
            w.setEnabled(on)

    # -- navigation --------------------------------------------------------
    # -- playback (Qt Multimedia) ----------------------------------------------
    # Playback runs through QMediaPlayer for smooth video with audio in sync. Frames it delivers
    # are only for display; pausing snaps to the exact frame via OpenCV, so stepping, saving
    # and the frame number stay frame-accurate.
    def _setup_player(self):
        self.player = None
        if QMediaPlayer is None:
            return
        self.player = QMediaPlayer(self)
        self.audio_out = QAudioOutput(self)
        self.player.setAudioOutput(self.audio_out)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.sink.videoFrameChanged.connect(self._play_frame)
        self.player.playbackStateChanged.connect(self._play_state)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.player.errorOccurred.connect(lambda _e, msg: self.statusBar().showMessage(f"Playback: {msg}", 8000))

    def playing(self) -> bool:
        return bool(self.player) and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def toggle_play(self):
        if not self.source:
            return
        if not self.player:
            self.statusBar().showMessage("Playback needs Qt Multimedia (python3-pyside6.qtmultimedia)", 6000)
            return
        if self.playing():
            self.pause()
            return
        start = self.index if self.index < self.source.info.frame_count - 1 else 0
        self.player.setPosition(int(start / self.source.info.fps * 1000))
        self.player.play()

    def pause(self):
        """Pause and replace the displayed playback frame with the exact decoded frame."""
        if not self.player or not self.source:
            return
        self.player.pause()
        index = self.source.seconds_to_frame(self.player.position() / 1000)
        self.index = -1
        self.goto(index)

    def toggle_mute(self):
        if self.player:
            self.audio_out.setMuted(self.mute_btn.isChecked())
        self.mute_btn.setText("Muted" if self.mute_btn.isChecked() else "Mute")

    def _play_frame(self, frame):
        if not self.playing() or not self.source or not frame.isValid():
            return
        img = frame.toImage()
        info = self.source.info
        if (img.width(), img.height()) == (info.height, info.width) and hasattr(frame, "rotation"):
            angle = {"Clockwise90": 90, "Clockwise180": 180, "Clockwise270": 270}.get(frame.rotation().name, 90)
            img = img.transformed(QTransform().rotate(angle))
        if (img.width(), img.height()) != (info.width, info.height):
            img = img.scaled(info.width, info.height)
        self.view.set_image(img)
        index = self.source.clamp(self.source.seconds_to_frame(frame.startTime() / 1e6))
        self.index = index
        self._show_position(index)

    def _play_state(self, state):
        self.play_btn.setText("❚❚ Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "▶ Play")

    def _media_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self.source:
            self.index = -1
            self.goto(self.source.info.frame_count - 1)

    def _peaks_loaded(self, path: str, peaks):
        if self.source and str(self.source.path) == path:
            self.timeline.set_peaks(peaks)

    def goto(self, index: int):
        if not self.source:
            return
        if self.playing():
            self.player.pause()  # any explicit move stops playback and shows the exact frame
        index = self.source.clamp(int(index))
        if index == self.index:
            return
        frame = self.source.read_at(index)
        if frame is None:
            self.statusBar().showMessage(f"Could not decode frame {index}", 4000)
            return
        self.index = index
        self._frame = frame
        self.view.set_image(bgr_to_qimage(frame))
        self._show_position(index)

    def _show_position(self, index: int):
        self.timeline.set_position(index)
        self.frame_spin.blockSignals(True)
        self.frame_spin.setValue(index)
        self.frame_spin.blockSignals(False)
        self.time_edit.setText(core.format_timecode(self.source.frame_to_seconds(index)))

    def step(self, n: int):
        self.goto(self.index + n)

    def step_seconds(self, s: float):
        if self.source:
            self.goto(self.index + int(round(s * self.source.info.fps)))

    def _slider_moved(self, v: int):
        if self.playing():  # scrubbing while playing keeps playing from there
            self.player.setPosition(int(v / self.source.info.fps * 1000))
            return
        self._pending = v
        if not self.decode_timer.isActive():
            self.decode_timer.start()

    def _decode_pending(self):
        if self._pending is not None:
            v, self._pending = self._pending, None
            self.goto(v)

    def _parse_position(self, text: str) -> int:
        text = text.strip()
        if text.lower().startswith("f"):
            return int(text[1:])
        return self.source.seconds_to_frame(core.parse_timecode(text))

    def _time_entered(self):
        try:
            self.goto(self._parse_position(self.time_edit.text()))
        except ValueError:
            self.statusBar().showMessage("Time format: HH:MM:SS.mmm, MM:SS, seconds, or f<frame>", 5000)

    # -- view --------------------------------------------------------------
    def toggle_loupe(self):
        on = self.view.toggle_loupe()
        self.loupe_btn.setChecked(on)
        self._show_zoom(self.view.zoom())

    def _show_zoom(self, z: float):
        text = f"zoom {z * 100:.0f}%"
        if self.view.loupe_on:
            text += f" · magnifier {self.view.loupe.factor:.1f}×"
        self.zoom_label.setText(text)

    # -- crop --------------------------------------------------------------
    def toggle_crop_mode(self):
        if not self.source:
            return
        on = not self.view.crop_mode
        self.view.set_crop_mode(on)
        self.crop_btn.setChecked(on)
        self.statusBar().showMessage("Crop: drag on the image to draw, drag inside to move, C to finish" if on else "", 5000)

    def _aspect_changed(self, name: str):
        preset = core.ASPECT_PRESETS.get(name)
        if preset == "clip":
            preset = (self.source.info.width, self.source.info.height) if self.source else None
        self.view.set_aspect(preset)

    def _crop_changed(self, crop):
        self.save_crop_btn.setEnabled(crop is not None)
        if crop is None:
            self.crop_label.setText("No crop. Press C, then drag on the image.")
        else:
            x, y, w, h = crop
            self.crop_label.setText(f"{w}×{h} px at ({x}, {y})")

    # -- output ------------------------------------------------------------
    def _out_dir(self, mode: str) -> Path:
        if self.custom_out:
            return self.custom_out if mode == "manual" else self.custom_out / mode
        if self.project:
            return projects.output_dir(self.project, self.source.path, mode)
        return core.default_output_dir(self.source.path, mode)

    def _update_out_label(self):
        title = "Video Frame Extractor"
        if self.project:
            title = f"{projects.name(self.project)} — {title}"
        if self.source:
            i = self.source.info
            title = f"{i.path.name} — {i.width}×{i.height}, {core.format_timecode(i.duration_s)} — {title}"
        self.setWindowTitle(title)
        if self.custom_out:
            self.out_label.setText(f"Saving to {self.custom_out}\n(batches in <mode>/ under it)")
        elif self.project:
            stem = self.source.path.stem if self.source else "<clip>"
            self.out_label.setText(f"Project {projects.name(self.project)}: saving to\n{self.project}/{stem}/<mode>/")
        elif self.source:
            d = core.default_output_dir(self.source.path, "<mode>").parent
            where = "next to the video" if d.parent == self.source.path.parent else f"in {d.parent} (video folder is read-only)"
            self.out_label.setText(f"Saving to {d.name}/<mode>/ {where}")
        else:
            self.out_label.setText("Saving to <video>_frames/<mode>/ next to the video")

    def choose_out(self):
        start = str(self.custom_out or (self.source.path.parent if self.source else Path.home()))
        d = QFileDialog.getExistingDirectory(self, "Output folder", start)
        if d:
            self.custom_out = Path(d)
            self._update_out_label()

    def reset_out(self):
        self.custom_out = None
        self._update_out_label()

    def open_out(self):
        if not self.source:
            return
        d = self.custom_out or self._out_dir("manual").parent
        d.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(d.as_uri())

    def _save(self, crop):
        if not self.source:
            return
        if self.playing():
            self.pause()
        self.statusBar().showMessage("Saving… (hashing source on first save)")
        QApplication.processEvents()
        try:
            path = core.save_single(self.source, self.index, self._out_dir("manual"), self.format_combo.currentText(),
                                    crop, overlay=self.overlay_chk.isChecked())
        except Exception as exc:
            QMessageBox.critical(self, "Save failed", str(exc))
            return
        what = "crop of frame" if crop else "frame"
        self.statusBar().showMessage(f"Saved {what} {self.index} → {path}", 8000)
        if self.project:  # the project card shows the latest extraction
            img = cv2.imread(str(path))
            thumb = recent.write_thumb(self.project, img) if img is not None else None
            recent.touch("projects", self.project, thumb=thumb)

    def save_view(self):
        """Save exactly what is on screen: the zoomed-in, panned part of the frame (Ctrl+Enter)."""
        if not self.source or self.view.image is None:
            return
        r = self.view.visible_rect()
        crop = core.clamp_crop((round(r.x()), round(r.y()), round(r.width()), round(r.height())),
                               self.source.info.width, self.source.info.height)
        full = crop == (0, 0, self.source.info.width, self.source.info.height)
        self._save(None if full else crop)

    def _overlay_toggled(self, on: bool):
        self.settings.overlay = on
        projects.save_settings(self.settings)
        self.statusBar().showMessage(f"Evidence caption {'on' if on else 'off'} for saved frames", 3000)

    # -- projects ---------------------------------------------------------------
    def new_project(self):
        name, ok = QInputDialog.getText(self, "New project", f"Project name (folder under {self.settings.base}):")
        if ok and name.strip():
            try:
                path = projects.create(self.settings.base, name)
            except OSError as exc:
                QMessageBox.critical(self, "Cannot create project", str(exc))
                return
            self.open_project(path)

    def open_project(self, path: Path | None, open_clip: bool = False):
        """Make `path` the active project (None: save next to the video again)."""
        self.project = path
        self.custom_out = None
        self.settings.project = str(path) if path else ""
        projects.save_settings(self.settings)
        if path:
            recent.touch("projects", path)
            if self.source:
                projects.set_last_clip(path, self.source.path)
            else:
                last = projects.read(path).get("last_clip")
                if open_clip and last and Path(last).exists():
                    self.open_recent_clip(last)
        self._update_out_label()
        self._refresh_recent()
        self.statusBar().showMessage(f"Project: {projects.name(path)} ({path})" if path else "No project", 6000)

    def choose_base(self):
        d = QFileDialog.getExistingDirectory(self, "Base folder for projects", str(self.settings.base))
        if d:
            self.settings.base_folder = d
            projects.save_settings(self.settings)
            self._refresh_recent()

    # -- metadata tab -------------------------------------------------------------
    def _fill_metadata(self):
        t = self.meta_tree
        t.clear()
        src = self.source
        info, probe = src.info, src.probe()
        fmt = probe.get("format", {})
        video = next((st for st in probe.get("streams", []) if st.get("codec_type") == "video"), {})
        audio = next((st for st in probe.get("streams", []) if st.get("codec_type") == "audio"), None)
        rotation = next((sd.get("rotation") for sd in video.get("side_data_list", []) if "rotation" in sd), None)
        rec = src.recorded_at()
        size = src.path.stat().st_size
        summary = QTreeWidgetItem(t, ["Summary"])
        rows = [
            ("File", src.path.name), ("Folder", str(src.path.parent)),
            ("Size", f"{size / 1e6:.1f} MB ({size:,} bytes)"),
            ("Duration", core.format_timecode(float(fmt.get("duration", info.duration_s)))),
            ("Resolution", f"{info.width}×{info.height} as displayed"),
            ("Stored as", f"{video.get('width', '?')}×{video.get('height', '?')}, rotation {rotation if rotation is not None else 'none'}"),
            ("Frame rate", f"{info.fps:.3f} fps, {core.frame_rate_mode(probe)}"),
            ("Frames", str(info.frame_count)),
            ("Video codec", f"{video.get('codec_name', '?')} {video.get('profile', '')} {video.get('pix_fmt', '')}".strip()),
            ("Bitrate", f"{int(fmt['bit_rate']) / 1e6:.1f} Mb/s" if fmt.get("bit_rate") else "?"),
            ("Audio", f"{audio.get('codec_name')} {audio.get('sample_rate', '?')} Hz, {audio.get('channels', '?')} ch" if audio else "none"),
            ("Recording start", f"{rec[0].astimezone():%Y-%m-%d %H:%M:%S %z} ({rec[1]})" if rec else "not in metadata"),
            ("SHA-256", "computing…"),
        ]
        for k, v in rows:
            QTreeWidgetItem(summary, [k, v]).setToolTip(1, v)
        self._sha_item = summary.child(summary.childCount() - 1)
        for title, tags in [("Format tags", fmt.get("tags", {}))] + [
            (f"Stream {st.get('index')} ({st.get('codec_type')})", {**{k: v for k, v in st.items() if not isinstance(v, (dict, list))}, **st.get("tags", {})})
            for st in probe.get("streams", [])
        ]:
            node = QTreeWidgetItem(t, [title])
            for k, v in tags.items():
                QTreeWidgetItem(node, [k, str(v)]).setToolTip(1, str(v))
        summary.setExpanded(True)
        self.sha_timer.start()

    def _poll_sha(self):
        if self.source and self.source._sha.done():
            self.sha_timer.stop()
            try:
                self._sha_item.setText(1, self.source.sha256())
                self._sha_item.setToolTip(1, self.source.sha256())
            except Exception as exc:  # file vanished, etc.
                self._sha_item.setText(1, f"failed: {exc}")

    def save_current(self):
        self._save(None)

    def save_crop(self):
        crop = self.view.crop_tuple()
        if crop is None:
            self.statusBar().showMessage("No crop drawn: press C and drag on the image", 5000)
            return
        self._save(crop)

    # -- batch -------------------------------------------------------------
    def _mode_changed(self):
        mode = self.mode_combo.currentData()
        labels = {
            "every_n_frames": ("Every N frames", 0),
            "every_n_seconds": ("Every N seconds", 3),
            "evenly_spaced": ("Number of frames", 0),
            "random": ("Number of frames", 0),
        }
        label, decimals = labels[mode]
        self.value_label.setText(label)
        self.value_spin.setDecimals(decimals)
        self.seed_spin.setVisible(mode == "random")
        self.seed_row_label.setVisible(mode == "random")
        self._update_count()

    def _batch_args(self) -> dict:
        mode = self.mode_combo.currentData()
        seed = self.seed_spin.value()
        crop = self.view.crop_tuple() if self.batch_crop_chk.isChecked() else None
        return dict(
            mode=mode,
            value=self.value_spin.value(),
            start=self.start_spin.value(),
            end=self.end_spin.value(),
            seed=None if seed < 0 else seed,
            fmt=self.format_combo.currentText(),
            out_dir=self._out_dir(mode),
            crop=crop,
            overlay=self.overlay_chk.isChecked(),
        )

    def _update_count(self):
        if not self.source:
            self.count_label.setText("")
            return
        a = self._batch_args()
        try:
            n = len(core.select_frames(self.source.info, a["mode"], a["value"], a["start"], a["end"], 0))
            self.count_label.setText(f"{n} frames will be extracted")
        except ValueError as exc:
            self.count_label.setText(str(exc))

    def run_batch(self):
        if not self.source or self._thread:
            return
        args = self._batch_args()
        self._thread = QThread(self)
        self._worker = BatchWorker(self.source.path, args)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.progress.connect(lambda d, t: (self.progress.setMaximum(t), self.progress.setValue(d)))
        self._worker.finished.connect(self._batch_done)
        self.run_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.progress.setValue(0)
        self.statusBar().showMessage("Batch running… (hashing source first)")
        self._thread.start()

    def cancel_batch(self):
        if self._worker:
            self._worker.cancelled = True

    def _batch_done(self, out: str, n: int, err: str):
        self._thread.quit()
        self._thread.wait()
        self._thread = self._worker = None
        self.run_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        if err:
            QMessageBox.critical(self, "Batch failed", err)
        else:
            self.statusBar().showMessage(f"Wrote {n} frames + manifest.json → {out}", 10000)

    def closeEvent(self, e):
        if self.player:
            self.player.stop()
        self._remember_clip()
        self.cancel_batch()
        if self._thread:
            self._thread.quit()
            self._thread.wait(3000)
        super().closeEvent(e)


def run(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="video-frame-extractor", description="Scrub a video and extract frames.")
    p.add_argument("video", nargs="?", help="video file to open")
    p.add_argument("--out", help="output folder (single saves go here, batches in <out>/<mode>/)")
    p.add_argument("--at", help="start position: timecode (HH:MM:SS.mmm / seconds) or f<frame>, e.g. f750")
    p.add_argument("--demo", nargs="?", const="landscape", choices=sorted(demo.CLIPS),
                   help="open a bundled demo clip (default: landscape)")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)
    if args.demo and not args.video:
        clip = demo.find(args.demo)
        if clip is None:
            p.error("demo clip not installed")
        args.video = str(clip)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Video Frame Extractor")
    app.setDesktopFileName("video-frame-extractor")
    w = MainWindow(args.video, args.out, args.at)
    w.show()
    return app.exec()
