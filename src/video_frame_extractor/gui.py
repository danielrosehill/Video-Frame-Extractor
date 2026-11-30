"""PySide6 GUI: open a video, scrub frame-accurately, zoom/pan, magnifier loupe,
crop with aspect presets, save the current frame or crop, run batch extractions."""

from __future__ import annotations

import argparse
import copy
import sys
import threading
from datetime import timedelta
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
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
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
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
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import __version__, core, demo, projects, recent
from . import annotations as annotate
from .metadata_page import MetadataPage
from .timeline import Timeline
from .widgets import CropBar, Section, Toast, ToolButton, apply_theme, card, glyph_icon, muted

try:  # playback is optional: without Qt Multimedia the app still scrubs and saves
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
except ImportError:  # pragma: no cover
    QMediaPlayer = None

VIDEO_FILTER = "Video files (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.mts *.ts *.wmv *.flv *.3gp);;All files (*)"
ACCENT = QColor(255, 204, 0)
MARK_ANNOTATED = QColor(0, 200, 255)
MARK_SAVED = QColor(60, 200, 90)

# tool -> (glyph on the tool strip, shortcut key, how to use it)
TOOL_INFO = {
    "hand": ("✋", "H", "Drag to pan. Click a mark to select it, drag to move it."),
    "crop": ("⛶", "C", "Drag a crop rectangle; drag inside it to move. Ctrl+S saves it."),
    "arrow": ("➚", "A", "Drag from the tail to the point of the arrow."),
    "ellipse": ("◯", "O", "Drag a circle or ellipse around the subject."),
    "rect": ("▭", "R", "Drag an outline rectangle."),
    "box": ("■", "D", "Drag a filled box (redaction or highlight)."),
    "blur": ("▒", "B", "Drag over faces, plates or documents to pixelate and blur them."),
    "text": ("T", "T", "Drag a box (its height sets the text size) or click, then type. [ ] resize."),
}
TOOL_NAMES = {"hand": "Hand", "crop": "Crop", **annotate.LABELS}
SWATCHES = ("#ff2020", "#ffcc00", "#20d040", "#2080ff", "#ffffff", "#000000")
DEFAULT_COLORS = {"arrow": "#ff2020", "ellipse": "#ff2020", "rect": "#ff2020", "box": "#000000", "text": "#000000"}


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


TOOLS = ("hand", "crop") + annotate.KINDS


class FrameView(QGraphicsView):
    """Zoom (wheel, around cursor), pan (drag), fit / 1:1, loupe, crop rectangle, annotations.

    The picture on screen is `annotate.render(base, anns)`: the same renderer that writes saved
    files, so the preview is what gets saved. Shapes being drawn and the selection outline are
    Qt items on top, never saved."""

    zoomChanged = Signal(float)
    cursorPixel = Signal(int, int)
    cropChanged = Signal(object)  # core.Crop | None
    annotationsChanged = Signal()
    selectionChanged = Signal(int)  # index into anns, -1 = none
    aboutToChange = Signal()  # before an annotation edit, so the window can push an undo snapshot
    textEditRequested = Signal()  # a text box was drawn or double-clicked

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.item = QGraphicsPixmapItem()
        self.item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.scene().addItem(self.item)
        self.shade = QGraphicsPathItem()
        self.shade.setBrush(QBrush(QColor(0, 0, 0, 165)))
        self.shade.setPen(Qt.PenStyle.NoPen)
        self.scene().addItem(self.shade)
        self.crop_item = QGraphicsRectItem()
        pen = QPen(ACCENT, 0, Qt.PenStyle.SolidLine)
        pen.setCosmetic(True)
        pen.setWidthF(1.5)
        self.crop_item.setPen(pen)
        self.scene().addItem(self.crop_item)
        self.preview = QGraphicsPathItem()  # shape being drawn
        self.preview.setZValue(10)
        self.scene().addItem(self.preview)
        self.sel_item = QGraphicsRectItem()  # selected annotation
        sel_pen = QPen(QColor(0, 200, 255), 0, Qt.PenStyle.DashLine)
        sel_pen.setCosmetic(True)
        sel_pen.setWidth(2)
        self.sel_item.setPen(sel_pen)
        self.sel_item.setZValue(11)
        self.sel_item.hide()
        self.scene().addItem(self.sel_item)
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
        # tool, crop and annotation state
        self.tool = "hand"
        self.style_for = lambda kind: {"color": "#ff2020", "width": 6}  # set by the window
        self.base: np.ndarray | None = None  # BGR frame without annotations
        self.anns: list[dict] = []  # annotations of the frame on screen (owned by the window)
        self.selected = -1
        self.aspect: tuple[float, float] | None = None
        self.crop: QRectF | None = None
        self._drag: tuple[str, QPointF, QRectF | None] | None = None  # (kind, anchor, rect at start)
        self._handle = ""  # crop edge/corner being resized: t, b, l, r, tl, tr, bl, br
        # overlays on the viewport: the bar under the crop (size, Save, Clear) and the save toast
        self.crop_bar = CropBar(self.viewport())
        self.toast = Toast(self.viewport())
        self.zoomChanged.connect(lambda _z: self._place_crop_bar())
        # zoomed in: a pill top-right shows the zoom and one click goes back to the whole frame
        self.zoom_pill = QPushButton(self.viewport())
        self.zoom_pill.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.zoom_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.zoom_pill.setToolTip("Back to the whole frame  (F, Esc, 0 or double-click)")
        self.zoom_pill.setStyleSheet("QPushButton { background: rgba(20,21,24,225); border: 1px solid #34363c;"
                                     " border-radius: 14px; padding: 5px 14px; font-weight: 600; }"
                                     "QPushButton:hover { border-color: #f5b800; color: #f5b800; }")
        self.zoom_pill.clicked.connect(self.fit)
        self.zoom_pill.hide()
        self.zoomChanged.connect(lambda _z: self._place_zoom_pill())

    # -- frame + annotations -------------------------------------------------
    def show_frame(self, frame: np.ndarray, anns: list[dict]) -> None:
        """Show a decoded frame and the annotations that belong to it."""
        self.base, self.anns = frame, anns
        self.selected = -1
        self.refresh()
        self.selectionChanged.emit(-1)

    def refresh(self) -> None:
        if self.base is None:
            return
        self.set_image(bgr_to_qimage(annotate.render(self.base, self.anns)))
        self._update_selection()

    def select(self, i: int) -> None:
        self.selected = i if 0 <= i < len(self.anns) else -1
        self._update_selection()
        self.selectionChanged.emit(self.selected)

    def selected_ann(self) -> dict | None:
        return self.anns[self.selected] if 0 <= self.selected < len(self.anns) else None

    def _update_selection(self) -> None:
        a = self.selected_ann()
        if a is None:
            self.sel_item.hide()
            return
        x, y, w, h = annotate.bounds(a)
        self.sel_item.setRect(QRectF(x - 3, y - 3, w + 6, h + 6))
        self.sel_item.show()

    def delete_selected(self) -> bool:
        if self.selected_ann() is None:
            return False
        self.aboutToChange.emit()
        del self.anns[self.selected]
        self.select(-1)
        self.refresh()
        self.annotationsChanged.emit()
        return True

    def hit(self, sp: QPointF) -> int:
        """Topmost annotation under scene point sp, or -1."""
        tol = 6 / max(self.zoom(), 0.01)
        for i in range(len(self.anns) - 1, -1, -1):
            x, y, w, h = annotate.bounds(self.anns[i])
            if QRectF(x - tol, y - tol, w + 2 * tol, h + 2 * tol).contains(sp):
                return i
        return -1

    def set_tool(self, tool: str) -> None:
        self.tool = tool
        self._drag = None
        self.preview.setPath(QPainterPath())
        hand = tool == "hand"
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag if hand else QGraphicsView.DragMode.NoDrag)
        self.viewport().setCursor(Qt.CursorShape.OpenHandCursor if hand else Qt.CursorShape.CrossCursor)

    @property
    def crop_mode(self) -> bool:
        return self.tool == "crop"

    def cancel_drag(self) -> bool:
        if self._drag is None:
            return False
        kind, _, start = self._drag
        if kind == "ann-move" and self.selected_ann() is not None:
            self.anns[self.selected] = start
            self.refresh()
        self._drag = None
        if kind in ("move", "resize"):
            self.set_crop(start)
        elif kind == "new":
            self.set_crop(None)
        self.preview.setPath(QPainterPath())
        return True

    def _preview_path(self, kind: str, a: QPointF, b: QPointF) -> QPainterPath:
        path = QPainterPath()
        r = QRectF(a, b).normalized()
        if kind == "arrow":
            path.moveTo(a)
            path.lineTo(b)
        elif kind == "ellipse":
            path.addEllipse(r)
        else:
            path.addRect(r)
        return path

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
        self._place_crop_bar()
        self._place_zoom_pill()
        self.toast.reposition()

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
        self._place_crop_bar()
        self.viewport().update()
        self.cropChanged.emit(self.crop_tuple())

    def _place_crop_bar(self) -> None:
        if self.crop is None or self._drag is not None or self.image is None:
            self.crop_bar.hide()
            return
        r = self.mapFromScene(self.crop).boundingRect()
        self.crop_bar.place(r, int(self.crop.width()), int(self.crop.height()))

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        self._place_crop_bar()

    # -- crop handles ----------------------------------------------------------
    HANDLE_CURSORS = {"tl": Qt.CursorShape.SizeFDiagCursor, "br": Qt.CursorShape.SizeFDiagCursor,
                      "tr": Qt.CursorShape.SizeBDiagCursor, "bl": Qt.CursorShape.SizeBDiagCursor,
                      "l": Qt.CursorShape.SizeHorCursor, "r": Qt.CursorShape.SizeHorCursor,
                      "t": Qt.CursorShape.SizeVerCursor, "b": Qt.CursorShape.SizeVerCursor}

    def _handle_at(self, sp: QPointF) -> str:
        """Which crop edge or corner is under scene point sp ('' = none). 8 screen px of slack."""
        r = self.crop
        if r is None:
            return ""
        tol = 8 / max(self.zoom(), 0.01)
        if not (r.left() - tol <= sp.x() <= r.right() + tol and r.top() - tol <= sp.y() <= r.bottom() + tol):
            return ""
        v = "t" if abs(sp.y() - r.top()) <= tol else "b" if abs(sp.y() - r.bottom()) <= tol else ""
        h = "l" if abs(sp.x() - r.left()) <= tol else "r" if abs(sp.x() - r.right()) <= tol else ""
        return v + h

    def _resized(self, code: str, start: QRectF, sp: QPointF) -> QRectF:
        """start with edge/corner `code` dragged to sp; keeps the aspect preset if one is set."""
        sp = self._clamp(sp)
        if self.aspect and len(code) == 2:  # corner: the opposite corner stays put
            anchor = QPointF(start.right() if "l" in code else start.left(),
                             start.bottom() if "t" in code else start.top())
            return self._rect_from_drag(anchor, sp)
        l, t, r, b = start.left(), start.top(), start.right(), start.bottom()
        if "l" in code:
            l = min(sp.x(), r - 2)
        if "r" in code:
            r = max(sp.x(), l + 2)
        if "t" in code:
            t = min(sp.y(), b - 2)
        if "b" in code:
            b = max(sp.y(), t + 2)
        rect = QRectF(QPointF(l, t), QPointF(r, b))
        if self.aspect:  # an edge: the other side follows, centred
            ar = self.aspect[0] / self.aspect[1]
            if code in ("l", "r"):
                hgt = rect.width() / ar
                rect = QRectF(rect.left(), start.center().y() - hgt / 2, rect.width(), hgt)
            else:
                wid = rect.height() * ar
                rect = QRectF(start.center().x() - wid / 2, rect.top(), wid, rect.height())
            rect = self._fit_inside(rect)
        return rect

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        """Resize handles on the crop's corners and edge midpoints (constant size on screen)."""
        r = self.crop
        if r is None:
            return
        s = 7 / max(self.zoom(), 0.01)
        pen = QPen(QColor(20, 20, 20), 0)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(ACCENT)
        cx, cy = r.center().x(), r.center().y()
        for x, y in ((r.left(), r.top()), (cx, r.top()), (r.right(), r.top()), (r.right(), cy),
                     (r.right(), r.bottom()), (cx, r.bottom()), (r.left(), r.bottom()), (r.left(), cy)):
            painter.drawRect(QRectF(x - s / 2, y - s / 2, s, s))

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
    def _clamp(self, sp: QPointF) -> QPointF:
        b = self._bounds()
        return QPointF(max(b.left(), min(sp.x(), b.right())), max(b.top(), min(sp.y(), b.bottom())))

    def mousePressEvent(self, e):
        if self.image is None or e.button() != Qt.MouseButton.LeftButton or self.base is None and self.tool != "crop":
            super().mousePressEvent(e)
            return
        sp = self.mapToScene(e.position().toPoint())
        code = self._handle_at(sp) if self.tool in ("crop", "hand") else ""
        if code:
            self._drag = ("resize", sp, QRectF(self.crop))
            self._handle = code
            self.crop_bar.hide()
            return
        if self.tool != "crop":
            i = self.hit(sp)
            # hand: click an annotation to select and drag it; drawing tools: drag the selected one
            if i >= 0 and (self.tool == "hand" or i == self.selected):
                self.select(i)
                self.aboutToChange.emit()
                self._drag = ("ann-move", sp, dict(self.anns[i]))
                self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
                return
            if self.tool == "hand":
                if self.selected >= 0:
                    self.select(-1)
                super().mousePressEvent(e)
                return
            self._drag = ("draw", self._clamp(sp), None)
            return
        if self.crop_mode:
            if self.crop is not None and self.crop.contains(sp):
                self._drag = ("move", sp, QRectF(self.crop))
                self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            else:
                self._drag = ("new", self._clamp(sp), None)
            self.crop_bar.hide()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        sp = self.mapToScene(e.position().toPoint())
        i = self.hit(sp) if self.base is not None else -1
        if i >= 0 and self.anns[i]["kind"] == "text":
            self.select(i)
            self.textEditRequested.emit()
            return
        if self.tool == "hand" and e.button() == Qt.MouseButton.LeftButton and self.image is not None:
            self.fit()  # double-click with Hand: back to the whole frame
            return
        super().mouseDoubleClickEvent(e)

    def _place_zoom_pill(self) -> None:
        if self.fit_mode or self.image is None:
            self.zoom_pill.hide()
            return
        self.zoom_pill.setText(f"{self.zoom() * 100:.0f}%   ⤢  Fit")
        self.zoom_pill.adjustSize()
        self.zoom_pill.move(self.viewport().width() - self.zoom_pill.width() - 14, 14)
        self.zoom_pill.show()
        self.zoom_pill.raise_()

    def mouseMoveEvent(self, e):
        self._last_pos = e.position().toPoint()
        if self._drag:
            kind, anchor, start = self._drag
            sp = self.mapToScene(self._last_pos)
            if kind == "move":
                r = QRectF(start)
                r.translate(sp - anchor)
                self.set_crop(self._fit_inside(r))
            elif kind == "resize":
                self.set_crop(self._resized(self._handle, start, sp))
            elif kind == "ann-move":
                d = sp - anchor
                a = dict(start)
                for k in ("x1", "x2"):
                    a[k] = round(start[k] + d.x())
                for k in ("y1", "y2"):
                    a[k] = round(start[k] + d.y())
                self.anns[self.selected] = a
                self.refresh()
            elif kind == "draw":
                style = self.style_for(self.tool)
                pen = QPen(QColor(style.get("color", "#00c8ff")), 0, Qt.PenStyle.DashLine)
                pen.setCosmetic(True)
                pen.setWidth(2)
                self.preview.setPen(pen)
                self.preview.setPath(self._preview_path(self.tool, anchor, self._clamp(sp)))
            else:
                self.set_crop(self._rect_from_drag(anchor, sp))
        else:
            super().mouseMoveEvent(e)
            if self.image is not None and self.tool in ("crop", "hand"):
                code = self._handle_at(self.mapToScene(self._last_pos))
                if code:
                    self.viewport().setCursor(self.HANDLE_CURSORS[code])
                elif self.tool == "crop":
                    inside = self.crop is not None and self.crop.contains(self.mapToScene(self._last_pos))
                    self.viewport().setCursor(Qt.CursorShape.SizeAllCursor if inside else Qt.CursorShape.CrossCursor)
                elif not e.buttons():
                    self.viewport().setCursor(Qt.CursorShape.OpenHandCursor)
        self._update_loupe()

    def mouseReleaseEvent(self, e):
        if self._drag:
            kind, anchor, start = self._drag
            self._drag = None
            if kind == "draw":
                self.preview.setPath(QPainterPath())
                self._finish_shape(anchor, self._clamp(self.mapToScene(e.position().toPoint())))
            elif kind == "ann-move":
                self.annotationsChanged.emit()
                self._update_selection()
            self._place_crop_bar()
            self.viewport().setCursor(Qt.CursorShape.OpenHandCursor if self.tool == "hand" else Qt.CursorShape.CrossCursor)
            return
        super().mouseReleaseEvent(e)

    def _finish_shape(self, a: QPointF, b: QPointF) -> None:
        kind = self.tool
        tiny = 4 / max(self.zoom(), 0.01)
        w, h = abs(b.x() - a.x()), abs(b.y() - a.y())
        if kind == "text":
            ann = {"kind": "text", "text": "", **self.style_for("text")}
            if w < tiny and h < tiny:  # a click: the size set in the options bar, else one for this image
                h = max(24, self._bounds().height() / 18)
                ann["size"] = ann.get("size") or annotate.default_text_size(int(h))
                b = QPointF(a.x() + h * 6, a.y() + h)
            else:  # a dragged box: its height sets the text size (T-15)
                ann["size"] = annotate.default_text_size(int(h))
        elif kind == "arrow":
            if (w * w + h * h) ** 0.5 < tiny * 2:
                return
            ann = {"kind": kind, **self.style_for(kind)}
        else:
            if w < tiny or h < tiny:
                return
            ann = {"kind": kind, **self.style_for(kind)}
        ann.update(x1=round(a.x()), y1=round(a.y()), x2=round(b.x()), y2=round(b.y()))
        self.aboutToChange.emit()
        self.anns.append(ann)
        self.refresh()
        self.select(len(self.anns) - 1)
        self.annotationsChanged.emit()
        if kind == "text":
            self.textEditRequested.emit()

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
        self.view.cursorPixel.connect(self._show_pixel)
        self.view.cropChanged.connect(self._crop_changed)
        self.view.style_for = self._style_for
        self.view.aboutToChange.connect(self._push_undo)
        self.view.annotationsChanged.connect(self._annotations_changed)
        self.view.selectionChanged.connect(self._selection_changed)
        self.view.textEditRequested.connect(self._edit_text)
        self.ann_store: dict[int, list[dict]] = {}  # frame index -> annotations (this session, this clip)
        self.undo_stack: list[tuple[int, list[dict]]] = []
        self.saved_frames: set[int] = set()
        self._rec = None  # (recording start, basis) of the open clip

        # -- bottom transport bar -----------------------------------------
        self.timeline = Timeline(ACCENT)
        self.timeline.setToolTip("Click or drag to scrub · wheel: scroll · Ctrl+wheel: zoom · double-click: whole clip\n"
                                 "Markers: cyan = annotated frame, green = saved frame")
        self.timeline.seekRequested.connect(self._slider_moved)
        self.peaks_loader = PeaksLoader(self)
        self.peaks_loader.done.connect(self._peaks_loaded)
        self._setup_player()
        self.decode_timer = QTimer(self, singleShot=True, interval=30)
        self.decode_timer.timeout.connect(self._decode_pending)
        self.frame_spin = QSpinBox()
        self.frame_spin.setKeyboardTracking(False)
        self.frame_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.frame_spin.setMinimumWidth(64)
        self.frame_spin.setAlignment(Qt.AlignmentFlag.AlignRight)
        # Fusion + a stylesheet gives a NoButtons spin box a 1 px text field unless the buttons are sized away
        self.frame_spin.setStyleSheet("QSpinBox::up-button, QSpinBox::down-button "
                                      "{ subcontrol-origin: border; width: 0px; height: 0px; border: none; }")
        self.frame_spin.setToolTip("Frame number: type one and press Enter (G jumps here)")
        self.frame_spin.valueChanged.connect(self.goto)
        self.time_edit = QLineEdit()
        self.time_edit.setFixedWidth(108)
        self.time_edit.setToolTip("Time: type HH:MM:SS.mmm, MM:SS, seconds or f<frame> and press Enter (Ctrl+G jumps here)")
        self.time_edit.returnPressed.connect(self._time_entered)
        # Hand focus back to the frame view once a value is entered, or the single-key
        # shortcuts would be typed into the box instead.
        self.frame_spin.editingFinished.connect(lambda: self.view.setFocus())
        self.time_edit.returnPressed.connect(lambda: self.view.setFocus())
        self.total_label = muted("", wrap=False)
        self.zoom_label = muted("", wrap=False)
        self.zoom_label.setMinimumWidth(44)
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.pixel_label = QLabel("")

        def tbtn(icon: str, slot, tip: str, size: int = 34) -> QToolButton:
            b = QToolButton()
            b.setObjectName("flat")
            b.setIcon(glyph_icon(icon))
            b.setIconSize(QSize(18, 18))
            b.setFixedSize(size, size)
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.clicked.connect(slot)
            return b

        self.play_btn = tbtn("play", self.toggle_play, "Play / pause  (Space)\nPausing lands on the exact frame", 42)
        self.play_btn.setObjectName("")
        self.play_btn.setIconSize(QSize(22, 22))
        self.mute_btn = tbtn("volume", self.toggle_mute, "Mute  (Ctrl+M)")
        self.mute_btn.setCheckable(True)
        self.transport_buttons = [
            tbtn("first", lambda: self.goto(0), "First frame  (Home)"),
            tbtn("back", lambda: self.step_seconds(-1), "Back 1 second  (Shift+Left)\nCtrl+Left: back 10 seconds"),
            tbtn("step_back", lambda: self.step(-1), "Previous frame  (Left)"),
            self.play_btn,
            tbtn("step_fwd", lambda: self.step(1), "Next frame  (Right)"),
            tbtn("fwd", lambda: self.step_seconds(1), "Forward 1 second  (Shift+Right)\nCtrl+Right: forward 10 seconds"),
            tbtn("last", lambda: self.goto(10**9), "Last frame  (End)"),
        ]
        self.loupe_btn = self._opt_button("Magnifier", "Magnifier under the cursor  (M)\nShift+wheel or Shift+[ ] change its power",
                                          self.toggle_loupe)
        self.loupe_btn.setCheckable(True)
        self.view_opts = [self._opt_button("Fit", "Fit the frame to the window  (F)", self.view.fit),
                          self._opt_button("1:1", "One screen pixel per source pixel  (1)", lambda: self.view.set_zoom(1.0)),
                          self._opt_button("−", "Zoom out  (−)", lambda: self.view.zoom_by(1 / 1.25)),
                          self._opt_button("+", "Zoom in  (+)", lambda: self.view.zoom_by(1.25))]
        for b in self.view_opts:
            b.setObjectName("flat")

        transport = QFrame()
        transport.setObjectName("bar")
        nav = QHBoxLayout(transport)
        nav.setContentsMargins(10, 6, 10, 6)
        nav.setSpacing(4)
        nav.addWidget(self.frame_spin)
        nav.addWidget(self.total_label)
        nav.addSpacing(10)
        nav.addWidget(self.time_edit)
        nav.addStretch(1)
        for b in self.transport_buttons:
            nav.addWidget(b)
        nav.addStretch(1)
        nav.addWidget(self.mute_btn)
        nav.addSpacing(8)
        for b in self.view_opts:
            nav.addWidget(b)
        nav.addWidget(self.zoom_label)
        nav.addSpacing(4)
        nav.addWidget(self.loupe_btn)

        # -- tool strip (left of the frame) -----------------------------------
        self.tool_group = QButtonGroup(self)
        self.tool_group.setExclusive(True)
        self.tool_buttons: dict[str, QToolButton] = {}
        strip = QFrame()
        strip.setObjectName("bar")
        sl = QVBoxLayout(strip)
        sl.setContentsMargins(5, 8, 5, 8)
        sl.setSpacing(3)
        for tool in TOOLS:
            glyph, key, tip = TOOL_INFO[tool]
            b = ToolButton(glyph, key)
            b.setToolTip(f"<b>{TOOL_NAMES[tool]}</b> &nbsp;<code>{key}</code><br>{tip}")
            b.clicked.connect(lambda _=False, t=tool: self.set_tool(t))
            self.tool_group.addButton(b)
            self.tool_buttons[tool] = b
            sl.addWidget(b)
            if tool == "crop":
                line = QFrame()
                line.setFixedHeight(1)
                line.setStyleSheet("background: #34363c; margin: 4px 6px;")
                sl.addWidget(line)
        sl.addStretch()
        self.tool_buttons["hand"].setChecked(True)

        # -- options bar (above the frame): settings for the active tool --
        self.tool_title = QLabel()
        self.tool_title.setMinimumWidth(70)
        # crop options
        self.aspect_group = QButtonGroup(self)
        self.aspect_free = self._opt_button("Free", "Any shape")
        self.aspect_clip = self._opt_button("Clip", "The clip's own aspect ratio")
        self.aspect_ratio = self._opt_button("16:9", "A standard ratio (arrow: choose another)")
        ratio_menu = QMenu(self)
        for name, val in core.ASPECT_PRESETS.items():
            if isinstance(val, tuple):
                ratio_menu.addAction(name, lambda n=name: self._choose_ratio(n))
        self.aspect_ratio.setMenu(ratio_menu)
        self.aspect_ratio.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self._ratio_name = "16:9"
        for b in (self.aspect_free, self.aspect_clip, self.aspect_ratio):
            b.setCheckable(True)
            self.aspect_group.addButton(b)
        self.aspect_free.setChecked(True)
        self.aspect_group.buttonClicked.connect(lambda _b: self._aspect_from_buttons())
        self.crop_label = muted("", wrap=False)
        crop_opts = [muted("Aspect", wrap=False), self.aspect_free, self.aspect_clip, self.aspect_ratio,
                     self._opt_button("Crop to view  V", "Crop to what is on screen: zoom and pan to frame it, then Ctrl+S",
                                      self.view.crop_to_view),
                     self._opt_button("Clear  X", "Remove the crop  (X)", self.clear_crop),
                     self.crop_label]
        # annotation options
        self.color_group = QButtonGroup(self)
        self.swatches: dict[str, QToolButton] = {}
        for c in SWATCHES:
            b = QToolButton()
            b.setCheckable(True)
            b.setFixedSize(20, 20)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setStyleSheet(f"QToolButton {{ background: {c}; border: 1px solid #555; border-radius: 10px; padding: 0; }}"
                            f"QToolButton:checked {{ border: 2px solid {ACCENT.name()}; }}")
            b.setToolTip(c)
            b.clicked.connect(lambda _=False, c=c: self._set_color(c))
            self.color_group.addButton(b)
            self.swatches[c] = b
        self.more_color = self._opt_button("…", "Other colour", self._pick_color)
        self.width_spin = QSpinBox()
        self.width_spin.setRange(1, 80)
        self.width_spin.setSuffix(" px")
        self.width_spin.setToolTip("Line width in source pixels ([ and ] change it)")
        self.width_spin.valueChanged.connect(lambda v: self._set_style("width", v))
        self.text_edit = QLineEdit()
        self.text_edit.setPlaceholderText("Type the label, Enter to finish")
        self.text_edit.setMinimumWidth(200)
        self.text_edit.setMaximumWidth(360)
        self.text_edit.textEdited.connect(self._text_typed)
        self.text_edit.returnPressed.connect(self._text_done)
        self.size_spin = QSpinBox()
        self.size_spin.setRange(6, 600)
        self.size_spin.setSuffix(" px")
        self.size_spin.setToolTip("Text size of the selected box, in source pixels ([ and ] change it)")
        self.size_spin.valueChanged.connect(lambda v: self._set_style("size", v))
        self.bg_chk = QCheckBox("White box")
        self.bg_chk.setChecked(True)
        self.bg_chk.setToolTip("Black-on-white label (off: text straight on the image)")
        self.bg_chk.toggled.connect(lambda on: self._set_style("background", on))
        self.width_lbl, self.size_lbl, self.color_lbl = muted("Width", False), muted("Size", False), muted("Colour", False)
        self.ann_opts = [self.color_lbl, *self.swatches.values(), self.more_color, self.width_lbl, self.width_spin,
                         self.text_edit, self.size_lbl, self.size_spin, self.bg_chk]
        self.hand_hint = muted("Drag to pan · wheel to zoom · C to crop · click a mark to select it", wrap=False)
        opts = QFrame()
        opts.setObjectName("bar")
        opts.setFixedHeight(42)
        ol = QHBoxLayout(opts)
        ol.setContentsMargins(12, 4, 12, 4)
        ol.setSpacing(6)
        ol.addWidget(self.tool_title)
        self.crop_opts = crop_opts
        for w in crop_opts + self.ann_opts + [self.hand_hint]:
            ol.addWidget(w)
        ol.addStretch()
        self.tool_colors = dict(DEFAULT_COLORS)
        self.tool_style = {"width": 6, "size": 0, "background": True}

        frame_area = QWidget()
        fa = QGridLayout(frame_area)
        fa.setContentsMargins(0, 0, 0, 0)
        fa.setSpacing(0)
        fa.addWidget(opts, 0, 0, 1, 2)
        fa.addWidget(strip, 1, 0)
        fa.addWidget(self.view, 1, 1)
        fa.setRowStretch(1, 1)
        fa.setColumnStretch(1, 1)
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.crop_bar.saveClicked.connect(self.save_smart)
        self.view.crop_bar.clearClicked.connect(self.clear_crop)

        examine_left = QWidget()
        ll = QVBoxLayout(examine_left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(0)
        ll.addWidget(frame_area, 1)
        ll.addWidget(self.timeline)
        ll.addWidget(transport)

        # -- right panel: position ------------------------------------------------
        mono = QFont("monospace")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        big = QFont(mono)
        big.setPointSizeF(20)
        big.setBold(True)
        mid = QFont(mono)
        mid.setPointSizeF(12)
        self.ro_frame, self.ro_time, self.ro_rec, self.ro_px = QLabel("–"), QLabel("–"), muted("–"), muted("–")
        self.ro_frame.setFont(big)
        self.ro_time.setFont(mid)
        for lab in (self.ro_rec, self.ro_px):
            lab.setFont(mono)
        for lab in (self.ro_frame, self.ro_time, self.ro_rec, self.ro_px):
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.ro_rec.setToolTip("Wall-clock time of this frame: recording start from the clip's metadata + time into clip")
        pos_box, pf = card("Frame")
        pf.addWidget(self.ro_frame)
        pf.addWidget(self.ro_time)

        # -- right panel: save ------------------------------------------------------
        self.save_btn = QPushButton("Save frame")
        self.save_btn.setObjectName("primary")
        self.save_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self.save_smart)
        self.save_btn.setToolTip("Ctrl+S or Enter: saves the crop if one is drawn, else the whole frame,\n"
                                 "with this frame's annotations burned in")
        self.save_hint = muted("Ctrl+S  ·  Enter")
        self.save_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.save_full_btn = _button("Whole frame", self.save_current, "Ctrl+Shift+S: the whole frame, ignoring the crop")
        self.save_view_btn = _button("Visible area", self.save_view, "Ctrl+Alt+S: exactly the zoomed-in part on screen")
        open_btn = QToolButton()
        open_btn.setIcon(glyph_icon("folder"))
        open_btn.setToolTip("Open the output folder")
        open_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        open_btn.clicked.connect(self.open_out)
        self.format_combo = QComboBox()
        self.format_combo.addItems(["png", "jpg", "tiff"])
        self.format_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.format_combo.setToolTip("png/tiff are lossless; jpg is quality 95")
        self.format_combo.currentTextChanged.connect(lambda _t: self._update_save_label())
        self.out_label = muted()
        self.out_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.overlay_chk = QCheckBox("Evidence caption  (E)")
        self.overlay_chk.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.overlay_chk.setToolTip(
            "Adds a strip under each saved image: file, frame / total, time into clip, recording time,\n"
            "crop region, source SHA-256 and extraction time. Recorded in manifest.json.")
        self.overlay_chk.setChecked(self.settings.overlay)
        self.overlay_chk.toggled.connect(self._overlay_toggled)
        self.burn_chk = QCheckBox("Burn in annotations")
        self.burn_chk.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.burn_chk.setChecked(True)
        self.burn_chk.setToolTip("Draw this frame's annotations on the saved image (file gets an _annotated suffix;\n"
                                 "each mark is listed in manifest.json). Off: save the clean frame.")
        self.burn_chk.toggled.connect(lambda _on: self._update_save_label())
        save_box, sg = card("Save")
        sg.addWidget(self.save_btn)
        sg.addWidget(self.save_hint)
        alt = QHBoxLayout()
        alt.setSpacing(6)
        alt.addWidget(self.save_full_btn, 1)
        alt.addWidget(self.save_view_btn, 1)
        alt.addWidget(open_btn)
        sg.addLayout(alt)
        sg.addWidget(self.out_label)

        # -- right panel: folded sections -------------------------------------------
        self.ann_list = QListWidget()
        self.ann_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.ann_list.setMaximumHeight(160)
        self.ann_list.currentRowChanged.connect(lambda r: self.view.select(r) if r != self.view.selected else None)
        self.ann_list.itemDoubleClicked.connect(lambda _i: self._edit_text())
        self.ann_section = Section("Annotations")
        self.ann_section.add(self.ann_list)
        arow = QHBoxLayout()
        arow.setSpacing(6)
        for b in (_button("Delete", self.delete_annotation, "Del: the selected mark"),
                  _button("Clear", self.clear_annotations, "Remove every mark on this frame"),
                  _button("Undo", self.undo, "Ctrl+Z")):
            arow.addWidget(b)
        self.ann_section.layout_.addLayout(arow)
        self.ann_section.add(muted("Marks belong to the frame they are drawn on. Tools on the left: "
                                   "A arrow, O ellipse, R rectangle, D filled box, B blur, T text."))

        export_section = Section("Export options")
        frow = QHBoxLayout()
        frow.addWidget(QLabel("Format"))
        frow.addWidget(self.format_combo, 1)
        export_section.layout_.addLayout(frow)
        export_section.add(self.overlay_chk)
        export_section.add(self.burn_chk)
        orow = QHBoxLayout()
        orow.setSpacing(6)
        orow.addWidget(_button("Output folder…", self.choose_out), 1)
        orow.addWidget(_button("Default", self.reset_out, "<video>_frames/<mode>/ next to the video, or the project"))
        export_section.layout_.addLayout(orow)

        details_section = Section("Details")
        for title, lab in (("Recorded", self.ro_rec), ("Cursor", self.ro_px)):
            details_section.add(muted(title.upper(), False)).setStyleSheet("font-size: 8pt; font-weight: 600;")
            details_section.add(lab)

        side = QWidget()
        sdl = QVBoxLayout(side)
        sdl.setContentsMargins(0, 0, 4, 0)
        sdl.setSpacing(8)
        for b in (pos_box, save_box, self.ann_section, export_section, details_section):
            sdl.addWidget(b)
        sdl.addStretch()
        side_scroll = QScrollArea()
        side_scroll.setWidget(side)
        side_scroll.setWidgetResizable(True)
        side_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        side_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_scroll.setFixedWidth(296)

        examine = QWidget()
        el = QHBoxLayout(examine)
        el.setContentsMargins(0, 0, 8, 0)
        el.setSpacing(8)
        el.addWidget(examine_left, 1)
        el.addWidget(side_scroll)

        # -- Batch page ------------------------------------------------------------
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
        self.batch_crop_chk = QCheckBox("Apply the crop drawn on the Examine page")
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
        form.addRow(self.batch_crop_chk)
        run_row = QHBoxLayout()
        run_row.addWidget(self.run_btn)
        run_row.addWidget(self.cancel_btn)
        form.addRow(run_row)
        form.addRow(self.progress)
        form.addRow(self.count_label)
        batch_note = QLabel("Batches use the format, output folder and evidence caption set on the Examine page. "
                            "Annotations are not applied to batches. Each batch writes manifest.json with hashes.")
        batch_note.setWordWrap(True)
        batch_note.setStyleSheet("color: palette(placeholder-text);")
        form.addRow(batch_note)
        batch_page = QWidget()
        bl = QHBoxLayout(batch_page)
        bl.addStretch()
        bcol = QVBoxLayout()
        bcol.addWidget(batch_box)
        bcol.addStretch()
        batch_box.setMinimumWidth(480)
        bl.addLayout(bcol)
        bl.addStretch()

        # -- Metadata page ------------------------------------------------------------
        self.meta_page = MetadataPage()

        self.pages = QTabWidget()
        self.pages.setDocumentMode(True)
        for i, (page, name) in enumerate(((examine, "Examine"), (batch_page, "Batch"), (self.meta_page, "Metadata"))):
            self.pages.addTab(page, name)
            self.pages.setTabToolTip(i, f"Ctrl+{i + 1}")
        self.pages.currentChanged.connect(lambda i: self.view.setFocus() if i == 0 else None)

        self.stack = QStackedWidget()
        self.welcome = self._welcome_page()
        self.stack.addWidget(self.welcome)
        self.stack.addWidget(self.pages)
        self.setCentralWidget(self.stack)
        self.statusBar().addPermanentWidget(self.pixel_label)

        self._build_shortcuts()
        self.set_tool("hand")
        self._set_enabled(False)
        self._mode_changed()
        self._build_menus()
        self._crop_changed(None)
        self._update_out_label()
        if video:
            self.load(video)
            if start and self.source:
                self.goto(self._parse_position(start))

    # -- keyboard -------------------------------------------------------------------
    def shortcut_table(self) -> list[tuple[str, list[tuple[str, str, object]]]]:
        """Every shortcut, grouped: (group, [(keys shown, description, slot)]). Drives the QShortcuts and
        the Help ▸ Keyboard shortcuts sheet, so the two never disagree. First key of each entry is primary."""
        v = self.view
        table = [
            ("Navigate", [
                ("Right, .", "Next frame", lambda: self.step(1)),
                ("Left, ,", "Previous frame", lambda: self.step(-1)),
                ("Shift+Right", "Forward 1 second", lambda: self.step_seconds(1)),
                ("Shift+Left", "Back 1 second", lambda: self.step_seconds(-1)),
                ("Ctrl+Right", "Forward 10 seconds", lambda: self.step_seconds(10)),
                ("Ctrl+Left", "Back 10 seconds", lambda: self.step_seconds(-10)),
                ("Home", "First frame", lambda: self.goto(0)),
                ("End", "Last frame", lambda: self.goto(10**9)),
                ("Space", "Play / pause (pause lands on the exact frame)", self.toggle_play),
                ("Ctrl+M", "Mute", lambda: self.mute_btn.click()),
                ("G", "Go to frame number", self._focus_frame),
                ("Ctrl+G", "Go to time", self._focus_time),
                ("Alt+Right", "Next annotated or saved frame", lambda: self.jump_mark(1)),
                ("Alt+Left", "Previous annotated or saved frame", lambda: self.jump_mark(-1)),
            ]),
            ("Save", [
                ("Ctrl+S", "Save: the crop if one is drawn, else the whole frame", self.save_smart),
                ("Ctrl+Shift+S", "Save the whole frame, ignoring the crop", self.save_current),
                ("Ctrl+Alt+S", "Save exactly the zoomed-in view", self.save_view),
                ("Return, Enter", "Same as Ctrl+S (in a text box: confirm the entry)", self._enter),
                ("E", "Evidence caption on / off", lambda: self.overlay_chk.toggle()),
            ]),
            ("Tools", [(TOOL_INFO[t][1], f"{TOOL_NAMES[t]} tool (press again for Hand)", lambda t=t: self.toggle_tool(t))
                       for t in TOOLS] + [
                ("V", "Crop to what is on screen", v.crop_to_view),
                ("X", "Clear the crop", self.clear_crop),
                ("Esc", "Back out one step: cancel drawing · deselect · clear crop · back to Hand · zoom out to fit", self.escape),
                ("Delete, Backspace", "Delete the selected mark", self.delete_annotation),
                ("Ctrl+Z", "Undo the last annotation change", self.undo),
                ("]", "Bigger: selected text / line width", lambda: self.bump_size(1)),
                ("[", "Smaller: selected text / line width", lambda: self.bump_size(-1)),
                ("Ctrl+Shift+I, Ctrl+Shift+J, Ctrl+Shift+K, Ctrl+Shift+L", "Nudge crop 1 px (up, left, down, right)", None),
                ("Ctrl+I, Ctrl+J, Ctrl+K, Ctrl+L", "Nudge crop 10 px", None),
            ]),
            ("View", [
                ("F, 0, Ctrl+0", "Fit: back to the whole frame (also Esc, double-click, or the zoom pill)", v.fit),
                ("1", "Zoom 1:1 (one screen pixel per source pixel)", lambda: v.set_zoom(1.0)),
                ("+, =, Ctrl+=", "Zoom in", lambda: v.zoom_by(1.25)),
                ("-, Ctrl+-", "Zoom out", lambda: v.zoom_by(1 / 1.25)),
                ("I, J, K, L", "Pan up, left, down, right (Shift: half a screen; Alt+arrows too)", None),
                ("M", "Magnifier on / off", self.toggle_loupe),
                ("Shift+], Shift+[", "Magnifier stronger / weaker (or Shift+wheel)", None),
            ]),
            ("Pages", [
                ("Ctrl+1", "Examine", lambda: self.show_page(0)),
                ("Ctrl+2", "Batch", lambda: self.show_page(1)),
                ("Ctrl+3", "Metadata", lambda: self.show_page(2)),
                ("Ctrl+H", "Home", self.go_home),
                ("Ctrl+O", "Open video", self.open_dialog),
                ("F1, ?", "This sheet", self.show_shortcuts),
            ]),
        ]
        return table

    def _build_shortcuts(self):
        for _group, rows in self.shortcut_table():
            for keys, _desc, fn in rows:
                if fn is None:
                    continue
                for k in keys.split(", "):
                    QShortcut(QKeySequence(k), self, activated=fn)
        extra = {"Shift+}": lambda: self.loupe_by(1.25), "Shift+{": lambda: self.loupe_by(1 / 1.25),
                 "}": lambda: self.loupe_by(1.25), "{": lambda: self.loupe_by(1 / 1.25)}
        # pan the view: I J K L (arrows stay on frame stepping), Alt+arrows as aliases;
        # Shift = half a screen. Ctrl+I J K L nudge the crop 10 px, Ctrl+Shift 1 px.
        for key, alt, (dx, dy) in (("I", "Up", (0, -1)), ("J", "Left", (-1, 0)), ("K", "Down", (0, 1)), ("L", "Right", (1, 0))):
            extra[key] = lambda dx=dx, dy=dy: self.view.pan(dx / 8, dy / 8)
            extra[f"Shift+{key}"] = lambda dx=dx, dy=dy: self.view.pan(dx / 2, dy / 2)
            if alt in ("Up", "Down"):
                extra[f"Alt+{alt}"] = extra[key]
                extra[f"Alt+Shift+{alt}"] = extra[f"Shift+{key}"]
            extra[f"Ctrl+{key}"] = lambda dx=dx, dy=dy: self.view.nudge_crop(dx * 10, dy * 10)
            extra[f"Ctrl+Shift+{key}"] = lambda dx=dx, dy=dy: self.view.nudge_crop(dx, dy)
        for seq, fn in extra.items():
            QShortcut(QKeySequence(seq), self, activated=fn)

    def show_shortcuts(self):
        html = ["<table cellspacing=0 cellpadding=3>"]
        for group, rows in self.shortcut_table():
            html.append(f"<tr><td colspan=2><h3>{group}</h3></td></tr>")
            for keys, desc, _fn in rows:
                ks = " &nbsp;or&nbsp; ".join(f"<code>{k}</code>" for k in keys.split(", "))
                html.append(f"<tr><td style='padding-right:18px'>{ks}</td><td>{desc}</td></tr>")
        html.append("</table>")
        dlg = QDialog(self)
        dlg.setWindowTitle("Keyboard shortcuts")
        dlg.resize(720, 760)
        tb = QTextBrowser()
        tb.setHtml("".join(html))
        lay = QVBoxLayout(dlg)
        lay.addWidget(tb)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.reject)
        lay.addWidget(bb)
        dlg.exec()

    def _opt_button(self, text: str, tip: str = "", slot=None) -> QToolButton:
        b = QToolButton()
        b.setText(text)
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        if slot:
            b.clicked.connect(slot)
        return b

    # -- tools and annotations ---------------------------------------------------
    def set_tool(self, tool: str):
        if tool != "hand" and not self.source:
            tool = "hand"
        self.view.set_tool(tool)
        self.tool_buttons[tool].setChecked(True)
        name, (glyph, key, tip) = TOOL_NAMES[tool], TOOL_INFO[tool]
        self.tool_title.setText(f"<b>{name}</b>")
        self.tool_title.setToolTip(tip)
        ann = tool in annotate.KINDS
        for w in self.crop_opts:
            w.setVisible(tool == "crop")
        self.hand_hint.setVisible(tool == "hand")
        for w in self.ann_opts:
            w.setVisible(ann)
        if ann:
            colored = tool != "blur"
            for w in [self.color_lbl, *self.swatches.values(), self.more_color]:
                w.setVisible(colored)
            for w in (self.width_lbl, self.width_spin):
                w.setVisible(tool in ("arrow", "ellipse", "rect"))
            for w in (self.text_edit, self.size_lbl, self.size_spin, self.bg_chk):
                w.setVisible(tool == "text")
            self._load_style_controls(self.view.selected_ann() if (a := self.view.selected_ann()) and a["kind"] == tool else None)
        if tool != "text" and self.text_edit.hasFocus():
            self.view.setFocus()
        if self.source:
            self.statusBar().showMessage(f"{name}: {tip}", 6000)

    def toggle_tool(self, tool: str):
        self.set_tool("hand" if self.view.tool == tool and tool != "hand" else tool)

    def toggle_crop_mode(self):  # kept for scripts and tests that used the v1.x name
        self.toggle_tool("crop")

    def _style_for(self, kind: str) -> dict:
        st: dict = {}
        if kind in self.tool_colors:
            st["color"] = self.tool_colors[kind]
        if kind in ("arrow", "ellipse", "rect"):
            st["width"] = self.tool_style["width"]
        if kind == "text":
            st["size"] = self.tool_style["size"]  # 0 = derive from the box drawn
            st["background"] = self.tool_style["background"]
        return st

    def _load_style_controls(self, a: dict | None):
        """Show the selected mark's style (or the tool defaults) in the options bar."""
        tool = a["kind"] if a else self.view.tool
        color = (a or {}).get("color", self.tool_colors.get(tool, "#ff2020"))
        for c, b in self.swatches.items():
            b.setChecked(c.lower() == color.lower())
        for w, key, default in ((self.width_spin, "width", self.tool_style["width"]),
                                (self.size_spin, "size", self.tool_style["size"] or 36)):
            w.blockSignals(True)
            w.setValue(int((a or {}).get(key, default)))
            w.blockSignals(False)
        self.bg_chk.blockSignals(True)
        self.bg_chk.setChecked(bool((a or {}).get("background", self.tool_style["background"])))
        self.bg_chk.blockSignals(False)
        self.text_edit.blockSignals(True)
        self.text_edit.setText((a or {}).get("text", "") if a and a["kind"] == "text" else "")
        self.text_edit.blockSignals(False)

    def _set_style(self, key: str, value):
        """An options-bar change: applies to the selected mark (if it has that property) and the tool default."""
        a = self.view.selected_ann()
        if key == "color":
            target = a["kind"] if a else self.view.tool
            if target in self.tool_colors:
                self.tool_colors[target] = value
        else:
            self.tool_style[key] = value
        if a is not None and (key in a or (key == "color" and a["kind"] != "blur")):
            self._push_undo()
            a[key] = value
            self.view.refresh()
            self._annotations_changed()

    def _set_color(self, c: str):
        self._set_style("color", c)
        self._load_style_controls(self.view.selected_ann())

    def _pick_color(self):
        c = QColorDialog.getColor(QColor(self.tool_colors.get(self.view.tool, "#ff2020")), self, "Annotation colour")
        if c.isValid():
            self._set_color(c.name())

    def _push_undo(self):
        self.undo_stack.append((self.index, copy.deepcopy(self.view.anns)))
        del self.undo_stack[:-200]

    def undo(self):
        if not self.undo_stack or not self.source:
            self.statusBar().showMessage("Nothing to undo", 2000)
            return
        index, snap = self.undo_stack.pop()
        if index != self.index:
            self.goto(index)
        self.ann_store.setdefault(index, [])[:] = snap
        self.view.anns = self.ann_store[index]
        self.view.select(-1)
        self.view.refresh()
        self._annotations_changed()

    def _annotations_changed(self):
        n = len(self.view.anns)
        self.ann_section.set_title(f"Annotations · {n}" if n else "Annotations")
        if n and not self.ann_section.expanded:
            self.ann_section.set_expanded(True)
        self.ann_list.blockSignals(True)
        self.ann_list.clear()
        for a in self.view.anns:
            self.ann_list.addItem(annotate.describe(a))
        self.ann_list.setCurrentRow(self.view.selected)
        self.ann_list.blockSignals(False)
        self._update_marks()
        self._update_save_label()

    def _selection_changed(self, i: int):
        self.ann_list.blockSignals(True)
        self.ann_list.setCurrentRow(i)
        self.ann_list.blockSignals(False)
        a = self.view.selected_ann()
        if a is not None and a["kind"] != self.view.tool and self.view.tool != "hand":
            self.set_tool("hand")
        if a is not None:
            # show its controls: switch the options bar to its kind without leaving Hand
            for w in self.ann_opts:
                w.setVisible(False)
            self.hand_hint.setVisible(False)
            colored = a["kind"] != "blur"
            for w in [self.color_lbl, *self.swatches.values(), self.more_color]:
                w.setVisible(colored)
            for w in (self.width_lbl, self.width_spin):
                w.setVisible("width" in a)
            for w in (self.text_edit, self.size_lbl, self.size_spin, self.bg_chk):
                w.setVisible(a["kind"] == "text")
            self._load_style_controls(a)
        elif self.view.tool == "hand":
            for w in self.ann_opts:
                w.setVisible(False)
            self.hand_hint.setVisible(True)

    def _edit_text(self):
        a = self.view.selected_ann()
        if a is None or a["kind"] != "text":
            return
        self._selection_changed(self.view.selected)
        self.text_edit.setVisible(True)
        self.text_edit.setFocus()
        self.text_edit.selectAll()

    def _text_typed(self, text: str):
        a = self.view.selected_ann()
        if a is not None and a["kind"] == "text":
            a["text"] = text
            self.view.refresh()
            self._annotations_changed()

    def _text_done(self):
        a = self.view.selected_ann()
        if a is not None and a["kind"] == "text" and not a.get("text"):
            self.view.delete_selected()
            self.undo_stack.pop() if self.undo_stack else None
        self.view.setFocus()

    def delete_annotation(self):
        if not self.view.delete_selected():
            self.statusBar().showMessage("No mark selected: click one with the Hand tool (H)", 3000)

    def clear_annotations(self):
        if self.view.anns:
            self._push_undo()
            self.view.anns.clear()
            self.view.select(-1)
            self.view.refresh()
            self._annotations_changed()

    def bump_size(self, d: int):
        """[ / ]: text size of the selected text box, else line width of the selected mark / the tool."""
        a = self.view.selected_ann()
        if a is not None and a["kind"] == "text":
            self.size_spin.setValue(max(6, round(a.get("size", 36) * (1.15 if d > 0 else 1 / 1.15))))
        elif (a is not None and "width" in a) or self.view.tool in ("arrow", "ellipse", "rect"):
            self.width_spin.setValue(self.width_spin.value() + d)

    def loupe_by(self, f: float):
        if self.view.loupe_on:
            self.view.loupe.factor = max(1.5, min(self.view.loupe.factor * f, 32.0))
            self.view._update_loupe()
            self._show_zoom(self.view.zoom())

    def escape(self):
        """Esc backs out one step: a drag in progress, then the selection, then the crop, then the tool."""
        if self.view.cancel_drag():
            return
        if self.view.selected >= 0:
            self.view.select(-1)
        elif self.view.crop is not None and self.view.tool in ("crop", "hand"):
            self.clear_crop()
        elif self.view.tool != "hand":
            self.set_tool("hand")
        elif not self.view.fit_mode:
            self.view.fit()

    def clear_crop(self):
        """X (or the ✕ on the crop bar): remove the crop rectangle."""
        if self.view.crop is not None:
            self.view.cancel_drag()
            self.view.set_crop(None)
            self.view.toast.show_message("Crop cleared", "info", 1200)

    def _update_marks(self):
        marks = {i: MARK_SAVED for i in self.saved_frames}
        marks.update({i: MARK_ANNOTATED for i, anns in self.ann_store.items() if anns})
        self.timeline.set_marks(marks)

    def jump_mark(self, direction: int):
        marks = sorted({i for i, a in self.ann_store.items() if a} | self.saved_frames)
        target = next((m for m in (marks if direction > 0 else reversed(marks)) if (m - self.index) * direction > 0), None)
        if target is None:
            self.statusBar().showMessage("No more annotated or saved frames that way", 2500)
        else:
            self.goto(target)

    def _focus_frame(self):
        self.show_page(0)
        self.frame_spin.setFocus()
        self.frame_spin.selectAll()

    def _focus_time(self):
        self.show_page(0)
        self.time_edit.setFocus()
        self.time_edit.selectAll()

    def show_page(self, i: int):
        if self.source:
            self.stack.setCurrentWidget(self.pages)
            self.pages.setCurrentIndex(i)

    def _show_pixel(self, x: int, y: int):
        img = self.view.image
        rgb = ""
        if img is not None and 0 <= x < img.width() and 0 <= y < img.height():
            c = img.pixelColor(x, y)
            rgb = f"  RGB {c.red()},{c.green()},{c.blue()}"
        self.pixel_label.setText(f"px {x},{y}{rgb}")
        self.ro_px.setText(f"x {x}  y {y}{rgb}")

    def _update_save_label(self):
        crop = self.view.crop_tuple()
        n = len(self.view.anns) if self.burn_chk.isChecked() else 0
        what = f"Save crop  {crop[2]} × {crop[3]}" if crop else "Save frame"
        self.save_btn.setText(what)
        marks = f" + {n} mark{'s' if n > 1 else ''}" if n else ""
        self.save_hint.setText(f"{self.format_combo.currentText().upper()}{marks}  ·  Ctrl+S or Enter")

    def save_smart(self):
        """Ctrl+S: the crop if one is drawn, else the whole frame. Works wherever the focus is
        (v1.7 ignored it while the Frame or Time box had focus)."""
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QAbstractSpinBox)):
            self._enter_commit(fw)
        self._save_drawn()

    def _enter(self):
        """Enter: confirm the entry if a text box has focus, else save like Ctrl+S."""
        fw = QApplication.focusWidget()
        if isinstance(fw, (QLineEdit, QAbstractSpinBox)):
            self._enter_commit(fw)
            return
        self._save_drawn()

    def _enter_commit(self, fw):
        """Apply what was typed in fw (text label, time, frame) and hand focus back to the frame."""
        if fw is self.text_edit:
            self._text_done()
        elif fw is self.time_edit:
            self._time_entered()
            self.view.setFocus()
        else:
            fw.clearFocus()  # QSpinBox applies its value on focus out
            self.view.setFocus()

    # -- welcome and menus ----------------------------------------------------
    def _welcome_page(self) -> QWidget:
        """Shown in place of the frame view until a video is opened."""
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.addStretch()
        title = QLabel("<span style='font-size:22pt; font-weight:600'>Video Frame Extractor</span>")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text = QLabel(
            "Step through a video frame by frame, zoom and magnify, crop, and save the frames you need.<br>"
            "Open a video, drop one on this window, or try the demo clip."
        )
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text.setWordWrap(True)
        text.setObjectName("muted")
        row = QHBoxLayout()
        row.addStretch()
        open_btn = _button("Open video…", self.open_dialog, "Ctrl+O")
        open_btn.setObjectName("primary")
        open_btn.setMinimumWidth(160)
        row.addWidget(open_btn)
        row.addSpacing(8)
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
        lay.addSpacing(14)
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
        for text, slot in (("&Save (crop if drawn, else frame)\tCtrl+S", self.save_smart),
                           ("Save &full frame\tCtrl+Shift+S", self.save_current),
                           ("Save &view (what is on screen)\tCtrl+Alt+S", self.save_view)):
            f.addAction(text, slot)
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
        ks = h.addAction("&Keyboard shortcuts\tF1", self.show_shortcuts)
        ks.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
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
            self.stack.setCurrentWidget(self.pages)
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
        self.total_label.setText(f"/ {last}  ·  {info.fps:.3f}".rstrip("0").rstrip(".") + f" fps {core.frame_rate_mode(src.probe())}")
        self.setWindowTitle(
            f"{info.path.name} — {info.width}×{info.height}, {core.format_timecode(info.duration_s)} — Video Frame Extractor"
        )
        self.stack.setCurrentWidget(self.pages)
        self.pages.setCurrentIndex(0)
        self.view.image = None  # reset crop for the new clip
        self.ann_store, self.undo_stack, self.saved_frames = {}, [], set()
        self._rec = src.recorded_at()
        self._set_enabled(True)
        self.index = -1
        self.goto(0)
        self._aspect_from_buttons()
        self._update_out_label()
        self._update_count()
        self._update_marks()
        self.meta_page.set_source(src)
        self.view.setFocus()
        if self.project:
            projects.set_last_clip(self.project, src.path)
        if recent.get("clips", src.path) is None:
            self._remember_clip()  # first open: thumbnail of frame 0
        else:
            recent.touch("clips", src.path)  # keep its stored position and thumbnail
        self._refresh_recent()

    def _set_enabled(self, on: bool):
        for w in (self.timeline, self.frame_spin, self.time_edit, self.save_btn, self.save_full_btn, self.save_view_btn,
                  self.run_btn, self.mute_btn, *self.transport_buttons, *self.view_opts, self.loupe_btn,
                  *self.tool_buttons.values()):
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
        self.mute_btn.setIcon(glyph_icon("mute" if self.mute_btn.isChecked() else "volume"))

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
        self.play_btn.setIcon(glyph_icon("pause" if state == QMediaPlayer.PlaybackState.PlayingState else "play"))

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
        if self.view._drag:
            self.view.cancel_drag()
        self.view.show_frame(frame, self.ann_store.setdefault(index, []))
        self._annotations_changed()
        self._show_position(index)

    def _show_position(self, index: int):
        self.timeline.set_position(index)
        self.frame_spin.blockSignals(True)
        self.frame_spin.setValue(index)
        self.frame_spin.blockSignals(False)
        t = self.source.frame_to_seconds(index)
        self.time_edit.setText(core.format_timecode(t))
        self.ro_frame.setText(f"{index} <span style='font-size:11pt; color:#8e9199'>/ {max(self.source.info.frame_count - 1, 0)}</span>")
        self.ro_time.setText(core.format_timecode(t))
        if self._rec:
            at = (self._rec[0] + timedelta(seconds=t)).astimezone()
            self.ro_rec.setText(f"{at:%Y-%m-%d}\n{at:%H:%M:%S.%f}"[:-3] + f" {at:%z}")
            self.ro_rec.setToolTip(f"Recording start + {t:.3f} s. Start from: {self._rec[1]}")
        else:
            self.ro_rec.setText("not in the clip's metadata")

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
        self.zoom_label.setText(f"{z * 100:.0f}%")
        self.loupe_btn.setText(f"Magnifier {self.view.loupe.factor:.1f}×" if self.view.loupe_on else "Magnifier")

    # -- crop --------------------------------------------------------------
    def _choose_ratio(self, name: str):
        self._ratio_name = name
        self.aspect_ratio.setText(f"{name} ▾")
        self.aspect_ratio.setChecked(True)
        self._aspect_from_buttons()

    def _aspect_from_buttons(self):
        """Free / Clip / a fixed ratio, from the toggle buttons in the crop options bar (T-12)."""
        if self.aspect_clip.isChecked():
            preset = (self.source.info.width, self.source.info.height) if self.source else None
        elif self.aspect_ratio.isChecked():
            preset = core.ASPECT_PRESETS[self._ratio_name]
        else:
            preset = None
        self.view.set_aspect(preset)

    def _crop_changed(self, crop):
        if crop is None:
            self.crop_label.setText("Drag on the image to crop")
        else:
            x, y, w, h = crop
            self.crop_label.setText(f"{w} × {h} px at {x}, {y}")
        self._update_save_label()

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
            anns = [a for a in self.view.anns if a["kind"] != "text" or a.get("text")] if self.burn_chk.isChecked() else None
            path = core.save_single(self.source, self.index, self._out_dir("manual"), self.format_combo.currentText(),
                                    crop, overlay=self.overlay_chk.isChecked(), annotations=anns or None)
        except Exception as exc:
            QMessageBox.critical(self, "Save failed", str(exc))
            return False
        what = "crop of frame" if crop else "frame"
        marks = f" with {len(anns)} mark{'s' if len(anns) > 1 else ''}" if anns else ""
        self.statusBar().showMessage(f"Saved {what} {self.index}{marks} → {path}", 8000)
        size = f"  {crop[2]} × {crop[3]}" if crop else ""
        self.view.toast.show_message(f"✓  Saved {'crop' if crop else 'frame'} {self.index}{size}{marks}", ms=1600)
        self.saved_frames.add(self.index)
        self._update_marks()
        if self.project:  # the project card shows the latest extraction
            img = cv2.imread(str(path))
            thumb = recent.write_thumb(self.project, img) if img is not None else None
            recent.touch("projects", self.project, thumb=thumb)
        return True

    def save_view(self):
        """Save exactly what is on screen: the zoomed-in, panned part of the frame (Ctrl+Alt+S)."""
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

    def save_current(self):
        self._save(None)

    def _save_drawn(self):
        """Ctrl+S / Enter / Save crop: save the drawn crop (else the frame). After a crop is saved the
        crop is cleared and the tool goes back to Hand, so the next step starts clean."""
        crop = self.view.crop_tuple()
        if self._save(crop) and crop:
            self.view.set_crop(None)
            if self.view.tool == "crop":
                self.set_tool("hand")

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
    apply_theme(app)
    w = MainWindow(args.video, args.out, args.at)
    w.show()
    return app.exec()
