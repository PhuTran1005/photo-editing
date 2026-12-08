"""Session versions strip: original + generated versions, with actions."""

from __future__ import annotations

import time

import numpy as np
from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea, QToolButton, QVBoxLayout,
                               QWidget)

from .. import imaging
from . import icons
from .theme import T, set_icon
from .widgets import ElidedLabel, clear_layout, label


def thumb_pixmap(arr: np.ndarray, frame, size: int = 64) -> QPixmap:
    x, y, s = frame
    crop = np.ascontiguousarray(arr[y:y + s, x:x + s])
    px = size * 2
    small = imaging.resize(crop, (px, px))
    img = QImage(small.data, px, px, 3 * px, QImage.Format_RGB888).copy()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(2)
    return pm


class VersionCard(QFrame):
    clicked = Signal(str)
    menuRequested = Signal(str, QPoint)

    def __init__(self, version, pixmap: QPixmap | None, selected: bool, comparing: bool = False, parent=None):
        super().__init__(parent)
        self.vid = version.id
        self.setProperty("role", "tile")
        self.setProperty("selected", "true" if selected else "false")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(232, 76)
        self.setAccessibleName(f"{version.label}: {version.title}" + (" (selected)" if selected else ""))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 6, 4, 6)
        lay.setSpacing(10)
        pic = QLabel()
        pic.setFixedSize(64, 64)
        pic.setStyleSheet(f"background: {T().c('sunken')}; border-radius: 5px;")
        if pixmap is not None:
            pic.setPixmap(pixmap)
        lay.addWidget(pic)
        col = QVBoxLayout()
        col.setSpacing(1)
        when = time.strftime("%H:%M", time.localtime(version.created_at))
        top = "Original" if version.kind == "original" else f"{version.label} · {when}"
        col.addWidget(label(top, "caption"))
        title = ElidedLabel(version.title if version.kind == "edit" else "Your photo", "h3", Qt.ElideRight)
        title.setTextInteractionFlags(Qt.NoTextInteraction)
        col.addWidget(title)
        if version.kind == "original":
            meta = ""
        else:
            bits = ["Instant · no AI"] if version.params.get("kind") == "touchup" else []
            if version.params.get("steps"):
                bits.append(f"{version.params['steps']} steps")
            if version.runtime_s is not None and not bits:
                bits.append(f"{version.runtime_s:.0f} s")
            meta = " · ".join(bits) or "Generated"
        if meta:
            col.addWidget(label(meta, "caption"))
        col.addStretch(1)
        lay.addLayout(col, 1)
        side = QVBoxLayout()
        side.setSpacing(0)
        if version.kind == "original":
            lock = QLabel()
            lock.setPixmap(icons.pixmap("lock", T().c("text_subtle"), 14))
            lock.setToolTip("The original is read-only and can't be deleted from the app")
            side.addWidget(lock, 0, Qt.AlignTop)
        else:
            more = QToolButton()
            more.setAccessibleName(f"Actions for {version.label}")
            more.setToolTip("Version actions")
            set_icon(more, "more", "text_muted", 16)
            more.setCursor(Qt.PointingHandCursor)
            more.clicked.connect(lambda: self.menuRequested.emit(self.vid, more.mapToGlobal(QPoint(0, more.height()))))
            side.addWidget(more, 0, Qt.AlignTop)
        side.addStretch(1)
        lay.addLayout(side)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self.vid)
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit(self.vid)
            return
        if e.key() == Qt.Key_Menu:
            self.menuRequested.emit(self.vid, self.mapToGlobal(QPoint(10, self.height())))
            return
        super().keyPressEvent(e)

    def contextMenuEvent(self, e):
        self.menuRequested.emit(self.vid, e.globalPos())


class Filmstrip(QFrame):
    selectRequested = Signal(str)
    actionRequested = Signal(str, str)     # action, version id
    variationRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("role", "strip")
        self.setFixedHeight(130)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 8, 16, 10)
        outer.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(label("Versions", "h3"))
        head.addStretch(1)
        self.storage = label("", "caption")
        head.addWidget(self.storage)
        outer.addLayout(head)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        holder = QWidget()
        self.row = QHBoxLayout(holder)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(10)
        self.scroll.setWidget(holder)
        outer.addWidget(self.scroll)
        self._thumbs: dict = {}
        self.busy = False
        self.add_btn: QPushButton | None = None

    def set_variation_enabled(self, enabled: bool) -> None:
        if self.add_btn is not None:
            self.add_btn.setEnabled(enabled)

    def thumbnail(self, session, version) -> QPixmap | None:
        key = (session.id, version.id, tuple(session.frame))
        if key in self._thumbs:
            return self._thumbs[key]
        pm = None
        if version.image is not None:
            pm = thumb_pixmap(version.image, session.frame)
        elif session.dir and version.thumb and (session.dir / version.thumb).exists():
            raw = QPixmap(str(session.dir / version.thumb))
            if not raw.isNull():
                pm = raw.scaled(128, 128, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                pm.setDevicePixelRatio(2)
        if pm is not None:
            self._thumbs[key] = pm
        return pm

    def set_session(self, session, can_variation: bool) -> None:
        clear_layout(self.row)
        self.add_btn = None
        if session is None:
            return
        if session.persist:
            self.storage.setText("Saved automatically")
            self.storage.setToolTip("Versions are saved in this session's private folder on this computer")
        else:
            self.storage.setText("Memory only")
            self.storage.setToolTip("Nothing is written to disk until you export")
        for v in session.versions:
            card = VersionCard(v, self.thumbnail(session, v), v.id == session.active_id)
            card.clicked.connect(self.selectRequested.emit)
            card.menuRequested.connect(self._menu)
            self.row.addWidget(card)
        add = QPushButton("  New variation")
        add.setCursor(Qt.PointingHandCursor)
        add.setFixedSize(150, 76)
        set_icon(add, "plus", "text_muted", 16)
        add.setStyleSheet(f"QPushButton {{ border: 1px dashed {T().c('border_strong')}; border-radius: 8px;"
                          f" background: transparent; color: {T().c('text_muted')}; }}"
                          f"QPushButton:hover {{ background: {T().c('surface_alt')}; }}"
                          f"QPushButton:disabled {{ color: {T().c('text_disabled')}; }}")
        add.setToolTip("Run the current prompt and mask again with a new seed")
        add.setEnabled(can_variation)
        add.clicked.connect(self.variationRequested.emit)
        self.add_btn = add
        self.row.addWidget(add)
        self.row.addStretch(1)

    def _menu(self, vid: str, pos: QPoint) -> None:
        menu = QMenu(self)
        for action, text in (("compare", "Compare with original"), ("activate", "Make active"),
                             ("reuse", "Reuse prompt and settings"), ("export", "Export…"), (None, None),
                             ("delete", "Delete version…")):
            if action is None:
                menu.addSeparator()
                continue
            act = menu.addAction(text)
            act.setData(action)
            if action == "delete" and self.busy:
                act.setEnabled(False)
        chosen = menu.exec(pos)
        if chosen is not None:
            self.actionRequested.emit(chosen.data(), vid)
