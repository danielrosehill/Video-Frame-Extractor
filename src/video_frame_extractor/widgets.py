"""Small Qt building blocks for the main window: dark theme, collapsible sections,
the on-image save toast and the floating crop bar. No app logic here."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt, QTimer, Signal
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

ACCENT_HEX = "#f5b800"
BG, PANEL, RAISED, BORDER, TEXT, MUTED = "#17181b", "#1f2024", "#2a2c31", "#34363c", "#e6e6e6", "#8e9199"

QSS = f"""
QMainWindow, QDialog {{ background: {BG}; }}
QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {BORDER}; padding: 4px 6px; }}
QMenuBar {{ background: {BG}; }}
QMenu {{ background: {PANEL}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 5px 22px 5px 14px; border-radius: 4px; }}
QMenu::item:selected {{ background: {RAISED}; }}
QStatusBar {{ background: {BG}; color: {MUTED}; }}
QStatusBar::item {{ border: none; }}

QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 7px 16px; border: none;
               border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT_HEX}; }}
QTabBar::tab:hover:!selected {{ color: {TEXT}; }}

QPushButton, QToolButton {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 5px;
                            padding: 4px 10px; color: {TEXT}; }}
QPushButton:hover, QToolButton:hover {{ background: #33363c; border-color: #44474e; }}
QPushButton:pressed, QToolButton:pressed {{ background: #22242a; }}
QPushButton:checked, QToolButton:checked {{ background: #3d3522; border-color: {ACCENT_HEX}; color: {ACCENT_HEX}; }}
QPushButton:disabled, QToolButton:disabled {{ color: #5a5d64; background: {PANEL}; }}
QToolButton::menu-button {{ border: none; width: 14px; }}
QPushButton#primary {{ background: {ACCENT_HEX}; color: #16130a; border: none; font-weight: 600;
                       padding: 9px 12px; font-size: 11pt; }}
QPushButton#primary:hover {{ background: #ffc61a; }}
QPushButton#primary:disabled {{ background: #4a4330; color: #8a826c; }}
QToolButton#flat, QPushButton#flat {{ background: transparent; border: 1px solid transparent; }}
QToolButton#flat:hover, QPushButton#flat:hover {{ background: {RAISED}; border-color: {BORDER}; }}

QToolButton#tool {{ background: transparent; border: 1px solid transparent; border-radius: 7px;
                    padding: 0; }}
QToolButton#tool:hover {{ background: {RAISED}; }}
QToolButton#tool:checked {{ background: {ACCENT_HEX}; color: #16130a; border: none; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ background: {BG}; border: 1px solid {BORDER};
    border-radius: 5px; padding: 3px 6px; selection-background-color: {ACCENT_HEX}; selection-color: black; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {ACCENT_HEX}; }}
QComboBox QAbstractItemView {{ background: {PANEL}; border: 1px solid {BORDER}; }}
QListWidget {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 5px; }}
QListWidget::item {{ padding: 3px 4px; }}
QListWidget::item:selected {{ background: #3d3522; color: {ACCENT_HEX}; }}
QProgressBar {{ background: {BG}; border: 1px solid {BORDER}; border-radius: 5px; text-align: center; }}
QProgressBar::chunk {{ background: {ACCENT_HEX}; border-radius: 4px; }}
QCheckBox {{ spacing: 7px; }}
QGroupBox {{ border: 1px solid {BORDER}; border-radius: 8px; margin-top: 14px; padding-top: 6px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {MUTED}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}

QFrame#card {{ background: {PANEL}; border: 1px solid {BORDER}; border-radius: 9px; }}
QFrame#bar {{ background: {PANEL}; border: none; border-radius: 0; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#cardTitle {{ color: {MUTED}; font-size: 8.5pt; font-weight: 600; letter-spacing: 1px; }}
QToolButton#sectionHeader {{ background: transparent; border: none; color: {TEXT}; font-weight: 600;
                             padding: 6px 2px; text-align: left; }}
QToolButton#sectionHeader:hover {{ color: {ACCENT_HEX}; }}
"""


def apply_theme(app: QApplication) -> None:
    """Fusion + a dark palette + QSS: one consistent look on any desktop (KDE, GNOME, none)."""
    app.setStyle("Fusion")
    pal = QPalette()
    for role, color in (
        (QPalette.ColorRole.Window, BG), (QPalette.ColorRole.WindowText, TEXT),
        (QPalette.ColorRole.Base, BG), (QPalette.ColorRole.AlternateBase, PANEL),
        (QPalette.ColorRole.Text, TEXT), (QPalette.ColorRole.Button, RAISED),
        (QPalette.ColorRole.ButtonText, TEXT), (QPalette.ColorRole.Highlight, ACCENT_HEX),
        (QPalette.ColorRole.HighlightedText, "#000000"), (QPalette.ColorRole.ToolTipBase, RAISED),
        (QPalette.ColorRole.ToolTipText, TEXT), (QPalette.ColorRole.PlaceholderText, MUTED),
        (QPalette.ColorRole.Link, ACCENT_HEX),
    ):
        pal.setColor(role, QColor(color))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor("#5a5d64"))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#5a5d64"))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor("#5a5d64"))
    app.setPalette(pal)
    app.setStyleSheet(QSS)


def card(title: str = "") -> tuple[QFrame, QVBoxLayout]:
    """A rounded panel with an optional small-caps title."""
    f = QFrame()
    f.setObjectName("card")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(12, 10, 12, 12)
    lay.setSpacing(8)
    if title:
        t = QLabel(title.upper())
        t.setObjectName("cardTitle")
        lay.addWidget(t)
    return f, lay


def muted(text: str = "", wrap: bool = True) -> QLabel:
    lab = QLabel(text)
    lab.setObjectName("muted")
    lab.setWordWrap(wrap)
    return lab


class Section(QFrame):
    """Accordion section: a header that folds its body away. Collapsed by default."""

    toggled = Signal(bool)

    def __init__(self, title: str, expanded: bool = False):
        super().__init__()
        self.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 2, 10, 2)
        outer.setSpacing(0)
        self.header = QToolButton()
        self.header.setObjectName("sectionHeader")
        self.header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.header.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.header.clicked.connect(lambda: self.set_expanded(not self.expanded))
        self.body = QWidget()
        self.layout_ = QVBoxLayout(self.body)
        self.layout_.setContentsMargins(0, 2, 0, 10)
        self.layout_.setSpacing(7)
        outer.addWidget(self.header)
        outer.addWidget(self.body)
        self._title = title
        self.expanded = not expanded
        self.set_expanded(expanded)

    def set_title(self, title: str) -> None:
        self._title = title
        self._paint_header()

    def _paint_header(self) -> None:
        self.header.setArrowType(Qt.ArrowType.DownArrow if self.expanded else Qt.ArrowType.RightArrow)
        self.header.setText(f"  {self._title}")

    def set_expanded(self, on: bool) -> None:
        if on == self.expanded:
            return
        self.expanded = on
        self.body.setVisible(on)
        self._paint_header()
        self.toggled.emit(on)

    def add(self, w: QWidget) -> QWidget:
        self.layout_.addWidget(w)
        return w


class Toast(QLabel):
    """A pill that appears over the frame for a moment ("✓ Saved crop …") then fades out."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(False)
        self._fx = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._fx)
        self._anim = QPropertyAnimation(self._fx, b"opacity", self)
        self._anim.setEasingCurve(QEasingCurve.Type.InQuad)
        self._anim.finished.connect(lambda: self.hide() if self._fx.opacity() < 0.05 else None)
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._fade)
        self.hide()

    def show_message(self, html: str, kind: str = "ok", ms: int = 2600) -> None:
        colors = {"ok": ("#1e3a26", "#4cd07d"), "info": ("#2a2c31", "#e6e6e6"), "warn": ("#3d2a1a", "#ffb35c")}
        bg, fg = colors.get(kind, colors["info"])
        self.setStyleSheet(f"QLabel {{ background: {bg}; color: {fg}; border: 1px solid {fg}55; border-radius: 16px;"
                           f" padding: 8px 18px; font-size: 11pt; font-weight: 600; }}")
        self.setText(html)
        self.adjustSize()
        self.reposition()
        self._anim.stop()
        self._fx.setOpacity(1.0)
        self.show()
        self.raise_()
        self._timer.start(ms)

    def reposition(self) -> None:
        p = self.parentWidget()
        if p is not None:
            self.move((p.width() - self.width()) // 2, 18)

    def _fade(self) -> None:
        self._anim.setDuration(500)
        self._anim.setStartValue(1.0)
        self._anim.setEndValue(0.0)
        self._anim.start()


class CropBar(QFrame):
    """Floating bar under the crop rectangle: its size and the two things you do next (save, clear)."""

    saveClicked = Signal()
    clearClicked = Signal()

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("cropbar")
        self.setStyleSheet(
            f"QFrame#cropbar {{ background: rgba(20,21,24,235); border: 1px solid {BORDER}; border-radius: 9px; }}"
            f"QLabel {{ color: {TEXT}; background: transparent; padding: 0 4px; font-weight: 600; }}"
            "QPushButton { padding: 4px 10px; }")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 5, 6, 5)
        lay.setSpacing(6)
        self.size_label = QLabel()
        self.save_btn = QPushButton("Save crop  Ctrl+S")
        self.save_btn.setObjectName("primary")
        self.save_btn.setStyleSheet("padding: 4px 12px; font-size: 10pt;")
        self.clear_btn = QPushButton("✕  X")
        self.clear_btn.setToolTip("Clear the crop (X)")
        for b in (self.save_btn, self.clear_btn):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self.saveClicked)
        self.clear_btn.clicked.connect(self.clearClicked)
        lay.addWidget(self.size_label)
        lay.addWidget(self.save_btn)
        lay.addWidget(self.clear_btn)
        self.hide()

    def place(self, rect_px, w: int, h: int) -> None:
        """rect_px: the crop rectangle in viewport pixels (QRect). Sits below it, or above / inside
        when there is no room, always kept inside the viewport."""
        self.size_label.setText(f"{w} × {h}")
        self.adjustSize()
        vp = self.parentWidget().rect()
        x = rect_px.center().x() - self.width() // 2
        y = rect_px.bottom() + 10
        if y + self.height() > vp.bottom() - 6:
            y = rect_px.top() - self.height() - 10
        if y < 6:
            y = rect_px.bottom() - self.height() - 10
        x = max(6, min(x, vp.right() - self.width() - 6))
        y = max(6, min(y, vp.bottom() - self.height() - 6))
        self.move(x, y)
        self.show()
        self.raise_()


class ToolButton(QToolButton):
    """Tool-strip button: a big glyph with its shortcut key in the corner."""

    def __init__(self, kind: str, key: str):
        super().__init__()
        self.setObjectName("tool")
        self.setIcon(tool_icon(kind))
        self.setIconSize(QSize(22, 22))
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self._key = key
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(42, 42)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        f = p.font()
        f.setPointSizeF(6.5)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor("#3a3108" if self.isChecked() else MUTED))
        p.drawText(self.rect().adjusted(0, 0, -4, -2), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom, self._key)
        p.end()


def glyph_icon(kind: str, color: str = TEXT, size: int = 18) -> QIcon:
    """Crisp transport icons drawn in code (no emoji-font surprises): play, pause, step_back, step_fwd,
    back, fwd, first, last, volume, mute, folder."""
    pm = QPixmap(size * 2, size * 2)  # 2x for HiDPI
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    s = size * 2

    def tri(x0, x1, y0=0.2, y1=0.8):  # triangle pointing right if x1 > x0
        p.drawPolygon(QPolygonF([QPointF(x0 * s, y0 * s), QPointF(x1 * s, 0.5 * s), QPointF(x0 * s, y1 * s)]))

    def bar(x, w=0.09, y0=0.22, y1=0.78):
        p.drawRoundedRect(QRectF(x * s, y0 * s, w * s, (y1 - y0) * s), 1.5, 1.5)

    if kind == "play":
        tri(0.28, 0.80, 0.16, 0.84)
    elif kind == "pause":
        bar(0.28, 0.14, 0.18, 0.82)
        bar(0.58, 0.14, 0.18, 0.82)
    elif kind == "step_fwd":
        tri(0.22, 0.66)
        bar(0.68)
    elif kind == "step_back":
        tri(0.78, 0.34)
        bar(0.23)
    elif kind == "fwd":
        tri(0.14, 0.50)
        tri(0.50, 0.86)
    elif kind == "back":
        tri(0.86, 0.50)
        tri(0.50, 0.14)
    elif kind == "first":
        tri(0.84, 0.30)
        bar(0.18)
    elif kind == "last":
        tri(0.16, 0.70)
        bar(0.73)
    elif kind in ("volume", "mute"):
        path = QPainterPath()
        path.moveTo(0.14 * s, 0.38 * s)
        path.lineTo(0.30 * s, 0.38 * s)
        path.lineTo(0.52 * s, 0.18 * s)
        path.lineTo(0.52 * s, 0.82 * s)
        path.lineTo(0.30 * s, 0.62 * s)
        path.lineTo(0.14 * s, 0.62 * s)
        path.closeSubpath()
        p.drawPath(path)
        pen = QPen(QColor(color), s * 0.07, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if kind == "volume":
            p.drawArc(QRectF(0.42 * s, 0.30 * s, 0.26 * s, 0.40 * s), -60 * 16, 120 * 16)
            p.drawArc(QRectF(0.42 * s, 0.18 * s, 0.42 * s, 0.64 * s), -60 * 16, 120 * 16)
        else:
            p.drawLine(QPointF(0.64 * s, 0.36 * s), QPointF(0.88 * s, 0.64 * s))
            p.drawLine(QPointF(0.88 * s, 0.36 * s), QPointF(0.64 * s, 0.64 * s))
    elif kind == "folder":
        path = QPainterPath()
        path.moveTo(0.12 * s, 0.26 * s)
        path.lineTo(0.40 * s, 0.26 * s)
        path.lineTo(0.48 * s, 0.34 * s)
        path.lineTo(0.88 * s, 0.34 * s)
        path.lineTo(0.88 * s, 0.78 * s)
        path.lineTo(0.12 * s, 0.78 * s)
        path.closeSubpath()
        p.drawPath(path)
    p.end()
    pm.setDevicePixelRatio(2.0)
    return QIcon(pm)


def _tool_pixmap(kind: str, color: str, size: int) -> QPixmap:
    """One tool icon, line style on a 24-unit grid (2-unit round strokes), drawn at 2x for HiDPI."""
    s = size * 2
    pm = QPixmap(s, s)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(s / 24, s / 24)
    c = QColor(color)
    pen = QPen(c, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    def path(*pts, close=False):
        pa = QPainterPath()
        pa.moveTo(*pts[0])
        for pt in pts[1:]:
            pa.lineTo(*pt)
        if close:
            pa.closeSubpath()
        p.drawPath(pa)

    if kind == "hand":  # pan / move: four-way arrows
        path((12, 2), (12, 22))
        path((2, 12), (22, 12))
        path((9, 5), (12, 2), (15, 5))
        path((9, 19), (12, 22), (15, 19))
        path((5, 9), (2, 12), (5, 15))
        path((19, 9), (22, 12), (19, 15))
    elif kind == "crop":  # the classic crop marks: two interlocking L shapes
        path((6, 2), (6, 18), (22, 18))
        path((2, 6), (18, 6), (18, 22))
    elif kind == "arrow":
        path((5, 19), (19, 5))
        path((9, 5), (19, 5), (19, 15))
    elif kind == "ellipse":
        p.drawEllipse(QRectF(3, 5, 18, 14))
    elif kind == "rect":
        p.drawRoundedRect(QRectF(3, 5, 18, 14), 2, 2)
    elif kind == "box":  # filled box (redaction)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(3, 5, 18, 14), 2, 2)
    elif kind == "blur":  # pixelate: a 3x3 grid of cells at different strengths
        p.setPen(Qt.PenStyle.NoPen)
        alphas = (255, 110, 200, 140, 255, 90, 210, 120, 255)
        for i, a in enumerate(alphas):
            cc = QColor(c)
            cc.setAlpha(a)
            p.setBrush(cc)
            x, y = 3 + (i % 3) * 6.2, 3 + (i // 3) * 6.2
            p.drawRoundedRect(QRectF(x, y, 5.4, 5.4), 1, 1)
    elif kind == "text":
        path((4, 7), (4, 4), (20, 4), (20, 7))
        path((12, 4), (12, 20))
        path((9, 20), (15, 20))
    p.end()
    pm.setDevicePixelRatio(2.0)
    return pm


def tool_icon(kind: str, size: int = 22) -> QIcon:
    """Light icon normally, dark on the yellow checked state."""
    icon = QIcon()
    icon.addPixmap(_tool_pixmap(kind, TEXT, size), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(_tool_pixmap(kind, "#16130a", size), QIcon.Mode.Normal, QIcon.State.On)
    icon.addPixmap(_tool_pixmap(kind, "#5a5d64", size), QIcon.Mode.Disabled, QIcon.State.Off)
    icon.addPixmap(_tool_pixmap(kind, "#5a5d64", size), QIcon.Mode.Disabled, QIcon.State.On)
    return icon
