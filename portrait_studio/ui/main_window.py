"""Application shell: navigation rail, top bar with live status, pages, menus and app-level flows."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFileDialog, QFrame, QHBoxLayout, QLabel, QMainWindow,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from .. import APP_NAME, imaging, netguard
from ..fsutil import display_path, human_size, reveal_in_file_manager
from ..session import Session, SessionError, delete_session_folder
from . import icons
from .dialogs import ConfirmDialog, HelpDialog, ImportDialog, ResultsDialog, show_message
from .editor import EditorPage
from .home import HomePage
from .privacy import PrivacyPage
from .settings_page import SettingsPage
from .setup_assistant import SetupAssistant
from .theme import T, set_icon
from .widgets import ClickablePill, Toast, label

PAGES = [("home", "Home", "home"), ("editor", "Editor", "edit"), ("privacy", "Privacy", "shield"),
         ("settings", "Settings", "sliders")]
CRUMBS = {"home": "Home", "editor": "Editor", "privacy": "Privacy & files", "settings": "Preferences"}


class MainWindow(QMainWindow):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.setWindowTitle(APP_NAME)
        self.setAcceptDrops(True)
        self.setMinimumSize(1120, 720)
        screen = QApplication.primaryScreen().availableGeometry() if QApplication.primaryScreen() else None
        if screen:
            self.resize(min(1440, int(screen.width() * 0.94)), min(900, int(screen.height() * 0.92)))
        else:
            self.resize(1440, 900)

        root = QWidget()
        root.setObjectName("AppRoot")
        lay = QHBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._rail())
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self._topbar())
        self.stack = QStackedWidget()
        self.home = HomePage(ctx)
        self.editor = EditorPage(ctx)
        self.privacy = PrivacyPage(ctx)
        self.settings_page = SettingsPage(ctx)
        self.pages = {"home": self.home, "editor": self.editor, "privacy": self.privacy,
                      "settings": self.settings_page}
        for p in self.pages.values():
            self.stack.addWidget(p)
        right.addWidget(self.stack, 1)
        lay.addLayout(right, 1)
        self.setCentralWidget(root)
        self.toast = Toast(root)

        self._build_menu()
        self._wire()
        self.navigate("home")
        self._refresh_status()

    # ------------------------------------------------------------------ chrome
    def _rail(self) -> QWidget:
        rail = QFrame()
        rail.setObjectName("Rail")
        rail.setFixedWidth(84)
        lay = QVBoxLayout(rail)
        lay.setContentsMargins(10, 16, 10, 16)
        lay.setSpacing(8)
        logo = QLabel()
        logo.setObjectName("RailLogo")
        pm = icons.app_icon_pixmap(112)
        pm.setDevicePixelRatio(2)
        logo.setPixmap(pm)
        logo.setAlignment(Qt.AlignCenter)
        logo.setToolTip(APP_NAME)
        lay.addWidget(logo)
        lay.addSpacing(18)
        self.nav = {}
        group = QButtonGroup(self)
        group.setExclusive(True)
        for key, text, icon_name in PAGES:
            b = QToolButton()
            b.setText(text)
            b.setCheckable(True)
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
            b.setIconSize(QSize(22, 22))
            b.setFixedSize(64, 62)
            b.setCursor(Qt.PointingHandCursor)
            b.setAccessibleName(f"{text} page")
            set_icon(b, icon_name, "rail_text", 22, checked_role="on_primary")
            b.clicked.connect(lambda _=False, k=key: self.navigate(k))
            group.addButton(b)
            self.nav[key] = b
            lay.addWidget(b, 0, Qt.AlignHCenter)
        lay.addStretch(1)
        help_btn = QToolButton()
        help_btn.setText("Help")
        help_btn.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        help_btn.setIconSize(QSize(20, 20))
        help_btn.setFixedSize(64, 58)
        help_btn.setCursor(Qt.PointingHandCursor)
        help_btn.setToolTip("Help and keyboard shortcuts (⌘/)")
        set_icon(help_btn, "help", "rail_text", 20)
        help_btn.clicked.connect(lambda: HelpDialog(self, self.ctx).exec())
        lay.addWidget(help_btn, 0, Qt.AlignHCenter)
        return rail

    def _topbar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("TopBar")
        bar.setFixedHeight(64)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(28, 0, 22, 0)
        lay.setSpacing(10)
        lay.addWidget(label(APP_NAME, "crumb"))
        lay.addWidget(label("/", "crumb-sep"))
        self.crumb = label("Home", "crumb-current")
        lay.addWidget(self.crumb)
        lay.addStretch(1)
        self.net_pill = ClickablePill("Offline guard on", "mint", "lock")
        self.net_pill.setToolTip("Outbound network access is blocked for this app. Click for the request log.")
        self.net_pill.clicked.connect(lambda: self.navigate("privacy"))
        self.model_pill = ClickablePill("Checking model", "neutral")
        self.model_pill.clicked.connect(self._model_pill_clicked)
        lay.addWidget(self.net_pill)
        lay.addWidget(self.model_pill)
        return bar

    def _build_menu(self):
        mb = self.menuBar()
        self.actions = {}

        def act(menu, key, text, slot, shortcut=None, role=None):
            a = QAction(text, self)
            if shortcut is not None:
                a.setShortcuts(shortcut if isinstance(shortcut, list) else [QKeySequence(shortcut)])
            if role is not None:
                a.setMenuRole(role)
            a.triggered.connect(slot)
            menu.addAction(a)
            self.actions[key] = a
            return a

        f = mb.addMenu("&File")
        act(f, "import", "Import Photo…", lambda: self.import_photo(), QKeySequence.Open)
        act(f, "export", "Export Selected Version…", self.export, "Ctrl+Shift+E")
        f.addSeparator()
        act(f, "show_folder", "Show Session Folder", self.show_session_folder)
        act(f, "clear", "Clear Working Files…", self.clear_current_session)
        act(f, "close", "Close Session", self.close_session, "Ctrl+W")
        f.addSeparator()
        act(f, "settings", "Settings…", lambda: self.navigate("settings"), QKeySequence.Preferences,
            QAction.PreferencesRole)
        act(f, "quit", "Quit", self.close, QKeySequence.Quit, QAction.QuitRole)

        e = mb.addMenu("&Edit")
        undo = act(e, "undo", "Undo", self.editor.do_undo, QKeySequence.Undo)
        redo = act(e, "redo", "Redo", self.editor.do_redo, QKeySequence.Redo)
        self.editor.undo.canUndoChanged.connect(lambda _v: self._update_actions())
        self.editor.undo.canRedoChanged.connect(lambda _v: self._update_actions())
        self.editor.undo.undoTextChanged.connect(lambda t: undo.setText(f"Undo {t}".strip()))
        self.editor.undo.redoTextChanged.connect(lambda t: redo.setText(f"Redo {t}".strip()))
        undo.setEnabled(False)
        redo.setEnabled(False)
        e.addSeparator()
        act(e, "sel_clothing", "Select Clothing", lambda: self.editor.smart_select("clothing"))
        act(e, "sel_background", "Select Background", lambda: self.editor.smart_select("background"))
        act(e, "invert", "Invert Mask", self.editor.invert_mask, "Ctrl+I")
        act(e, "clear_mask", "Clear Mask", self.editor.clear_mask)

        v = mb.addMenu("&View")
        for key, text in (("home", "Home"), ("editor", "Editor"), ("privacy", "Privacy & Files")):
            act(v, f"go_{key}", text, lambda _=False, k=key: self.navigate(k))
        v.addSeparator()
        act(v, "zoom_in", "Zoom In", lambda: self.editor.canvas.zoom_by(1.25),
            [QKeySequence(QKeySequence.ZoomIn), QKeySequence("Ctrl+=")])
        act(v, "zoom_out", "Zoom Out", lambda: self.editor.canvas.zoom_by(0.8), QKeySequence.ZoomOut)
        act(v, "fit", "Fit to Window", self.editor.canvas.fit, "Ctrl+0")
        act(v, "actual", "Actual Size", lambda: self.editor.canvas.set_zoom(1.0), "Ctrl+1")
        v.addSeparator()
        act(v, "compare", "Before/After Compare", lambda: self.editor.compare_btn.toggle())
        act(v, "mask", "Show Mask Overlay", lambda: self.editor.mask_btn.toggle())

        g = mb.addMenu("&Generate")
        act(g, "generate", "Generate Locally", lambda: self.editor.generate(), ["Ctrl+Return", "Ctrl+Enter"])
        act(g, "variation", "New Variation", lambda: self.editor.generate(variation=True), "Ctrl+Shift+Return")
        act(g, "cancel", "Cancel Generation", self.editor.cancel_generation, "Ctrl+.")
        g.addSeparator()
        act(g, "selfcheck", "Run Offline Self-check", self.run_self_check)
        act(g, "model", "Set Up AI Model…", lambda: self.open_setup("model"))

        h = mb.addMenu("&Help")
        act(h, "getting_started", "Getting Started", lambda: HelpDialog(self, self.ctx, 0).exec())
        act(h, "shortcuts", "Keyboard Shortcuts", lambda: HelpDialog(self, self.ctx, 1).exec(), "Ctrl+/")
        act(h, "data", "How Your Data Is Handled", lambda: HelpDialog(self, self.ctx, 2).exec())
        act(h, "setup", "Setup Assistant…", lambda: self.open_setup("welcome"))
        act(h, "about", f"About {APP_NAME}", lambda: HelpDialog(self, self.ctx, 3).exec(), role=QAction.AboutRole)
        self._update_actions()

    def _wire(self):
        ctx = self.ctx
        ctx.modelStatusChanged.connect(self._refresh_status)
        ctx.netguardChanged.connect(self._refresh_status)
        ctx.engine.stateChanged.connect(lambda _s: self._refresh_status())
        ctx.settingsChanged.connect(lambda _c: self._refresh_status())
        ctx.sessionChanged.connect(self._session_changed)
        ctx.toastRequested.connect(lambda text, icon: self.toast.show_message(text, icon or "check"))
        h = self.home
        h.importRequested.connect(lambda: self.import_photo())
        h.fileDropped.connect(self.import_photo)
        h.resumeRequested.connect(self.resume)
        h.navigateRequested.connect(self.navigate)
        h.selfCheckRequested.connect(self.run_self_check)
        h.modelSetupRequested.connect(lambda: self.open_setup("model"))
        self.settings_page.setupRequested.connect(lambda: self.open_setup("model"))
        self.editor.setupRequested.connect(lambda: self.open_setup("model"))
        self.editor.navigateRequested.connect(self._editor_nav)
        self.editor.exportFinished.connect(self._export_done)
        self.editor.sessionClearedRequest.connect(lambda: self.clear_current_session(after_export=True))
        self.editor.undo.indexChanged.connect(lambda _i: self._update_actions())
        self.editor.busyChanged.connect(lambda _b: self._update_actions())
        ctx.settingsChanged.connect(self._settings_changed)
        T().changed.connect(self._theme_changed)
        self.privacy.clearRequested.connect(self.clear_current_session)
        self.privacy.navigateRequested.connect(self.navigate)
        ctx.engine.stateChanged.connect(lambda _s: self._update_actions())

    def _editor_nav(self, where: str):
        if where == "import":
            self.import_photo()
        else:
            self.navigate(where)

    # ------------------------------------------------------------------ navigation & status
    def navigate(self, key: str):
        if key not in self.pages:
            return
        self.stack.setCurrentWidget(self.pages[key])
        self.nav[key].setChecked(True)
        s = self.ctx.session
        self.crumb.setText(f"{s.name} · Editor" if key == "editor" and s else CRUMBS[key])
        if key == "editor" and s:
            QTimer.singleShot(0, self.editor.canvas.setFocus)
        self.ctx.study.log("navigate", page=key)

    def _session_changed(self):
        self._update_actions()
        if self.stack.currentWidget() is self.editor:
            self.navigate("editor")

    def _update_actions(self):
        try:
            self._apply_action_state()
        except RuntimeError:  # Qt objects already destroyed while the window shuts down
            pass

    def _apply_action_state(self):
        has = self.ctx.session is not None
        busy = self.editor.busy
        for key in ("export", "close", "sel_clothing", "sel_background", "invert", "clear_mask", "compare", "mask",
                    "generate", "variation", "zoom_in", "zoom_out", "fit", "actual"):
            if key in self.actions:
                self.actions[key].setEnabled(has and (not busy or key in ("compare", "mask", "zoom_in", "zoom_out",
                                                                         "fit", "actual")))
        self.actions["cancel"].setEnabled(busy)
        self.actions["undo"].setEnabled(has and not busy and self.editor.undo.canUndo())
        self.actions["redo"].setEnabled(has and not busy and self.editor.undo.canRedo())
        has_dir = bool(has and self.ctx.session.dir)
        self.actions["show_folder"].setEnabled(has_dir)
        self.actions["clear"].setEnabled(has_dir and not busy)
        self.actions["import"].setEnabled(not busy)

    def _refresh_status(self):
        ctx = self.ctx
        n = netguard.blocked_count()
        minimal = ctx.study.active and ctx.settings.data.privacy_ui == "minimal"
        if minimal:
            self.net_pill.set("Offline", "mint", "lock")
        else:
            self.net_pill.set(f"Offline guard · {n} blocked", "mint", "lock")
        r = ctx.readiness()
        state = ctx.engine.state
        self.model_pill.setVisible(not minimal)
        if r["status"] == "demo":
            self.model_pill.set("Demo engine (non-AI)", "warn", "flask")
            self.model_pill.setToolTip(r["detail"])
        elif not r["ok"]:
            self.model_pill.set("Model not ready", "warn", "alert")
            self.model_pill.setToolTip(f"{r['title']}: {r['detail']} Click to fix.")
        elif state in ("busy", "canceling"):
            self.model_pill.set("Generating locally", "primary", "sparkles")
        elif state in ("loading", "starting") and ctx.engine.loaded_key != ctx.engine_key():
            self.model_pill.set("Loading model…", "neutral", "cpu")
            self.model_pill.setToolTip("Loading the local model into memory")
        elif r.get("loaded"):
            self.model_pill.set("Local model ready", "mint", "check")
            self.model_pill.setToolTip(r["detail"])
        else:
            self.model_pill.set("Local model installed", "mint", "check")
            self.model_pill.setToolTip(r["detail"])

    def _settings_changed(self, changed: set):
        s = self.ctx.session
        if "store_prompts" in changed and s is not None:
            s.store_prompts = self.ctx.settings.data.store_prompts
            s.save_meta()   # rewriting the record drops stored prompts when the option was turned off

    def _theme_changed(self):
        self.home.refresh()
        self.privacy.refresh()
        self.editor.on_theme_changed()

    def _model_pill_clicked(self):
        if not self.ctx.readiness()["ok"] or self.ctx.demo:
            self.open_setup("model")
        else:
            self.navigate("settings")

    def open_setup(self, start: str = "model") -> None:
        """Setup Assistant: first-run welcome, model download/copy, and missing-model recovery (S12)."""
        dlg = SetupAssistant(self, self.ctx, start)
        dlg.exec()
        self._refresh_status()
        if dlg.wants_import:
            self.import_photo()

    def first_run(self) -> None:
        if not self.ctx.settings.data.onboarded:
            self.open_setup("welcome")

    def run_self_check(self):
        self.navigate("settings")
        self.settings_page.run_self_check()

    # ------------------------------------------------------------------ sessions
    def _confirm_close_current(self, reason: str) -> bool:
        if self.ctx.session is None:
            return True
        if self.editor.busy:
            show_message(self, "Generation in progress", "Finish or cancel the current generation first.",
                         "Session", "info")
            return False
        return self._confirm_discard_memory(reason)

    def _confirm_discard_memory(self, reason: str) -> bool:
        s = self.ctx.session
        if s is None:
            return True
        if not s.persist and s.edits:
            unexported = [v for v in s.edits if v.id not in {e.version for e in s.exports}]
            if unexported and not ConfirmDialog.ask(
                    self, "Memory-only session", f"Discard {len(unexported)} unexported version(s)?",
                    f"This session keeps its versions in memory only, so they disappear when you {reason}. Export "
                    "any version you want to keep first.", "Discard and continue", destructive=True,
                    icon_name="alert"):
                return False
        return True

    def import_photo(self, path: str | None = None):
        if self.editor.busy:
            show_message(self, "Generation in progress", "Finish or cancel the current generation before importing "
                         "another photo.", "Import", "info")
            return
        if not path:
            start = str(Path.home() / "Pictures") if (Path.home() / "Pictures").is_dir() else str(Path.home())
            path, _ = QFileDialog.getOpenFileName(self, "Import a photo", start, imaging.file_dialog_filter())
            if not path:
                return
        if not self._confirm_close_current("open another photo"):
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            source = imaging.load_source(path)
        except imaging.ImageLoadError as exc:
            QApplication.restoreOverrideCursor()
            show_message(self, exc.title, exc.message, "Import", "alert")
            return
        QApplication.restoreOverrideCursor()
        dlg = ImportDialog(self, self.ctx, source)
        if dlg.exec() != ImportDialog.Accepted:
            return
        name, persist = dlg.result_values()
        try:
            session = Session.create(source, self.ctx.settings.sessions_dir, name, persist,
                                     self.ctx.settings.data.store_prompts)
        except OSError as exc:
            show_message(self, "Can't create the session folder", f"{exc}. Check the workspace in Settings or choose "
                         "a memory-only session.", "Import", "alert")
            return
        self.ctx.close_session()
        self.ctx.open_session(session)
        self.navigate("editor")
        tip = "Auto-framed around the detected face. " if session.auto_framed else ""
        self.toast.show_message(f"{tip}Paint the area to change, or try Smart select → Clothing.", "sparkles")

    def resume(self, summary, source_path: str | None = None):
        if self.ctx.session and self.ctx.session.dir and Path(self.ctx.session.dir) == summary.folder:
            self.navigate("editor")
            return
        if not self._confirm_close_current("open another session"):
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            session = Session.resume(summary.folder, self.ctx.settings.sessions_dir, source_path,
                                     store_prompts=self.ctx.settings.data.store_prompts)
        except SessionError as exc:
            QApplication.restoreOverrideCursor()
            if exc.kind in ("missing_source", "changed_source"):
                if ConfirmDialog.ask(self, "Resume session", exc.title, exc.message, "Locate original…",
                                     icon_name="alert"):
                    path, _ = QFileDialog.getOpenFileName(self, f"Locate {exc.data.get('name', 'the original')}",
                                                          str(Path.home()), imaging.file_dialog_filter())
                    if path:
                        self.resume(summary, path)
            else:
                show_message(self, exc.title, exc.message, "Resume", "alert")
            return
        except imaging.ImageLoadError as exc:
            QApplication.restoreOverrideCursor()
            show_message(self, exc.title, exc.message, "Resume", "alert")
            return
        QApplication.restoreOverrideCursor()
        self.ctx.close_session()
        self.ctx.open_session(session)
        self.navigate("editor")

    def close_session(self):
        if not self._confirm_close_current("close the session"):
            return
        self.ctx.close_session()
        self.navigate("home")

    def show_session_folder(self):
        s = self.ctx.session
        if s and s.dir:
            reveal_in_file_manager(s.dir)

    def export(self):
        if self.ctx.session is None:
            return
        self.navigate("editor")
        self.editor.export_active()

    def _export_done(self, r: dict):
        if r.get("cleanup"):
            return
        self.toast.show_message(f"Saved {Path(r['path']).name} ({human_size(r['bytes'])}) to "
                                f"{display_path(str(Path(r['path']).parent))}", "check", "Show in Finder",
                                lambda: reveal_in_file_manager(r["path"]), 9000)

    def clear_current_session(self, after_export: bool = False):
        s = self.ctx.session
        if s is None or not s.dir:
            return
        if self.editor.busy:
            show_message(self, "Generation in progress", "Cancel the generation before clearing files.")
            return
        files = s.files()
        total = sum(f.size for f in files)
        details = [f"Folder: {display_path(s.dir)}", f"Kept: original at {display_path(s.source.path)}"]
        details += [f"Kept: export {display_path(e.path)}" for e in s.exports[-3:]]
        title = "Clear working files now?" if not after_export else "Export saved. Clear working files now?"
        if not ConfirmDialog.ask(self, "Clear session", title,
                                 f"This permanently deletes {len(files)} working file(s) ({human_size(total)}) and "
                                 "closes the session. This can't be undone.", "Clear and close", destructive=True,
                                 details=details, icon_name="trash"):
            return
        results = s.clear_working_files()
        self.ctx.close_session()
        self.navigate("home")
        ResultsDialog(self, "Working files cleared", results,
                      "Original and exported photos were not touched.").exec()
        self.ctx.sessionUpdated.emit()
        self.ctx.study.log("cleanup", files=len(results))

    # ------------------------------------------------------------------ window events
    def dragEnterEvent(self, e):
        urls = e.mimeData().urls()
        if urls and urls[0].isLocalFile():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = e.mimeData().urls()
        if urls and urls[0].isLocalFile():
            self.import_photo(urls[0].toLocalFile())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.toast.isVisible():
            self.toast.reposition()

    def closeEvent(self, e):
        ctx = self.ctx
        if self.editor.busy:
            kept = "kept in the session folder" if (ctx.session and ctx.session.persist) else "kept"
            if not ConfirmDialog.ask(self, "Quit", "Cancel the running generation and quit?",
                                     f"The unfinished result is discarded. Your photo and finished versions are {kept}.",
                                     "Cancel and quit", destructive=True, icon_name="alert"):
                e.ignore()
                return
        if not self._confirm_discard_memory("quit"):
            e.ignore()
            return
        ctx.engine.shutdown()
        ctx.close_session()
        if ctx.settings.data.clear_on_exit:
            for folder, record in ctx.sessions_this_run.items():
                delete_session_folder(folder, record["root"], record["protect"])
        e.accept()
