"""PySide6 GUI: open a video, scrub frame-accurately, zoom/pan, magnifier loupe,
save the current frame, run batch extractions."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, QThread, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QImage,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import __version__, core

VIDEO_FILTER = "Video files (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.mts *.ts *.wmv *.flv *.3gp);;All files (*)"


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
        p.drawLine(c - 12, c, c - 4, c)
        p.drawLine(c + 4, c, c + 12, c)
        p.drawLine(c, c - 12, c, c - 4)
        p.drawLine(c, c + 4, c, c + 12)
        p.end()
        self.setPixmap(pm)


class FrameView(QGraphicsView):
    """Zoom (wheel, around cursor), pan (drag), fit / 1:1, and the loupe."""

    zoomChanged = Signal(float)
    cursorPixel = Signal(int, int)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.item = QGraphicsPixmapItem()
        self.item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.scene().addItem(self.item)
        self.setBackgroundBrush(QColor(24, 24, 24))
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.viewport().setMouseTracking(True)
        self.image: QImage | None = None
        self.fit_mode = True
        self.loupe = Loupe(self.viewport())

    def set_image(self, image: QImage) -> None:
        first = self.image is None or image.size() != self.image.size()
        self.image = image
        self.item.setPixmap(QPixmap.fromImage(image))
        self.scene().setSceneRect(QRectF(image.rect()))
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
        if e.modifiers() & Qt.KeyboardModifier.ShiftModifier and self.loupe.isVisible():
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

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        self._last_pos = e.position().toPoint()
        self._update_loupe()

    def leaveEvent(self, e):
        self.loupe.hide()
        super().leaveEvent(e)

    loupe_on = False
    _last_pos: QPoint | None = None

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


class MainWindow(QMainWindow):
    def __init__(self, video: str | None = None, out_dir: str | None = None, start: str | None = None):
        super().__init__()
        self.setWindowTitle("Video Frame Extractor")
        self.resize(1280, 860)
        self.setAcceptDrops(True)
        self.source: core.VideoSource | None = None
        self.index = 0
        self.custom_out: Path | None = Path(out_dir).resolve() if out_dir else None
        self._pending: int | None = None
        self._thread: QThread | None = None
        self._worker: BatchWorker | None = None

        self.view = FrameView()
        self.view.zoomChanged.connect(self._show_zoom)
        self.view.cursorPixel.connect(lambda x, y: self.pixel_label.setText(f"px {x},{y}"))

        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.slider.valueChanged.connect(self._slider_moved)
        self.decode_timer = QTimer(self, singleShot=True, interval=30)
        self.decode_timer.timeout.connect(self._decode_pending)

        self.frame_spin = QSpinBox()
        self.frame_spin.setKeyboardTracking(False)
        self.frame_spin.valueChanged.connect(self.goto)
        self.time_edit = QLineEdit()
        self.time_edit.setFixedWidth(110)
        self.time_edit.setToolTip("Type a time (HH:MM:SS.mmm, MM:SS or seconds) and press Enter")
        self.time_edit.returnPressed.connect(self._time_entered)
        self.total_label = QLabel("")
        self.zoom_label = QLabel("")
        self.pixel_label = QLabel("")

        def btn(text, slot, tip=""):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(slot)
            b.setToolTip(tip)
            return b

        nav = QHBoxLayout()
        nav.addWidget(btn("Open…", self.open_dialog, "Ctrl+O"))
        nav.addWidget(btn("⏮ −1 s", lambda: self.step_seconds(-1), "Shift+Left"))
        nav.addWidget(btn("◀ −1", lambda: self.step(-1), "Left / ,"))
        nav.addWidget(btn("+1 ▶", lambda: self.step(1), "Right / ."))
        nav.addWidget(btn("+1 s ⏭", lambda: self.step_seconds(1), "Shift+Right"))
        nav.addWidget(QLabel("Frame"))
        nav.addWidget(self.frame_spin)
        nav.addWidget(self.total_label)
        nav.addWidget(QLabel("Time"))
        nav.addWidget(self.time_edit)
        nav.addStretch()
        nav.addWidget(btn("Fit", self.view.fit, "F"))
        nav.addWidget(btn("1:1", lambda: self.view.set_zoom(1.0), "1"))
        self.loupe_btn = btn("Magnifier", self.toggle_loupe, "M; Shift+wheel changes magnification")
        self.loupe_btn.setCheckable(True)
        nav.addWidget(self.loupe_btn)
        self.save_btn = btn("Save frame", self.save_current, "S")
        self.save_btn.setStyleSheet("font-weight: bold;")
        nav.addWidget(self.save_btn)

        # output row
        self.format_combo = QComboBox()
        self.format_combo.addItems(["png", "jpg", "tiff"])
        self.out_label = QLabel()
        self.out_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        out_row = QHBoxLayout()
        out_row.addWidget(QLabel("Format"))
        out_row.addWidget(self.format_combo)
        out_row.addWidget(btn("Output folder…", self.choose_out))
        out_row.addWidget(btn("Default folder", self.reset_out, "<video>_frames/<mode>/ next to the video"))
        out_row.addWidget(btn("Open folder", self.open_out))
        out_row.addWidget(self.out_label, 1)

        # batch box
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
        self.run_btn = btn("Run batch", self.run_batch)
        self.cancel_btn = btn("Cancel", self.cancel_batch)
        self.cancel_btn.setEnabled(False)
        self.progress = QProgressBar()
        batch = QGroupBox("Batch extract")
        form = QFormLayout(batch)
        form.addRow("Mode", self.mode_combo)
        self.value_label = QLabel()
        form.addRow(self.value_label, self.value_spin)
        rng = QHBoxLayout()
        rng.addWidget(self.start_spin)
        rng.addWidget(btn("← current", lambda: self.start_spin.setValue(self.index)))
        rng.addWidget(QLabel("to"))
        rng.addWidget(self.end_spin)
        rng.addWidget(btn("← current", lambda: self.end_spin.setValue(self.index)))
        form.addRow("Frame range", rng)
        self.seed_row_label = QLabel("Seed")
        form.addRow(self.seed_row_label, self.seed_spin)
        run_row = QHBoxLayout()
        run_row.addWidget(self.run_btn)
        run_row.addWidget(self.cancel_btn)
        run_row.addWidget(self.progress, 1)
        run_row.addWidget(self.count_label)
        form.addRow(run_row)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.addWidget(self.view, 1)
        lay.addWidget(self.slider)
        lay.addLayout(nav)
        lay.addLayout(out_row)
        lay.addWidget(batch)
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
            "M": self.toggle_loupe,
            "F": self.view.fit,
            "1": lambda: self.view.set_zoom(1.0),
            "Ctrl+O": self.open_dialog,
        }
        for seq, fn in keys.items():
            QShortcut(QKeySequence(seq), self, activated=fn)

        self._set_enabled(False)
        self._mode_changed()
        if video:
            self.load(video)
            if start and self.source:
                self.goto(self._parse_position(start))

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
            self.source.close()
        self.source = src
        info = src.info
        last = max(info.frame_count - 1, 0)
        for w in (self.slider, self.frame_spin, self.start_spin, self.end_spin):
            w.blockSignals(True)
            w.setRange(0, last)
            w.blockSignals(False)
        self.end_spin.setValue(last)
        self.start_spin.setValue(0)
        self.total_label.setText(f"/ {last}  ({info.fps:.3f} fps)")
        self.setWindowTitle(
            f"{info.path.name} — {info.width}×{info.height}, {core.format_timecode(info.duration_s)} — Video Frame Extractor"
        )
        self._set_enabled(True)
        self.index = -1
        self.goto(0)
        self._update_out_label()
        self._update_count()

    def _set_enabled(self, on: bool):
        for w in (self.slider, self.frame_spin, self.time_edit, self.save_btn, self.run_btn):
            w.setEnabled(on)

    # -- navigation --------------------------------------------------------
    def goto(self, index: int):
        if not self.source:
            return
        index = self.source.clamp(int(index))
        if index == self.index:
            return
        frame = self.source.read_at(index)
        if frame is None:
            self.statusBar().showMessage(f"Could not decode frame {index}", 4000)
            return
        self.index = index
        self.view.set_image(bgr_to_qimage(frame))
        for w, v in ((self.slider, index), (self.frame_spin, index)):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self.time_edit.setText(core.format_timecode(self.source.frame_to_seconds(index)))

    def step(self, n: int):
        self.goto(self.index + n)

    def step_seconds(self, s: float):
        if self.source:
            self.goto(self.index + int(round(s * self.source.info.fps)))

    def _slider_moved(self, v: int):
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

    # -- output ------------------------------------------------------------
    def _out_dir(self, mode: str) -> Path:
        if self.custom_out:
            return self.custom_out if mode == "manual" else self.custom_out / mode
        return core.default_output_dir(self.source.path, mode)

    def _update_out_label(self):
        if self.custom_out:
            self.out_label.setText(f"Saving to {self.custom_out} (batches in /<mode>/)")
        elif self.source:
            self.out_label.setText(f"Saving to {self.source.path.stem}_frames/<mode>/ next to the video")
        else:
            self.out_label.setText("")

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
        d = self.custom_out or core.default_output_dir(self.source.path, "manual").parent
        d.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(d.as_uri())

    def save_current(self):
        if not self.source:
            return
        self.statusBar().showMessage("Saving… (hashing source on first save)")
        QApplication.processEvents()
        try:
            path = core.save_single(self.source, self.index, self._out_dir("manual"), self.format_combo.currentText())
        except Exception as exc:
            QMessageBox.critical(self, "Save failed", str(exc))
            return
        self.statusBar().showMessage(f"Saved frame {self.index} → {path}", 8000)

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
        return dict(
            mode=mode,
            value=self.value_spin.value(),
            start=self.start_spin.value(),
            end=self.end_spin.value(),
            seed=None if seed < 0 else seed,
            fmt=self.format_combo.currentText(),
            out_dir=self._out_dir(mode),
        )

    def _update_count(self):
        if not self.source:
            self.count_label.setText("")
            return
        a = self._batch_args()
        try:
            n = len(core.select_frames(self.source.info, a["mode"], a["value"], a["start"], a["end"], 0))
            self.count_label.setText(f"{n} frames")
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
        self.cancel_batch()
        if self._thread:
            self._thread.quit()
            self._thread.wait(3000)
        super().closeEvent(e)


def run(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="video-frame-extractor", description="Scrub a video and extract frames.")
    p.add_argument("video", nargs="?", help="video file to open")
    p.add_argument("--out", help="output folder (manual saves go here, batches in <out>/<mode>/)")
    p.add_argument("--at", help="start position: timecode (HH:MM:SS.mmm / seconds) or f<frame>, e.g. f750")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Video Frame Extractor")
    app.setDesktopFileName("video-frame-extractor")
    w = MainWindow(args.video, args.out, args.at)
    w.show()
    return app.exec()
