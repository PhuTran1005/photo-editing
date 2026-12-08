"""Home: start a session, see offline readiness at a glance, resume recent work."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QBoxLayout, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout,
                               QWidget)

from .. import imaging
from ..fsutil import display_path, human_size
from ..session import scan_sessions
from . import icons
from .theme import T, repolish
from .widgets import Card, Pill, button, clear_layout, label


def friendly_time(ts: float) -> str:
    if not ts:
        return "unknown time"
    lt = time.localtime(ts)
    now = time.localtime()
    if lt.tm_yday == now.tm_yday and lt.tm_year == now.tm_year:
        return "Today " + time.strftime("%H:%M", lt)
    if time.time() - ts < 2 * 86400:
        return "Yesterday " + time.strftime("%H:%M", lt)
    return time.strftime("%b %d, %H:%M", lt)


class DropZone(QFrame):
    fileDropped = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("role", "dropzone")
        self.setAcceptDrops(True)

    def _set_hover(self, on):
        self.setProperty("hover", "true" if on else "false")
        repolish(self)

    def dragEnterEvent(self, e):
        urls = e.mimeData().urls()
        if urls and urls[0].isLocalFile():
            e.acceptProposedAction()
            self._set_hover(True)

    def dragLeaveEvent(self, e):
        self._set_hover(False)

    def dropEvent(self, e):
        self._set_hover(False)
        urls = e.mimeData().urls()
        if urls and urls[0].isLocalFile():
            self.fileDropped.emit(urls[0].toLocalFile())


class ReadinessRow(QWidget):
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 5, 0, 5)
        lay.addWidget(label(title, "muted"))
        lay.addStretch(1)
        self.value = label("", "muted")
        self.icon = QLabel()
        lay.addWidget(self.value)
        lay.addWidget(self.icon)

    def set(self, text: str, ok: bool | None):
        self.value.setText(text)
        name, role = {True: ("check", "mint_text"), False: ("alert", "warn"), None: ("info", "text_subtle")}[ok]
        self.icon.setPixmap(icons.pixmap(name, T().c(role), 14))
        self.setAccessibleName(f"{text}: {'ok' if ok else 'attention' if ok is False else 'info'}")


class HomePage(QWidget):
    importRequested = Signal()
    fileDropped = Signal(str)
    resumeRequested = Signal(object)
    navigateRequested = Signal(str)
    selfCheckRequested = Signal()
    modelSetupRequested = Signal()

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(scroll)
        page = QWidget()
        scroll.setWidget(page)
        root = QVBoxLayout(page)
        root.setContentsMargins(48, 36, 48, 36)
        root.setSpacing(20)

        head = QVBoxLayout()
        head.setSpacing(4)
        head.addWidget(label("Open a portrait", "title"))
        head.addWidget(label("Your photos, prompts and results stay on this computer.", "body", wrap=True))
        root.addLayout(head)

        self.row = QBoxLayout(QBoxLayout.LeftToRight)
        self.row.setSpacing(20)
        self.row.addWidget(self._start_card(), 3)
        right = QVBoxLayout()
        right.setSpacing(20)
        right.addWidget(self._recent_card(), 1)
        right.addWidget(self._readiness_card())
        self.right_col = QWidget()
        self.right_col.setLayout(right)
        self.row.addWidget(self.right_col, 2)
        root.addLayout(self.row)
        root.addStretch(1)

        ctx.modelStatusChanged.connect(self.refresh_readiness)
        ctx.netguardChanged.connect(self.refresh_readiness)
        ctx.settingsChanged.connect(lambda _c: self.refresh())
        ctx.sessionChanged.connect(self.refresh_recent)
        ctx.sessionUpdated.connect(self.refresh_recent)
        self.refresh()

    # ------------------------------------------------------------------ cards
    def _start_card(self) -> QWidget:
        zone = DropZone()
        zone.setMinimumHeight(320)
        zl = QVBoxLayout(zone)
        zl.setContentsMargins(28, 28, 28, 28)
        zl.setSpacing(10)
        zl.addStretch(1)
        ic = QLabel()
        T().bind(ic, lambda: ic.setPixmap(icons.pixmap("image", T().c("text_subtle"), 36)))
        zl.addWidget(ic, 0, Qt.AlignHCenter)
        t = label("Drop a photo here", "h2")
        t.setAlignment(Qt.AlignCenter)
        zl.addWidget(t)
        zl.addSpacing(4)
        self.import_btn = button("Choose a photo…", "primary", size="lg")
        self.import_btn.setToolTip("Import a photo (⌘O). It is opened read-only and never changed.")
        self.import_btn.clicked.connect(self.importRequested.emit)
        zl.addWidget(self.import_btn, 0, Qt.AlignHCenter)
        formats = "JPEG, PNG, WebP, TIFF" + (", HEIC" if imaging.heif_available() else "")
        f = label(formats, "caption")
        f.setAlignment(Qt.AlignCenter)
        zl.addWidget(f)
        zl.addStretch(1)
        zone.fileDropped.connect(self.fileDropped.emit)
        return zone

    def _readiness_card(self) -> QWidget:
        card = Card(margins=(20, 16, 20, 14), spacing=2)
        head = QHBoxLayout()
        head.addWidget(label("Status", "h3"))
        head.addStretch(1)
        self.ready_pill = Pill("", "neutral")
        head.addWidget(self.ready_pill)
        card.body.addLayout(head)
        card.body.addSpacing(4)
        self.rows = {}
        for key, title in (("model", "AI model"), ("compute", "Speed"), ("network", "Internet"),
                           ("storage", "Files")):
            row = ReadinessRow(title)
            self.rows[key] = row
            card.body.addWidget(row)
        card.body.addSpacing(8)
        self.setup_btn = button("Set up the AI model…", "primary", size="sm")
        self.setup_btn.clicked.connect(self.modelSetupRequested.emit)
        card.body.addWidget(self.setup_btn, 0, Qt.AlignLeft)
        links = QHBoxLayout()
        links.setSpacing(16)
        self.check_btn = button("Run self-check", "link")
        self.check_btn.setToolTip("Check that everything works offline. This describes the app's own "
                                  "configuration; it is not an external security audit.")
        self.check_btn.clicked.connect(self.selfCheckRequested.emit)
        privacy = button("How your data is handled", "link")
        privacy.clicked.connect(lambda: self.navigateRequested.emit("privacy"))
        links.addWidget(self.check_btn)
        links.addWidget(privacy)
        links.addStretch(1)
        card.body.addSpacing(4)
        card.body.addLayout(links)
        return card

    def _recent_card(self) -> QWidget:
        card = Card(margins=(20, 16, 20, 14), spacing=6)
        head = QHBoxLayout()
        head.addWidget(label("Recent", "h3"))
        head.addStretch(1)
        manage = button("Manage", "link")
        manage.clicked.connect(lambda: self.navigateRequested.emit("privacy"))
        head.addWidget(manage)
        card.body.addLayout(head)
        self.recent_list = QVBoxLayout()
        self.recent_list.setSpacing(2)
        card.body.addLayout(self.recent_list)
        card.body.addStretch(1)
        return card

    # ------------------------------------------------------------------ refresh
    def refresh(self):
        self.refresh_readiness()
        self.refresh_recent()

    def refresh_readiness(self):
        ctx = self.ctx
        r = ctx.readiness()
        status = r["status"]
        if status == "ready":
            self.ready_pill.set("Ready", "mint", None)
        elif status == "demo":
            self.ready_pill.set("Demo engine", "warn", None)
        else:
            self.ready_pill.set("Action needed", "warn", None)
        self.setup_btn.setVisible(not r["ok"] or status == "demo")
        if status == "ready":
            self.rows["model"].set(f"{ctx.model.name} · {'built in' if ctx.model.builtin else 'installed'}", True)
        elif status == "demo":
            self.rows["model"].set("Demo mode (no AI yet)", None)
        else:
            self.rows["model"].set("Not set up yet" if status == "missing" else r["title"], False)
        info = ctx.engine.info or {}
        probe = (ctx.last_self_check or {}).get("probe") or {}
        if info.get("device") and not ctx.demo:
            fast = info["device"] in ("mps", "cuda")
            self.rows["compute"].set("Fast · Apple GPU" if info["device"] == "mps" else
                                     "Fast · GPU" if fast else "Slow · CPU only", fast)
        elif probe.get("mps"):
            self.rows["compute"].set("Fast · Apple GPU", True)
        elif probe:
            self.rows["compute"].set("Slow · CPU only", None)
        else:
            self.rows["compute"].set("Checked when editing starts", None)
        n = ctx.blocked_count()
        self.rows["network"].set("Not used" + (f" · {n} blocked" if n else ""), True)
        persist = ctx.settings.data.persist_sessions
        self.rows["storage"].set("Private folder on this Mac" if persist else "Memory only", True)
        self.rows["storage"].setToolTip(f"Session workspace: {display_path(ctx.settings.sessions_dir)}")

    def refresh_recent(self):
        clear_layout(self.recent_list)
        sessions = [s for s in scan_sessions(self.ctx.settings.sessions_dir) if not s.error][:5]
        if not sessions:
            empty = label("Nothing here yet.", "caption", wrap=True)
            empty.setToolTip("Memory-only sessions are never listed here.")
            self.recent_list.addWidget(empty)
            return
        current = self.ctx.session.dir if self.ctx.session else None
        for i, s in enumerate(sessions):
            row = QPushButton()
            row.setCursor(Qt.PointingHandCursor)
            row.setFlat(True)
            row.setStyleSheet(f"QPushButton {{ text-align: left; border: none; border-radius: 6px; padding: 0px; }}"
                              f"QPushButton:hover {{ background: {T().c('surface_alt')}; }}"
                              f"QPushButton:focus {{ border: 2px solid {T().c('focus')}; }}")
            lay = QHBoxLayout(row)
            lay.setContentsMargins(6, 5, 6, 5)
            lay.setSpacing(12)
            pic = QLabel()
            pic.setFixedSize(40, 40)
            pic.setStyleSheet(f"background: {T().c('sunken')}; border-radius: 5px;")
            if s.thumb:
                pm = QPixmap(str(s.thumb))
                if not pm.isNull():
                    pm = pm.scaled(88, 88, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                    pm.setDevicePixelRatio(2)
                    pic.setPixmap(pm)
            lay.addWidget(pic)
            col = QVBoxLayout()
            col.setSpacing(1)
            col.addWidget(label(s.name, "h3"))
            meta = f"{s.versions} version{'s' if s.versions != 1 else ''} · {human_size(s.size_bytes)} · " \
                   f"{friendly_time(s.updated_at)}"
            col.addWidget(label(meta, "caption"))
            lay.addLayout(col, 1)
            if current and Path(current) == s.folder:
                lay.addWidget(label("Open", "caption"))
            elif not s.source_exists:
                lay.addWidget(Pill("Original moved", "warn", "alert"))
            arrow = QLabel()
            arrow.setPixmap(icons.pixmap("chevron_right", T().c("text_subtle"), 16))
            lay.addWidget(arrow)
            row.setMinimumHeight(52)
            row.setAccessibleName(f"Resume session {s.name}, {meta}")
            row.clicked.connect(lambda _=False, summary=s: self.resumeRequested.emit(summary))
            self.recent_list.addWidget(row)

    def resizeEvent(self, e):
        narrow = self.width() < 1080
        self.row.setDirection(QBoxLayout.TopToBottom if narrow else QBoxLayout.LeftToRight)
        super().resizeEvent(e)
