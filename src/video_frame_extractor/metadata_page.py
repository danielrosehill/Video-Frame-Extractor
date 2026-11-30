"""Metadata page: a full-page inspector for the open clip.

Left: summary cards (mediainfo.sections) with the source hashes. Right: every ffprobe field in
a filterable tree. Buttons copy a text report or export the raw JSON (ffprobe + hashes)."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QGuiApplication
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import core, mediainfo


def _value_label(text: str, mono: bool = False) -> QLabel:
    lab = QLabel(text)
    lab.setWordWrap(True)
    lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if mono:
        f = QFont("monospace")
        f.setStyleHint(QFont.StyleHint.Monospace)
        lab.setFont(f)
    return lab


class MetadataPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.source: core.VideoSource | None = None
        self.title = QLabel("<h2>No clip open</h2>")
        self.title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.copy_btn = QPushButton("Copy report")
        self.copy_btn.setToolTip("Copy the summary and hashes as plain text")
        self.copy_btn.clicked.connect(self.copy_report)
        self.export_btn = QPushButton("Export JSON…")
        self.export_btn.setToolTip("Save every ffprobe field plus MD5 / SHA-1 / SHA-256 as JSON")
        self.export_btn.clicked.connect(self.export_json)
        head = QHBoxLayout()
        head.addWidget(self.title, 1)
        head.addWidget(self.copy_btn)
        head.addWidget(self.export_btn)

        self.cards = QWidget()
        cl = QHBoxLayout(self.cards)
        cl.setContentsMargins(0, 0, 8, 0)
        self.cols = (QVBoxLayout(), QVBoxLayout())
        for c in self.cols:
            cl.addLayout(c, 1)
        cards_scroll = QScrollArea()
        cards_scroll.setWidget(self.cards)
        cards_scroll.setWidgetResizable(True)
        cards_scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Filter all fields (e.g. creation, rotation, location)…")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._apply_filter)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Field", "Value"])
        self.tree.setColumnWidth(0, 220)
        self.tree.setAlternatingRowColors(True)
        raw = QWidget()
        rl = QVBoxLayout(raw)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel("<b>All fields (ffprobe)</b>"))
        rl.addWidget(self.filter)
        rl.addWidget(self.tree, 1)

        split = QSplitter()
        split.addWidget(cards_scroll)
        split.addWidget(raw)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setChildrenCollapsible(False)
        cards_scroll.setMinimumWidth(640)
        raw.setMinimumWidth(320)
        split.setSizes([1200, 700])

        lay = QVBoxLayout(self)
        lay.addLayout(head)
        lay.addWidget(split, 1)

        self.hash_labels: dict[str, QLabel] = {}
        self.hash_timer = QTimer(self, interval=400)
        self.hash_timer.timeout.connect(self._poll_hashes)

    # -- fill ----------------------------------------------------------------------
    def set_source(self, source: core.VideoSource) -> None:
        self.source = source
        self.title.setText(f"<h2>{source.path.name}</h2>")
        for c in self.cols:
            while c.count():
                w = c.takeAt(0).widget()
                if w:
                    w.setParent(None)
        self.hash_labels.clear()
        secs = mediainfo.sections(source)
        # two columns: File (+ hashes) and Recording on the left, streams and container on the right
        for title, rows in secs:
            box = QGroupBox(title)
            form = QFormLayout(box)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            for k, v in rows:
                form.addRow(QLabel(f"<b>{k}</b>"), _value_label(v))
                if title == "Recording" and k == "Location" and (loc := mediainfo.location(source.probe())):
                    lat, lon, _ = loc[1]
                    link = QLabel(f'<a href="https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=18/{lat}/{lon}">Open in OpenStreetMap</a>')
                    link.linkActivated.connect(lambda url: QDesktopServices.openUrl(QUrl(url)))
                    form.addRow("", link)
            if title == "File":
                for name in ("md5", "sha1", "sha256"):
                    lab = _value_label("computing…", mono=True)
                    self.hash_labels[name] = lab
                    form.addRow(QLabel(f"<b>{name.upper().replace('SHA', 'SHA-')}</b>"), lab)
            self.cols[0 if title in ("File", "Recording") else 1].addWidget(box)
        for c in self.cols:
            c.addStretch()
        self._fill_tree(source.probe())
        self.hash_timer.start()
        self._poll_hashes()

    def _fill_tree(self, probe: dict) -> None:
        t = self.tree
        t.clear()

        def add(parent, key, value):
            if isinstance(value, dict):
                node = QTreeWidgetItem(parent, [str(key)])
                for k, v in value.items():
                    add(node, k, v)
            elif isinstance(value, list):
                node = QTreeWidgetItem(parent, [str(key)])
                for i, v in enumerate(value):
                    add(node, f"[{i}]", v)
            else:
                item = QTreeWidgetItem(parent, [str(key), str(value)])
                item.setToolTip(1, str(value))

        add(t, "format", probe.get("format", {}))
        for st in probe.get("streams", []):
            add(t, f"stream {st.get('index')} ({st.get('codec_type')})", st)
        t.expandToDepth(0)
        self._apply_filter(self.filter.text())

    def _apply_filter(self, text: str) -> None:
        text = text.strip().lower()

        def visit(item: QTreeWidgetItem) -> bool:
            own = not text or text in item.text(0).lower() or text in item.text(1).lower()
            child_hit = False
            for i in range(item.childCount()):
                child_hit |= visit(item.child(i))
            show = own or child_hit
            item.setHidden(not show)
            if text and child_hit:
                item.setExpanded(True)
            return show

        for i in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(i))

    def _poll_hashes(self) -> None:
        if not self.source or not self.source._sha.done():
            return
        self.hash_timer.stop()
        try:
            hs = self.source.hashes()
        except Exception as exc:  # file vanished, etc.
            for lab in self.hash_labels.values():
                lab.setText(f"failed: {exc}")
            return
        for name, lab in self.hash_labels.items():
            lab.setText(hs[name])

    # -- actions ---------------------------------------------------------------------
    def _hashes(self) -> dict[str, str] | None:
        return self.source.hashes() if self.source and self.source._sha.done() else None

    def copy_report(self) -> None:
        if self.source:
            QGuiApplication.clipboard().setText(mediainfo.report(self.source, self._hashes()))

    def export_json(self) -> None:
        if not self.source:
            return
        default = str(self.source.path.with_name(self.source.path.stem + "_metadata.json"))
        path, _ = QFileDialog.getSaveFileName(self, "Export metadata", default, "JSON (*.json)")
        if not path:
            return
        data = {"file": str(self.source.path), "size_bytes": self.source.path.stat().st_size,
                "hashes": self.source.hashes(), "ffprobe": self.source.probe()}
        try:
            Path(path).write_text(json.dumps(data, indent=2) + "\n")
        except OSError as exc:
            QMessageBox.critical(self, "Export failed", str(exc))
