"""Privacy & files: an inspectable before/during/after lifecycle backed by real paths and files."""

from __future__ import annotations

import os
import time
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QScrollArea,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import netguard
from ..fsutil import IS_MAC, display_path, human_size, reveal_in_file_manager
from ..session import delete_session_folder, scan_sessions
from . import icons
from .dialogs import ConfirmDialog, NetworkLogDialog, ResultsDialog
from .home import friendly_time
from .theme import T
from .widgets import Card, ElidedLabel, IconTitle, NumberBadge, Pill, button, clear_layout, divider, label


class LifecycleStep(QWidget):
    def __init__(self, number: str, title: str, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 14, 0, 14)
        lay.setSpacing(14)
        badge = NumberBadge(number)
        lay.addWidget(badge, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(4)
        col.addWidget(label(title, "h3"))
        self.text = label("", "muted", wrap=True)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        col.addWidget(self.text)
        lay.addLayout(col, 1)
        self.pill = Pill("", "mint")
        lay.addWidget(self.pill, 0, Qt.AlignTop)

    def set(self, text: str, pill: str, variant: str, icon: str | None = None):
        self.text.setText(text)
        self.pill.set(pill, variant, icon)


class InfoTile(Card):
    def __init__(self, icon: str, title: str, parent=None):
        super().__init__(margins=(18, 16, 18, 16), spacing=6, parent=parent)
        head = QHBoxLayout()
        ic = QLabel()
        T().bind(ic, lambda: ic.setPixmap(icons.pixmap(icon, T().c("primary_text"), 20)))
        head.addWidget(ic)
        head.addWidget(label(title, "h3"), 1)
        self.pill = Pill("", "mint")
        head.addWidget(self.pill)
        self.body.addLayout(head)
        self.text = label("", "caption", wrap=True)
        self.body.addWidget(self.text)
        self.actions = QHBoxLayout()
        self.body.addLayout(self.actions)


class PrivacyPage(QWidget):
    clearRequested = Signal()
    navigateRequested = Signal(str)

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

        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(8)
        col.addWidget(label("PRIVACY WORKSPACE", "eyebrow"))
        col.addWidget(label("Know what stays on your device", "display"))
        col.addWidget(label("Inspect the photo lifecycle, the files this app wrote, and its network policy. "
                            "Every path and size below is read from disk right now.", "body", wrap=True))
        head.addLayout(col, 1)
        self.mode_pill = Pill("Offline guard on", "mint", "lock")
        head.addWidget(self.mode_pill, 0, Qt.AlignTop)
        root.addLayout(head)

        self.row = QBoxLayout(QBoxLayout.LeftToRight)
        self.row.setSpacing(22)
        self.lifecycle_card = self._lifecycle()
        self.row.addWidget(self.lifecycle_card, 1)
        self.row.addWidget(self._files(), 1)
        root.addLayout(self.row)

        self.minimal_card = Card(margins=(26, 22, 26, 22))
        self.minimal_card.body.addWidget(IconTitle("lock", "Offline mode", right=Pill("On", "mint", "check")))
        self.minimal_card.body.addWidget(label("This app edits photos on this computer.", "muted", wrap=True))
        root.addWidget(self.minimal_card)

        root.addWidget(self._all_sessions())
        root.addWidget(self._other_files())
        tiles = QGridLayout()
        tiles.setHorizontalSpacing(16)
        tiles.setVerticalSpacing(16)
        self.t_policy = InfoTile("lock", "Application network policy")
        self.t_log = InfoTile("list", "Application request log")
        self.t_limits = InfoTile("info", "Limits of this display")
        self.t_backup = InfoTile("drive", "Backups")
        log_btn = button("View log", size="sm")
        log_btn.clicked.connect(lambda: NetworkLogDialog(self, self.ctx).exec())
        self.t_log.actions.addWidget(log_btn)
        self.t_log.actions.addStretch(1)
        for i, t in enumerate((self.t_policy, self.t_log, self.t_limits, self.t_backup)):
            tiles.addWidget(t, i // 2, i % 2)
        root.addLayout(tiles)
        root.addStretch(1)

        ctx.sessionChanged.connect(self.refresh)
        ctx.sessionUpdated.connect(self.refresh)
        ctx.netguardChanged.connect(self._refresh_tiles)
        ctx.settingsChanged.connect(lambda _c: self.refresh())

    # ------------------------------------------------------------------ cards
    def _lifecycle(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 18), spacing=0)
        self.session_pill = Pill("Current session", "primary")
        card.body.addWidget(IconTitle("shield", "Photo lifecycle", right=self.session_pill))
        card.body.addSpacing(8)
        self.steps = []
        for n, title in (("01", "Before generation"), ("02", "During generation"), ("03", "After generation")):
            card.body.addWidget(divider())
            step = LifecycleStep(n, title)
            self.steps.append(step)
            card.body.addWidget(step)
        card.body.addStretch(1)
        return card

    def _files(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 20), spacing=12)
        card.body.addWidget(IconTitle("list", "Session files"))
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["ITEM", "WHERE", "SIZE", "STATUS"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setShowGrid(False)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setWordWrap(False)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Interactive)
        self.table.setColumnWidth(1, 150)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.setMinimumHeight(250)
        card.body.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.open_btn = button("Show session folder", icon="folder", icon_role="text")
        self.open_btn.clicked.connect(self._open_folder)
        self.clear_btn = button("Clear working files", "danger-outline", "trash")
        self.clear_btn.clicked.connect(self.clearRequested.emit)
        row.addWidget(self.open_btn)
        row.addWidget(self.clear_btn)
        row.addStretch(1)
        card.body.addLayout(row)
        self.files_note = label("Clearing removes only the temporary files this app created in the session folder. "
                                "Read-only originals and saved exports are never deleted.", "caption", wrap=True)
        card.body.addWidget(self.files_note)
        return card

    def _all_sessions(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 20), spacing=8)
        self.total_label = label("", "caption")
        self.delete_all = button("Delete all sessions…", "danger-outline", size="sm")
        self.delete_all.clicked.connect(self._delete_all)
        right = QWidget()
        rl = QHBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.total_label)
        rl.addWidget(self.delete_all)
        card.body.addWidget(IconTitle("folder", "All sessions on this computer", right=right))
        self.where = ElidedLabel("", "mono")
        card.body.addWidget(self.where)
        self.sessions_list = QVBoxLayout()
        self.sessions_list.setSpacing(0)
        card.body.addLayout(self.sessions_list)
        return card

    def _other_files(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 20), spacing=8)
        card.body.addWidget(IconTitle("file", "Other files this app keeps"))
        self.other_list = QVBoxLayout()
        self.other_list.setSpacing(0)
        card.body.addLayout(self.other_list)
        return card

    def _refresh_other(self):
        clear_layout(self.other_list)
        st = self.ctx.settings
        items = [
            ("Preferences", st.root / "settings.json", "Your settings. No photos or prompts."),
            ("Self-check reports", st.reports_dir, "Text reports from the offline self-check."),
            ("Study logs", st.study_dir, "Study mode only: interaction events, never images or prompt text."),
            ("Error logs", st.root / "Logs", "Technical messages for troubleshooting. Never photos or prompts."),
            ("Models", st.models_dir, "Installed model weights. Not personal data."),
        ]
        for title, path, desc in items:
            row = QFrame()
            row.setProperty("role", "row")
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 8, 0, 8)
            col = QVBoxLayout()
            col.setSpacing(1)
            col.addWidget(label(title, "h3"))
            col.addWidget(label(desc, "caption", wrap=True))
            lay.addLayout(col, 1)
            if path.is_dir():
                files = [f for f in path.rglob("*") if f.is_file()]
                size = sum(f.stat().st_size for f in files)
                text = f"{len(files)} file(s) · {human_size(size)}"
            elif path.exists():
                text = human_size(path.stat().st_size)
            else:
                text = "None"
            lay.addWidget(label(text, "caption"))
            show = button("Show", "ghost", size="sm")
            show.setEnabled(path.exists())
            show.clicked.connect(lambda _=False, p=path: reveal_in_file_manager(p))
            lay.addWidget(show)
            self.other_list.addWidget(row)

    # ------------------------------------------------------------------ refresh
    def showEvent(self, e):
        self.refresh()
        super().showEvent(e)

    def refresh(self):
        minimal = self.ctx.study.active and self.ctx.settings.data.privacy_ui == "minimal"
        self.lifecycle_card.setVisible(not minimal)
        self.minimal_card.setVisible(minimal)
        self._refresh_lifecycle()
        self._refresh_files()
        self._refresh_sessions()
        self._refresh_other()
        self._refresh_tiles()

    def _refresh_lifecycle(self):
        s = self.ctx.session
        b, d, a = self.steps
        if s is None:
            self.session_pill.set("No open session", "neutral")
            b.set("When you import a photo, it is opened read-only from where it is. It is never copied, moved, "
                  "modified or deleted.", "Read-only", "neutral", "lock")
            d.set(f"Mask, generated versions and thumbnails go to a private folder under "
                  f"{display_path(self.ctx.settings.sessions_dir)}, or stay in memory in a memory-only session.",
                  "Local", "neutral")
            a.set("Only an explicit Export writes outside the workspace, to the folder you choose.",
                  "Your choice", "neutral")
            return
        self.session_pill.set("Current session", "primary")
        b.set(f"Original opened read-only from {display_path(s.source.path)} "
              f"({human_size(s.source.file_size)}). It is never modified.", "Read-only", "mint", "lock")
        if s.persist and s.dir:
            files = s.files()
            total = sum(f.size for f in files)
            prompts = "prompts included" if s.store_prompts else "prompts kept in memory only"
            d.set(f"{len(files)} working file(s), {human_size(total)}, in {display_path(s.dir)} "
                  f"(private folder, {prompts}).", "Local", "mint", "drive")
        else:
            d.set("Memory-only session: versions and mask live in RAM. Nothing has been written to disk.",
                  "Memory", "mint", "cpu")
        if s.exports:
            paths = "; ".join(display_path(e.path) for e in s.exports[-3:])
            a.set(f"Exported {len(s.exports)} file(s): {paths}. Exports are yours; the app never deletes them.",
                  "Saved", "mint", "check")
        else:
            a.set("Nothing exported yet. Only Export writes outside the workspace, to a folder you choose.",
                  "Not yet", "neutral")

    def _refresh_files(self):
        s = self.ctx.session
        rows = []
        if s is not None:
            src = Path(s.source.path)
            rows.append((f"Original · {src.name}", display_path(src.parent), human_size(s.source.file_size),
                         "Read-only"))
            kinds = {"record": "Session record", "mask": "Mask", "version": "Version", "thumbnail": "Thumbnail",
                     "partial": "Partial write", "unknown": "Other file"}
            for f in s.files():
                status = {"unknown": "Not ours · kept", "partial": "Incomplete"}.get(f.kind, "Temporary")
                rows.append((f"{kinds.get(f.kind, 'File')} · {f.rel}", "Session folder", human_size(f.size),
                             status))
            if not s.persist:
                rows.append(("Working versions", "Memory (RAM) only", "–", "Discarded on close"))
            for e in s.exports:
                exists = os.path.exists(e.path)
                p = Path(e.path)
                rows.append((f"Export · {p.name}", display_path(p.parent), human_size(e.bytes),
                             "Saved" if exists else "Moved by you"))
        self.table.setRowCount(len(rows))
        for i, vals in enumerate(rows):
            for j, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setToolTip(v)
                self.table.setItem(i, j, item)
        if not rows:
            self.table.setRowCount(1)
            self.table.setItem(0, 0, QTableWidgetItem("No open session"))
            for j in (1, 2, 3):
                self.table.setItem(0, j, QTableWidgetItem(""))
        self.open_btn.setEnabled(bool(s and s.dir and s.dir.exists()))
        self.clear_btn.setEnabled(bool(s and s.dir and s.files()))

    def _refresh_sessions(self):
        clear_layout(self.sessions_list)
        root = self.ctx.settings.sessions_dir
        self.where.setFullText(display_path(root))
        sessions = scan_sessions(root)
        total = sum(s.size_bytes for s in sessions)
        self.total_label.setText(f"{len(sessions)} session(s) · {human_size(total)}")
        self.delete_all.setEnabled(bool(sessions))
        current = self.ctx.session.dir if self.ctx.session else None
        if not sessions:
            self.sessions_list.addWidget(label("No session folders on disk.", "caption"))
            return
        for s in sessions[:30]:
            row = QFrame()
            row.setProperty("role", "row")
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 8, 0, 8)
            name = label(s.name, "h3")
            lay.addWidget(name)
            meta = f"{s.versions} version(s) · {s.exports} export(s) · {human_size(s.size_bytes)} · " \
                   f"{friendly_time(s.updated_at)}" + (f" · {s.error}" if s.error else "")
            lay.addWidget(label(meta, "caption"), 1)
            if current and Path(current) == s.folder:
                lay.addWidget(Pill("Open", "primary"))
            show = button("Show", "ghost", size="sm")
            show.clicked.connect(lambda _=False, p=s.folder: reveal_in_file_manager(p))
            lay.addWidget(show)
            delete = button("Delete…", "ghost", size="sm")
            delete.setEnabled(not (current and Path(current) == s.folder))
            delete.setToolTip("Close the session first" if not delete.isEnabled() else "Delete this session's files")
            delete.clicked.connect(lambda _=False, summary=s: self._delete_session(summary))
            lay.addWidget(delete)
            self.sessions_list.addWidget(row)

    def _refresh_tiles(self):
        n = netguard.blocked_count()
        self.t_policy.pill.set("Enforced", "mint", "check")
        downloaded = [m for m in self.ctx.available_models()
                      if m.installed_by in ("Setup Assistant", "install_model.sh") and m.installed_at]
        note = ""
        if downloaded:
            m = downloaded[0]
            note = (f" The only network use was the one-time model download ({m.name}, {m.installed_at[:10]}) by "
                    "the separate setup helper, which sent no photos or prompts.")
        self.t_policy.text.setText("Outbound connections and host lookups are blocked inside the editor and engine "
                                   "processes. There is no setting to turn this off." + note)
        self.t_log.pill.set("App-level", "primary")
        self.t_log.text.setText(f"{n} outbound attempt{'s' if n != 1 else ''} recorded and blocked this run.")
        self.t_limits.pill.set("Read", "neutral")
        self.t_limits.text.setText("Not an OS-wide traffic monitor or security certification. To verify "
                                   "independently, disconnect Wi-Fi or watch the app with a firewall such as LuLu.")
        excluded = self.ctx.backup_excluded
        if not IS_MAC:
            self.t_backup.pill.set("n/a", "neutral")
            self.t_backup.text.setText("Backup exclusion is available on macOS (Time Machine).")
        elif excluded:
            self.t_backup.pill.set("Excluded", "mint", "check")
            self.t_backup.text.setText("The session workspace is excluded from Time Machine backups.")
        else:
            self.t_backup.pill.set("Included", "warn")
            self.t_backup.text.setText("Session files may be copied by Time Machine. You can exclude them in "
                                       "Settings.")

    # ------------------------------------------------------------------ actions
    def _open_folder(self):
        s = self.ctx.session
        if s and s.dir:
            reveal_in_file_manager(s.dir)

    def _delete_session(self, summary):
        details = [f"Folder: {display_path(summary.folder)}", f"{human_size(summary.size_bytes)} of working files"]
        if summary.source_path:
            details.append(f"Kept: original at {display_path(summary.source_path)}")
        if not ConfirmDialog.ask(self, "Delete session", f"Delete “{summary.name}”?",
                                 "This permanently removes the session's mask, generated versions, thumbnails and "
                                 "record. Originals and exported photos are not touched.", "Delete session",
                                 destructive=True, details=details, icon_name="trash"):
            return
        protect = [summary.source_path] if summary.source_path else []
        results = delete_session_folder(summary.folder, self.ctx.settings.sessions_dir, protect)
        ResultsDialog(self, f"Deleted “{summary.name}”", results).exec()
        self.refresh()
        self.ctx.sessionUpdated.emit()

    def _delete_all(self):
        current = self.ctx.session.dir if self.ctx.session else None
        sessions = [s for s in scan_sessions(self.ctx.settings.sessions_dir)
                    if not (current and Path(current) == s.folder)]
        if not sessions:
            return
        total = sum(s.size_bytes for s in sessions)
        if not ConfirmDialog.ask(self, "Delete sessions", f"Delete {len(sessions)} session(s)?",
                                 f"This permanently removes {human_size(total)} of working files. The open session "
                                 "(if any), originals and exports are not touched.", "Delete all",
                                 destructive=True, icon_name="trash"):
            return
        results = []
        for s in sessions:
            protect = [s.source_path] if s.source_path else []
            results += [(f"{s.folder.name}/{r[0]}", r[1], r[2])
                        for r in delete_session_folder(s.folder, self.ctx.settings.sessions_dir, protect)]
        ResultsDialog(self, "Sessions deleted", results).exec()
        self.refresh()
        self.ctx.sessionUpdated.emit()

    def resizeEvent(self, e):
        self.row.setDirection(QBoxLayout.TopToBottom if self.width() < 1080 else QBoxLayout.LeftToRight)
        super().resizeEvent(e)
