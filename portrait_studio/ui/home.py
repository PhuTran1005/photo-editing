"""Home: start a session, see offline readiness at a glance, resume recent work."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from .. import imaging
from ..fsutil import display_path, human_size
from ..session import scan_sessions
from . import icons
from .theme import T, repolish, set_icon
from .widgets import Card, ElidedLabel, IconTitle, NumberBadge, Pill, button, clear_layout, divider, label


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
        lay.setContentsMargins(0, 9, 0, 9)
        lay.addWidget(label(title, "muted"))
        lay.addStretch(1)
        self.value = label("", "value")
        self.icon = QLabel()
        lay.addWidget(self.value)
        lay.addWidget(self.icon)

    def set(self, text: str, ok: bool | None):
        self.value.setText(text)
        name, role = {True: ("check", "mint_text"), False: ("alert", "warn"), None: ("info", "text_subtle")}[ok]
        self.icon.setPixmap(icons.pixmap(name, T().c(role), 15))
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
        root.setContentsMargins(56, 40, 56, 40)
        root.setSpacing(22)

        hero = QVBoxLayout()
        hero.setSpacing(8)
        hero.addWidget(label("A PRIVATE DESKTOP WORKSPACE", "eyebrow"))
        hero.addWidget(label("Your portrait. Your computer.", "display"))
        hero.addWidget(label("Create professional profile photos without uploading your face, prompts or results.",
                             "body", wrap=True))
        root.addLayout(hero)

        self.row = QBoxLayout(QBoxLayout.LeftToRight)
        self.row.setSpacing(22)
        self.row.addWidget(self._start_card(), 3)
        right = QVBoxLayout()
        right.setSpacing(22)
        right.addWidget(self._readiness_card())
        right.addWidget(self._recent_card(), 1)
        self.right_col = QWidget()
        self.right_col.setLayout(right)
        self.row.addWidget(self.right_col, 2)
        root.addLayout(self.row)
        root.addWidget(self._banner())
        root.addStretch(1)

        ctx.modelStatusChanged.connect(self.refresh_readiness)
        ctx.netguardChanged.connect(self.refresh_readiness)
        ctx.settingsChanged.connect(lambda _c: self.refresh())
        ctx.sessionChanged.connect(self.refresh_recent)
        ctx.sessionUpdated.connect(self.refresh_recent)
        self.refresh()

    # ------------------------------------------------------------------ cards
    def _start_card(self) -> QWidget:
        card = Card(margins=(30, 26, 30, 24), spacing=16)
        card.body.addWidget(Pill("Start here", "primary"), 0, Qt.AlignLeft)
        zone = DropZone()
        zl = QVBoxLayout(zone)
        zl.setContentsMargins(28, 30, 28, 30)
        zl.setSpacing(10)
        box = QFrame()
        box.setProperty("role", "iconbox")
        box.setFixedSize(72, 72)
        bl = QHBoxLayout(box)
        ic = QLabel()
        T().bind(ic, lambda: ic.setPixmap(icons.pixmap("image", T().c("primary_text"), 34)))
        bl.addWidget(ic, 0, Qt.AlignCenter)
        zl.addWidget(box, 0, Qt.AlignHCenter)
        t = label("New photo-editing session", "h2")
        t.setAlignment(Qt.AlignCenter)
        zl.addWidget(t)
        d = label("Drop a portrait here, or choose one from this computer. It is opened read-only and never "
                  "uploaded or changed.", "muted", wrap=True)
        d.setAlignment(Qt.AlignCenter)
        zl.addWidget(d)
        self.import_btn = button("Import a photo", "primary", "upload", size="lg")
        self.import_btn.setToolTip("Import a photo (⌘O)")
        self.import_btn.clicked.connect(self.importRequested.emit)
        zl.addWidget(self.import_btn, 0, Qt.AlignHCenter)
        formats = "JPEG · PNG · WebP · TIFF" + (" · HEIC" if imaging.heif_available() else "")
        f = label(f"{formats} · up to 80 MP", "caption")
        f.setAlignment(Qt.AlignCenter)
        zl.addWidget(f)
        zone.fileDropped.connect(self.fileDropped.emit)
        card.body.addWidget(zone)

        steps = QHBoxLayout()
        steps.setSpacing(18)
        for n, title, text in (("1", "Frame & select", "Square crop, then paint or smart-select"),
                               ("2", "Describe", "Clothing or background change"),
                               ("3", "Generate & export", "Compare, pick, save a 512 px file")):
            col = QHBoxLayout()
            col.setSpacing(10)
            col.addWidget(NumberBadge(n), 0, Qt.AlignTop)
            tl = QVBoxLayout()
            tl.setSpacing(1)
            tl.addWidget(label(title, "h3"))
            tl.addWidget(label(text, "caption", wrap=True))
            col.addLayout(tl, 1)
            steps.addLayout(col, 1)
        card.body.addLayout(steps)
        card.body.addWidget(divider())
        foot = QHBoxLayout()
        fi = QLabel()
        T().bind(fi, lambda: fi.setPixmap(icons.pixmap("folder", T().c("text_subtle"), 16)))
        foot.addWidget(fi)
        self.workspace_label = ElidedLabel("", "caption")
        foot.addWidget(self.workspace_label, 1)
        change = button("Change", "link")
        change.clicked.connect(lambda: self.navigateRequested.emit("settings"))
        foot.addWidget(change)
        card.body.addLayout(foot)
        return card

    def _readiness_card(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 20), spacing=4)
        self.ready_pill = Pill("Checking", "neutral")
        card.body.addWidget(IconTitle("shield", "Offline readiness", right=self.ready_pill))
        card.body.addSpacing(6)
        self.rows = {}
        for key, title in (("model", "AI model"), ("compute", "Speed"), ("network", "Internet use"),
                           ("storage", "Your files")):
            if self.rows:
                card.body.addWidget(divider())
            row = ReadinessRow(title)
            self.rows[key] = row
            card.body.addWidget(row)
        note = label("This describes the application’s own configuration; it is not an external security audit.",
                     "caption", wrap=True)
        card.body.addSpacing(6)
        card.body.addWidget(note)
        btns = QHBoxLayout()
        self.check_btn = button("Check offline readiness", size="sm", icon="shield", icon_role="text")
        self.check_btn.clicked.connect(self.selfCheckRequested.emit)
        self.setup_btn = button("Set up the AI model…", "primary", size="sm")
        self.setup_btn.clicked.connect(self.modelSetupRequested.emit)
        btns.addWidget(self.check_btn)
        btns.addWidget(self.setup_btn)
        btns.addStretch(1)
        card.body.addLayout(btns)
        return card

    def _recent_card(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 20), spacing=8)
        manage = button("Manage", "link")
        manage.clicked.connect(lambda: self.navigateRequested.emit("privacy"))
        card.body.addWidget(IconTitle("clock", "Recent sessions", right=manage))
        self.recent_list = QVBoxLayout()
        self.recent_list.setSpacing(4)
        card.body.addLayout(self.recent_list)
        card.body.addStretch(1)
        return card

    def _banner(self) -> QWidget:
        f = QFrame()
        f.setProperty("role", "callout")
        lay = QHBoxLayout(f)
        lay.setContentsMargins(22, 16, 18, 16)
        lay.setSpacing(14)
        ic = QLabel()
        T().bind(ic, lambda: ic.setPixmap(icons.pixmap("lock", T().c("mint_text"), 22)))
        lay.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(2)
        t = label("No account. No uploads. No telemetry.", "h3")
        col.addWidget(t)
        col.addWidget(label("The model and libraries are installed once, before you work offline. Editing never "
                            "needs the internet.", wrap=True))
        lay.addLayout(col, 1)
        b = button("How your data is handled", icon="arrow_right", icon_role="text")
        b.clicked.connect(lambda: self.navigateRequested.emit("privacy"))
        lay.addWidget(b)
        return f

    # ------------------------------------------------------------------ refresh
    def refresh(self):
        self.workspace_label.setFullText(f"Session workspace: {display_path(self.ctx.settings.sessions_dir)}")
        self.refresh_readiness()
        self.refresh_recent()

    def refresh_readiness(self):
        ctx = self.ctx
        r = ctx.readiness()
        status = r["status"]
        if status == "ready":
            self.ready_pill.set("Ready", "mint", "check")
        elif status == "demo":
            self.ready_pill.set("Demo engine", "warn", "flask")
        else:
            self.ready_pill.set("Action needed", "warn", "alert")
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
        self.rows["network"].set(f"None · blocked by the app ({n} attempt{'s' if n != 1 else ''})", True)
        persist = ctx.settings.data.persist_sessions
        self.rows["storage"].set("Private folder on this Mac" if persist else "Kept in memory only", True)

    def refresh_recent(self):
        clear_layout(self.recent_list)
        sessions = [s for s in scan_sessions(self.ctx.settings.sessions_dir) if not s.error][:5]
        if not sessions:
            empty = label("No saved sessions yet. Memory-only sessions are never listed here.", "caption", wrap=True)
            self.recent_list.addWidget(empty)
            return
        current = self.ctx.session.dir if self.ctx.session else None
        for i, s in enumerate(sessions):
            row = QPushButton()
            row.setCursor(Qt.PointingHandCursor)
            row.setFlat(True)
            row.setStyleSheet(f"QPushButton {{ text-align: left; border: none; border-radius: 10px; padding: 0px; }}"
                              f"QPushButton:hover {{ background: {T().c('surface_alt')}; }}"
                              f"QPushButton:focus {{ border: 2px solid {T().c('focus')}; }}")
            lay = QHBoxLayout(row)
            lay.setContentsMargins(8, 7, 8, 7)
            lay.setSpacing(12)
            pic = QLabel()
            pic.setFixedSize(44, 44)
            pic.setStyleSheet(f"background: {T().c('sunken')}; border-radius: 8px;")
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
                lay.addWidget(Pill("Open", "primary"))
            elif not s.source_exists:
                lay.addWidget(Pill("Original moved", "warn", "alert"))
            arrow = QLabel()
            arrow.setPixmap(icons.pixmap("chevron_right", T().c("text_subtle"), 16))
            lay.addWidget(arrow)
            row.setMinimumHeight(60)
            row.setAccessibleName(f"Resume session {s.name}, {meta}")
            row.clicked.connect(lambda _=False, summary=s: self.resumeRequested.emit(summary))
            self.recent_list.addWidget(row)

    def resizeEvent(self, e):
        narrow = self.width() < 1080
        self.row.setDirection(QBoxLayout.TopToBottom if narrow else QBoxLayout.LeftToRight)
        super().resizeEvent(e)
