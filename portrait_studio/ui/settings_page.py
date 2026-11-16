"""Settings & diagnostics: engine, storage/privacy, workflow, research study mode, self-check."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QBoxLayout, QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QScrollArea, QVBoxLayout, QWidget)

from ..diagnostics import SelfCheck
from ..engine.models import verify_checksums
from ..fsutil import IS_MAC, display_path, human_size, reveal_in_file_manager
from . import icons
from .dialogs import ConfirmDialog, show_message
from .theme import T
from .widgets import (Callout, Card, ElidedLabel, IconTitle, Pill, Segmented, Spinner, ToggleSwitch, button,
                      clear_layout, divider, label)


class SettingRow(QWidget):
    def __init__(self, title: str, subtitle: str, control: QWidget | None, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 12, 0, 12)
        lay.setSpacing(16)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = label(title, "h3")
        self.subtitle = label(subtitle, "caption", wrap=True)
        col.addWidget(self.title)
        col.addWidget(self.subtitle)
        lay.addLayout(col, 1)
        if control is not None:
            lay.addWidget(control, 0, Qt.AlignVCenter)
            if not control.accessibleName():
                control.setAccessibleName(title)


class _Bridge(QObject):
    done = Signal(bool, list)


class SettingsPage(QWidget):
    navigateRequested = Signal(str)
    setupRequested = Signal()

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.checker = SelfCheck(ctx, self)
        self.checker.finished.connect(self._check_finished)
        self.checker.status.connect(lambda s: self.check_status.setText(s))
        self._bridge = _Bridge()
        self._bridge.done.connect(self._checksums_done)
        self._building = False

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
        col.addWidget(label("PREFERENCES", "eyebrow"))
        col.addWidget(label("Settings", "display"))
        col.addWidget(label("Everything needed to edit lives on this Mac. Advanced options are hidden until you "
                            "need them.", "body", wrap=True))
        head.addLayout(col, 1)
        self.check_btn = button("Check that everything works offline", "primary", "shield", size="lg")
        self.check_btn.clicked.connect(self.run_self_check)
        head.addWidget(self.check_btn, 0, Qt.AlignTop)
        root.addLayout(head)

        self.row = QBoxLayout(QBoxLayout.LeftToRight)
        self.row.setSpacing(22)
        self.row.addWidget(self._engine_card(), 1)
        self.row.addWidget(self._storage_card(), 1)
        root.addLayout(self.row)
        self.row2 = QBoxLayout(QBoxLayout.LeftToRight)
        self.row2.setSpacing(22)
        self.row2.addWidget(self._workflow_card(), 1)
        self.study_card = self._study_card()
        self.row2.addWidget(self.study_card, 1)
        root.addLayout(self.row2)
        root.addWidget(self._check_card())
        root.addStretch(1)

        ctx.modelStatusChanged.connect(self._refresh_engine)
        ctx.engine.stateChanged.connect(lambda _s: self._refresh_engine())
        ctx.settingsChanged.connect(lambda _c: self.refresh())
        self.refresh()

    # ------------------------------------------------------------------ cards
    def _engine_card(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 20), spacing=0)
        card.body.addWidget(IconTitle("cpu", "AI model"))
        card.body.addSpacing(8)
        self.model_combo = QComboBox()
        self.model_combo.setMinimumWidth(240)
        self.model_combo.activated.connect(self._model_chosen)
        self.model_row = SettingRow("Model", "The AI model that edits your photos, stored on this Mac",
                                    self.model_combo)
        card.body.addWidget(divider())
        card.body.addWidget(self.model_row)
        status = QHBoxLayout()
        self.model_pill = Pill("", "mint")
        status.addWidget(self.model_pill)
        self.model_detail = label("", "caption", wrap=True)
        status.addWidget(self.model_detail, 1)
        card.body.addLayout(status)
        btns = QHBoxLayout()
        setup = button("Set up or change model…", "primary", size="sm", icon="download")
        setup.clicked.connect(self.setupRequested.emit)
        self.recheck_btn = button("Re-check", size="sm", icon="refresh", icon_role="text")
        self.recheck_btn.clicked.connect(self.ctx.refresh_model)
        self.verify_btn = button("Verify checksums", size="sm")
        self.verify_btn.clicked.connect(self._verify)
        open_models = button("Show in Finder", "ghost", size="sm", icon="folder")
        open_models.clicked.connect(lambda: reveal_in_file_manager(self.ctx.settings.models_dir))
        btns.addWidget(setup)
        btns.addWidget(self.recheck_btn)
        btns.addWidget(self.verify_btn)
        btns.addWidget(open_models)
        btns.addStretch(1)
        card.body.addSpacing(8)
        card.body.addLayout(btns)
        card.body.addSpacing(8)
        self.advanced_widgets = [self.verify_btn]
        adv = QWidget()
        card.body.addWidget(adv)
        self.advanced_widgets.append(adv)
        card_body = card.body
        card.body = QVBoxLayout(adv)
        card.body.setContentsMargins(0, 0, 0, 0)
        card.body.setSpacing(0)
        card.body.addWidget(label("ADVANCED", "caption"))

        self.device = QComboBox()
        for text, val in (("Automatic", "auto"), ("Apple GPU (Metal)", "mps"), ("CPU", "cpu")):
            self.device.addItem(text, val)
        if not IS_MAC:
            self.device.addItem("NVIDIA GPU (CUDA)", "cuda")
        self.device.activated.connect(lambda _i: self.ctx.update_settings(device=self.device.currentData()))
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Compute device", "Automatic picks the Apple GPU when available, else CPU",
                                       self.device))
        self.precision = QComboBox()
        for text, val in (("Automatic", "auto"), ("Half (float16)", "half"), ("Full (float32)", "full")):
            self.precision.addItem(text, val)
        self.precision.activated.connect(lambda _i: self.ctx.update_settings(precision=self.precision.currentData()))
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Precision", "Half is faster and uses less memory; Full fixes rare black or "
                                                    "noisy results", self.precision))
        self.memory_saver = ToggleSwitch()
        self.memory_saver.toggled.connect(lambda v: self._set("memory_saver", v))
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Memory saver", "Attention slicing: recommended for 8–16 GB Macs",
                                       self.memory_saver))
        self.preload = ToggleSwitch()
        self.preload.toggled.connect(lambda v: self._set("preload_model", v))
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Load model when a photo opens", "Shorter wait for the first result; uses "
                                       "memory while open", self.preload))
        self.safety = ToggleSwitch()
        self.safety.toggled.connect(lambda v: self._set("safety_filter", v))
        self.safety_row = SettingRow("Model safety filter", "Use the checkpoint's built-in content filter, if it "
                                                            "ships one", self.safety)
        card.body.addWidget(divider())
        card.body.addWidget(self.safety_row)
        card.body.addWidget(divider())
        eng = QHBoxLayout()
        eng.setContentsMargins(0, 12, 0, 6)
        self.engine_label = label("", "caption", wrap=True)
        eng.addWidget(self.engine_label, 1)
        self.unload_btn = button("Unload model", size="sm")
        self.unload_btn.clicked.connect(self.ctx.engine.unload)
        eng.addWidget(self.unload_btn)
        card.body.addLayout(eng)
        card.body.addWidget(Callout("The checkpoint, inpainting support and accelerator should be validated on the "
                                    "target Mac with the self-check before a study session.", "neutral", "info"))
        card.body = card_body
        card.body.addStretch(1)
        return card

    def _storage_card(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 20), spacing=0)
        card.body.addWidget(IconTitle("folder", "Storage & privacy"))
        card.body.addSpacing(8)
        ws = QWidget()
        wl = QHBoxLayout(ws)
        wl.setContentsMargins(0, 12, 0, 12)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(label("Session workspace", "h3"))
        self.ws_path = ElidedLabel("", "caption")
        col.addWidget(self.ws_path)
        wl.addLayout(col, 1)
        browse = button("Change…", size="sm", icon="folder", icon_role="text")
        browse.clicked.connect(self._change_workspace)
        wl.addWidget(browse)
        card.body.addWidget(divider())
        card.body.addWidget(ws)
        self.persist = ToggleSwitch()
        self.persist.toggled.connect(lambda v: self._set("persist_sessions", v))
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Save working versions to disk", "Off = new sessions are memory-only; nothing "
                                       "is written until you export", self.persist))
        self.prompts = ToggleSwitch()
        self.prompts.toggled.connect(lambda v: self._set("store_prompts", v))
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Store prompts in session history", "Off = prompts stay in memory and are "
                                       "not written to the session record", self.prompts))
        self.clear_exit = ToggleSwitch()
        self.clear_exit.toggled.connect(lambda v: self._set("clear_on_exit", v))
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Clear working files when quitting", "Deletes the folders of sessions opened "
                                       "during this run. Off by default to avoid losing work", self.clear_exit))
        self.backup = ToggleSwitch()
        self.backup.toggled.connect(lambda v: self._set("exclude_from_backup", v))
        self.backup_row = SettingRow("Exclude workspace from Time Machine", "Keeps temporary portrait files out of "
                                     "backups (macOS)", self.backup)
        card.body.addWidget(divider())
        card.body.addWidget(self.backup_row)
        lock = QLabel()
        T().bind(lock, lambda: lock.setPixmap(icons.pixmap("lock", T().c("mint_text"), 16)))
        locked = QWidget()
        ll = QHBoxLayout(locked)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(lock)
        ll.addWidget(Pill("Always on", "mint"))
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Block outbound connections", "The editor has no feature that needs the "
                                       "network, so this cannot be turned off", locked))
        card.body.addSpacing(8)
        card.body.addWidget(Callout("No sign-in, no telemetry, no model downloads from the editor.", "mint", "lock"))
        card.body.addStretch(1)
        return card

    def _workflow_card(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 20), spacing=0)
        card.body.addWidget(IconTitle("sliders", "Workflow & appearance"))
        card.body.addSpacing(8)
        self.show_adv = ToggleSwitch()
        self.show_adv.toggled.connect(self._advanced_toggled)
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Show advanced settings", "Engine tuning, model integrity checks and "
                                       "research study mode", self.show_adv))
        self.preflight = ToggleSwitch()
        self.preflight.toggled.connect(lambda v: self._set("preflight", v))
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Pre-flight summary", "Show what will be read, computed and stored before "
                                       "each generation", self.preflight))
        self.theme = Segmented([("system", "System"), ("light", "Light"), ("dark", "Dark")])
        self.theme.setFixedWidth(240)
        self.theme.changed.connect(self._theme_changed)
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Appearance", "Dark mode gives a neutral surround for judging color",
                                       self.theme))
        self.motion = Segmented([("system", "System"), ("on", "Reduce"), ("off", "Full")])
        self.motion.setFixedWidth(240)
        self.motion.changed.connect(self._motion_changed)
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Motion", "Reduce animations (follows the macOS setting by default)",
                                       self.motion))
        card.body.addStretch(1)
        return card

    def _study_card(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 20), spacing=0)
        card.body.addWidget(IconTitle("flask", "Research study mode"))
        card.body.addSpacing(8)
        self.study = ToggleSwitch()
        self.study.toggled.connect(lambda v: self._set("study_mode", v))
        card.body.addWidget(divider())
        card.body.addWidget(SettingRow("Enable study mode", "Logs interaction events locally for consented "
                                       "usability sessions. No images or prompt text are logged", self.study))
        self.study_box = QWidget()
        sb = QVBoxLayout(self.study_box)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(0)
        self.participant = QLineEdit()
        self.participant.setPlaceholderText("e.g. P07")
        self.participant.setMaximumWidth(160)
        self.participant.setAccessibleName("Participant ID")
        self.participant.editingFinished.connect(lambda: self._set("participant_id", self.participant.text().strip()))
        sb.addWidget(divider())
        sb.addWidget(SettingRow("Participant ID", "Pseudonymous identifier used in the log file name",
                                self.participant))
        self.consent = QCheckBox("Recorded")
        self.consent.toggled.connect(lambda v: self._set("study_consent", v))
        sb.addWidget(divider())
        sb.addWidget(SettingRow("Informed consent", "Logging starts only after consent is recorded", self.consent))
        self.condition = Segmented([("lifecycle", "Lifecycle"), ("minimal", "Minimal badge")])
        self.condition.setFixedWidth(240)
        self.condition.changed.connect(lambda v: self._set("privacy_ui", v))
        sb.addWidget(divider())
        sb.addWidget(SettingRow("Privacy UI condition", "Compare the full lifecycle interface with a minimal "
                                "offline badge", self.condition))
        self.accept_rating = ToggleSwitch()
        self.accept_rating.toggled.connect(lambda v: self._set("ask_acceptability", v))
        sb.addWidget(divider())
        sb.addWidget(SettingRow("Ask for output acceptability", "Shows Yes / No / Unsure on generated versions",
                                self.accept_rating))
        row = QHBoxLayout()
        row.setContentsMargins(0, 10, 0, 0)
        self.study_status = label("", "caption", wrap=True)
        row.addWidget(self.study_status, 1)
        open_log = button("Open log folder", size="sm", icon="folder", icon_role="text")
        open_log.clicked.connect(self._open_study)
        row.addWidget(open_log)
        sb.addLayout(row)
        card.body.addWidget(self.study_box)
        card.body.addStretch(1)
        return card

    def _check_card(self) -> QWidget:
        card = Card(margins=(26, 22, 26, 20), spacing=8)
        self.check_pill = Pill("Not run yet", "neutral")
        card.body.addWidget(IconTitle("shield", "Offline self-check", right=self.check_pill))
        status = QHBoxLayout()
        self.check_spinner = Spinner(16)
        self.check_spinner.hide()
        status.addWidget(self.check_spinner)
        self.check_status = label("Runs local readiness checks without any external request: workspace, network "
                                  "guard (both processes), model files, AI libraries, accelerator and open "
                                  "sockets.", "caption", wrap=True)
        status.addWidget(self.check_status, 1)
        card.body.addLayout(status)
        self.check_list = QVBoxLayout()
        self.check_list.setSpacing(0)
        card.body.addLayout(self.check_list)
        foot = QHBoxLayout()
        self.report_label = ElidedLabel("", "caption")
        foot.addWidget(self.report_label, 1)
        self.report_btn = button("Show report", "ghost", size="sm")
        self.report_btn.clicked.connect(lambda: self._last_report() and reveal_in_file_manager(self._last_report()))
        self.report_btn.hide()
        foot.addWidget(self.report_btn)
        card.body.addLayout(foot)
        return card

    # ------------------------------------------------------------------ refresh
    def refresh(self):
        self._building = True
        s = self.ctx.settings.data
        self.device.setCurrentIndex(max(0, self.device.findData(s.device)))
        self.precision.setCurrentIndex(max(0, self.precision.findData(s.precision)))
        self.memory_saver.setChecked(s.memory_saver)
        self.preload.setChecked(s.preload_model)
        self.safety.setChecked(s.safety_filter)
        self.ws_path.setFullText(display_path(self.ctx.settings.sessions_dir))
        self.persist.setChecked(s.persist_sessions)
        self.prompts.setChecked(s.store_prompts)
        self.clear_exit.setChecked(s.clear_on_exit)
        self.backup.setChecked(s.exclude_from_backup)
        self.backup_row.setVisible(IS_MAC)
        self.preflight.setChecked(s.preflight)
        self.theme.set_value(s.theme)
        self.motion.set_value(s.reduce_motion)
        self.study.setChecked(s.study_mode)
        self.study_box.setVisible(s.study_mode)
        self.participant.setText(s.participant_id)
        self.consent.setChecked(s.study_consent)
        self.condition.set_value(s.privacy_ui)
        self.accept_rating.setChecked(s.ask_acceptability)
        self.show_adv.setChecked(s.show_advanced)
        for w in self.advanced_widgets + [self.study_card]:
            w.setVisible(s.show_advanced)
        if s.study_mode:
            active = self.ctx.study.active
            self.study_status.setText(f"Logging to {display_path(self.ctx.study.path)}" if active else
                                      "Not logging yet: enter a participant ID and record consent.")
        self._building = False
        self._refresh_engine()

    def _refresh_engine(self):
        ctx = self.ctx
        self._building = True
        self.model_combo.clear()
        models = ctx.available_models()
        for m in models:
            self.model_combo.addItem(f"{m.name}" + ("" if m.ok else "  (needs attention)"), m.path)
        if ctx.settings.data.model_path and all(m.path != ctx.settings.data.model_path for m in models):
            self.model_combo.addItem(Path(ctx.settings.data.model_path).name, ctx.settings.data.model_path)
        self.model_combo.addItem("Demo engine (non-AI, for testing)", "__demo__")
        self.model_combo.addItem("Choose a folder…", "__choose__")
        if ctx.demo:
            self.model_combo.setCurrentIndex(self.model_combo.findData("__demo__"))
        elif ctx.model is not None:
            self.model_combo.setCurrentIndex(max(0, self.model_combo.findData(ctx.model.path)))
        else:
            self.model_combo.insertItem(0, "Not set up yet", "__none__")
            self.model_combo.setCurrentIndex(0)
        self._building = False
        r = ctx.readiness()
        m = ctx.model
        if r["status"] == "demo":
            self.model_pill.set("Demo", "warn", "flask")
            self.model_detail.setText("Non-AI fill for exploring the interface. Results are not realistic edits.")
        elif r["ok"] and m:
            self.model_pill.set("Installed", "mint", "check")
            lic = f" · license {m.license}" if m.license else ""
            self.model_detail.setText(f"{m.pipeline_class} · {m.native_res} px · {human_size(m.size_bytes)} · "
                                      f"{'manifest verified' if m.manifest else 'no manifest'}{lic}\n"
                                      f"{display_path(m.path)}")
        else:
            self.model_pill.set("Missing" if r["status"] == "missing" else "Problem", "warn", "alert")
            self.model_detail.setText(r["detail"])
        self.verify_btn.setEnabled(bool(m and m.manifest and not ctx.demo))
        self.safety_row.setEnabled(bool(m and m.has_safety_checker) and not ctx.demo)
        if not (m and m.has_safety_checker):
            self.safety_row.subtitle.setText("This checkpoint does not include a safety filter")
        state = ctx.engine.state
        info = ctx.engine.info or {}
        if info and ctx.engine.loaded_key:
            self.engine_label.setText(f"Engine {state}: {info.get('pipeline', '')} on {info.get('device', '')} "
                                      f"({info.get('dtype', '')}), loaded in {info.get('load_s', '?')} s.")
        else:
            self.engine_label.setText({"stopped": "Engine not running. It starts when needed.",
                                       "starting": "Engine starting…", "loading": "Loading model…",
                                       "idle": "Engine running, no model loaded."}.get(state, f"Engine {state}."))
        self.unload_btn.setEnabled(bool(ctx.engine.loaded_key) and not ctx.engine.busy)

    # ------------------------------------------------------------------ handlers
    def _set(self, key, value):
        if not self._building:
            self.ctx.update_settings(**{key: value})

    def _model_chosen(self, index: int):
        data = self.model_combo.itemData(index)
        if data == "__none__":
            return
        if data == "__demo__":
            self.ctx.update_settings(engine="demo")
        elif data == "__choose__":
            folder = QFileDialog.getExistingDirectory(self, "Choose an inpainting model folder",
                                                      str(self.ctx.settings.models_dir))
            if folder:
                self.ctx.update_settings(engine="diffusion", model_path=folder)
            else:
                self._refresh_engine()
        else:
            self.ctx.update_settings(engine="diffusion", model_path=data or "")

    def _advanced_toggled(self, on: bool):
        self._set("show_advanced", on)
        for w in self.advanced_widgets + [self.study_card]:
            w.setVisible(on)

    def _theme_changed(self, value):
        self._set("theme", value)
        T().apply(value)

    def _motion_changed(self, value):
        self._set("reduce_motion", value)
        T().reduce_motion_pref = value

    def _change_workspace(self):
        if self.ctx.session is not None:
            show_message(self, "Close the session first", "The open session lives in the current workspace. Close it "
                         "(File → Close Session) before switching folders. Existing sessions are not moved.",
                         "Workspace", "info")
            return
        folder = QFileDialog.getExistingDirectory(self, "Choose a session workspace folder",
                                                  str(self.ctx.settings.sessions_dir))
        if not folder:
            return
        if not ConfirmDialog.ask(self, "Workspace", "Switch the session workspace?",
                                 f"New sessions will be stored in {display_path(folder)}. Existing sessions stay in "
                                 f"{display_path(self.ctx.settings.sessions_dir)} and are not moved.",
                                 "Switch", icon_name="folder"):
            return
        self.ctx.update_settings(sessions_dir=folder)

    def _open_study(self):
        folder = self.ctx.settings.study_dir
        folder.mkdir(parents=True, exist_ok=True)
        reveal_in_file_manager(folder)

    def _verify(self):
        m = self.ctx.model
        if not m:
            return
        self.verify_btn.setEnabled(False)
        self.verify_btn.setText("Verifying… (reads every file)")

        def work():
            ok, bad = verify_checksums(m.path)
            self._bridge.done.emit(ok, bad)

        threading.Thread(target=work, daemon=True).start()

    def _checksums_done(self, ok: bool, bad: list):
        self.verify_btn.setText("Verify checksums")
        self.verify_btn.setEnabled(True)
        if ok:
            self.ctx.toastRequested.emit("All model files match their SHA-256 checksums.", "check")
        else:
            show_message(self, "Checksum mismatch", "Some model files differ from the install manifest. Reinstall the "
                         "model while online.", "Integrity", "alert", details=bad[:8])

    def run_self_check(self):
        if self.checker.running:
            return
        self.check_btn.setEnabled(False)
        self.check_spinner.show()
        self.check_pill.set("Running", "neutral")
        clear_layout(self.check_list)
        self.checker.start()

    def _check_finished(self, report: dict):
        self.check_btn.setEnabled(True)
        self.check_spinner.hide()
        fails = sum(1 for i in report["items"] if i["status"] == "fail")
        warns = sum(1 for i in report["items"] if i["status"] == "warn")
        if fails:
            self.check_pill.set(f"{fails} problem(s)", "danger", "alert")
        elif warns:
            self.check_pill.set("Passed with notes", "warn", "info")
        else:
            self.check_pill.set("Passed", "mint", "check")
        self.check_status.setText(f"Last run {time.strftime('%H:%M:%S', time.localtime(report['time']))} · "
                                  f"{report['duration_s']} s · generated on this computer, no network required.")
        clear_layout(self.check_list)
        for item in report["items"]:
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 8, 0, 8)
            lay.setSpacing(12)
            ic = QLabel()
            name, role = {"pass": ("check", "mint_text"), "warn": ("alert", "warn"), "fail": ("x", "danger_text"),
                          "info": ("info", "text_subtle")}[item["status"]]
            ic.setPixmap(icons.pixmap(name, T().c(role), 16))
            lay.addWidget(ic, 0, Qt.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(1)
            col.addWidget(label(item["title"], "h3"))
            d = label(item["detail"], "caption", wrap=True)
            d.setTextInteractionFlags(Qt.TextSelectableByMouse)
            col.addWidget(d)
            lay.addLayout(col, 1)
            lay.addWidget(label(item["status"].upper(), "caption"))
            self.check_list.addWidget(divider())
            self.check_list.addWidget(row)
        if report.get("path"):
            self.report_label.setFullText(f"Report saved to {display_path(report['path'])}")
            self.report_btn.show()
        self.ctx.modelStatusChanged.emit()

    def _last_report(self):
        r = self.ctx.last_self_check
        return r.get("path") if r else None

    def resizeEvent(self, e):
        d = QBoxLayout.TopToBottom if self.width() < 1080 else QBoxLayout.LeftToRight
        self.row.setDirection(d)
        self.row2.setDirection(d)
        super().resizeEvent(e)
