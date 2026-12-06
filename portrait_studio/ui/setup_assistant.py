"""First-run Setup Assistant: welcome, get the AI model (download / folder / demo), progress, done.

Also the recovery screen (spec S12) whenever the model is missing or damaged. The download runs in a
separate helper process (`downloader.installer_main`) so the editor and engine stay network-blocked.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import queue
import shutil

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QProgressBar,
                               QRadioButton, QVBoxLayout, QWidget)

from .. import downloader
from ..engine.models import DEFAULT_MODEL, HELPER_MODELS, KNOWN_MODELS, PARSER_KEY, check_model
from ..fsutil import display_path, human_size
from . import icons
from .dialogs import ConfirmDialog, OverlayDialog
from .theme import T, repolish
from .widgets import Callout, button, label


def physical_memory_gb() -> float | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9
    except (ValueError, OSError, AttributeError):
        return None


class InstallClient(QObject):
    """Runs one download/copy job in a helper process and reports progress."""

    progress = Signal(dict)
    finished = Signal(str)
    failed = Signal(str, str)
    canceled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ctx = mp.get_context("spawn")
        self._proc = None
        self._q = None
        self._cancel = None
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._poll)

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.is_alive()

    def start(self, job: dict) -> None:
        self._q = self._ctx.Queue()
        self._q.cancel_join_thread()
        self._cancel = self._ctx.Event()
        self._proc = self._ctx.Process(target=downloader.installer_main, args=(job, self._q, self._cancel),
                                       name="lps-model-setup", daemon=True)
        self._proc.start()
        self._timer.start()

    def cancel(self) -> None:
        if self._cancel is not None:
            self._cancel.set()
            proc = self._proc
            QTimer.singleShot(6000, lambda: self._force_stop(proc))

    def _force_stop(self, proc) -> None:
        if proc is not None and proc is self._proc and proc.is_alive():
            proc.terminate()
            self._cleanup()
            self.canceled.emit()

    def stop(self) -> None:
        if self.running:
            self._proc.terminate()
        self._cleanup()

    def _cleanup(self) -> None:
        self._timer.stop()
        if self._q is not None:
            try:
                self._q.close()
            except Exception:
                pass
        self._proc = None
        self._q = None

    def _poll(self) -> None:
        q, proc = self._q, self._proc
        if q is None:
            return
        while True:
            try:
                ev = q.get_nowait()
            except (queue.Empty, EOFError, OSError, ValueError):
                break
            kind = ev.get("type")
            if kind == "progress":
                self.progress.emit(ev)
            elif kind == "done":
                self._cleanup()
                self.finished.emit(ev["path"])
                return
            elif kind == "canceled":
                self._cleanup()
                self.canceled.emit()
                return
            elif kind == "error":
                self._cleanup()
                self.failed.emit(ev.get("title", "Setup failed"), ev.get("message", ""))
                return
        if proc is not None and not proc.is_alive():
            code = proc.exitcode
            self._cleanup()
            self.failed.emit("The setup helper stopped unexpectedly", f"Exit code {code}. Try again.")


class PageStack(QWidget):
    """Shows one page at a time and is exactly as tall as that page.

    (QStackedWidget sizes itself to its tallest page, which left empty space and scrollbars.)"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pages: list[QWidget] = []
        self._index = -1
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)

    def addWidget(self, page: QWidget) -> int:
        self._pages.append(page)
        self._layout.addWidget(page)
        page.setVisible(len(self._pages) == 1)
        if self._index < 0:
            self._index = 0
        return len(self._pages) - 1

    def setCurrentIndex(self, index: int) -> None:
        self._index = index
        for i, page in enumerate(self._pages):
            page.setVisible(i == index)
        self.updateGeometry()

    def currentIndex(self) -> int:
        return self._index

    def currentWidget(self) -> QWidget | None:
        return self._pages[self._index] if 0 <= self._index < len(self._pages) else None

    def widget(self, index: int) -> QWidget:
        return self._pages[index]

    def count(self) -> int:
        return len(self._pages)


class OptionTile(QFrame):
    """A large selectable choice (radio button + explanation)."""

    def __init__(self, title: str, text: str, icon_name: str, group: QButtonGroup, parent=None):
        super().__init__(parent)
        self.setProperty("role", "tile")
        self.setProperty("selected", "false")
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(14)
        self.radio = QRadioButton()
        self.radio.setAccessibleName(title)
        group.addButton(self.radio)
        lay.addWidget(self.radio, 0, Qt.AlignTop)
        ic = QLabel()
        T().bind(ic, lambda: ic.setPixmap(icons.pixmap(icon_name, T().c("primary_text"), 24)))
        lay.addWidget(ic, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(3)
        col.addWidget(label(title, "h3"))
        self.text = label(text, "muted", wrap=True)
        col.addWidget(self.text)
        self.extra = QVBoxLayout()
        self.extra.setSpacing(6)
        col.addLayout(self.extra)
        lay.addLayout(col, 1)
        self.radio.toggled.connect(self._sync)

    def _sync(self, on: bool) -> None:
        self.setProperty("selected", "true" if on else "false")
        repolish(self)

    def mousePressEvent(self, e):
        self.radio.setChecked(True)
        super().mousePressEvent(e)


class SetupAssistant(OverlayDialog):
    WELCOME, MODEL, PROGRESS, DONE = range(4)

    def __init__(self, parent, ctx, start: str = "welcome"):
        super().__init__(parent, "Welcome", "Welcome to Local Portrait Studio", "", width=860)
        self.ctx = ctx
        self.client = InstallClient(self)
        self.client.progress.connect(self._on_progress)
        self.client.finished.connect(self._on_finished)
        self.client.failed.connect(self._on_failed)
        self.client.canceled.connect(self._on_canceled)
        self.wants_import = False
        self._job: dict | None = None
        self.stack = PageStack()
        self.body.addWidget(self.stack)
        self.stack.addWidget(self._welcome_page())
        self.stack.addWidget(self._model_page())
        self.stack.addWidget(self._progress_page())
        self.stack.addWidget(self._done_page())

        self.skip_btn = button("Skip for now", "ghost")
        self.back_btn = button("Back", icon="chevron_left")
        self.secondary_btn = button("")
        self.primary_btn = button("", "primary")
        self.skip_btn.clicked.connect(self.reject)
        self.back_btn.clicked.connect(self._back)
        self.secondary_btn.clicked.connect(self._secondary)
        self.primary_btn.clicked.connect(self._primary)
        self.add_footer(self.secondary_btn, self.primary_btn, left=(self.skip_btn, self.back_btn))
        self.primary_btn.setDefault(True)
        self._go(self.WELCOME if start == "welcome" else self.MODEL)

    # ------------------------------------------------------------------ pages
    def _welcome_page(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        for icon_name, title, text in (
            ("lock", "Your photos never leave this Mac",
             "No account, no cloud, no uploads. Editing works even with Wi-Fi turned off."),
            ("shirt", "Change clothing or the background",
             "Select an area, describe the change in plain words, and pick the result you like best."),
            ("download", "Export a ready-to-use profile picture",
             "Save a square 512 × 512 image wherever you choose. Your original photo is never changed."),
        ):
            row = QHBoxLayout()
            row.setSpacing(16)
            box = QFrame()
            box.setProperty("role", "iconbox")
            box.setFixedSize(52, 52)
            bl = QHBoxLayout(box)
            ic = QLabel()
            T().bind(ic, lambda ic=ic, n=icon_name: ic.setPixmap(icons.pixmap(n, T().c("primary_text"), 26)))
            bl.addWidget(ic, 0, Qt.AlignCenter)
            row.addWidget(box, 0, Qt.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(3)
            col.addWidget(label(title, "h2"))
            col.addWidget(label(text, "muted", wrap=True))
            row.addLayout(col, 1)
            lay.addLayout(row)
        lay.addWidget(Callout("Next: a one-time setup of the AI model (about 2.7 GB). It takes a few minutes and "
                              "is the only step that may use the internet.", "neutral", "info"))
        lay.addStretch(1)
        return w

    def _model_page(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        self.ready_box = Callout("", "mint", "check")
        lay.addWidget(self.ready_box)
        self.problem_box = Callout("", "warn", "alert")
        lay.addWidget(self.problem_box)
        self.options = QWidget()
        ol = QVBoxLayout(self.options)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.setSpacing(10)
        group = QButtonGroup(self)
        self.opt_download = OptionTile(
            "Download it now (recommended)",
            "From Hugging Face, the public AI-model library. Only model files are downloaded; nothing about you "
            "or your photos is sent. Usually 3–10 minutes; you can pause and continue later.", "download", group)
        self.model_combo = QComboBox()
        extras = {"sd15": " · official model", "dreamshaper8": " · photorealistic fine-tune",
                  "sdxl": " · best quality, needs 16 GB memory"}
        for key in [DEFAULT_MODEL] + [k for k in ("sd15", "dreamshaper8", "sdxl") if k != DEFAULT_MODEL]:
            repo, name, size, note = KNOWN_MODELS[key]
            extra = " · recommended" if key == DEFAULT_MODEL else extras.get(key, "")
            self.model_combo.addItem(f"{name} ({size}{extra})", key)
        self.model_combo.setAccessibleName("Model to download")
        self.model_combo.currentIndexChanged.connect(self._sync_primary)
        self.opt_download.extra.addWidget(self.model_combo)
        self.memory_note = label("", "warn", wrap=True)
        self.opt_download.extra.addWidget(self.memory_note)
        self.opt_folder = OptionTile(
            "I have the model on a drive or in a folder",
            "Choose the model folder you were given (for example on a USB drive). It is copied to this Mac and "
            "checked, so the drive can be removed afterwards.", "folder", group)
        self.opt_demo = OptionTile(
            "Look around first (demo mode, no AI)",
            "Try the whole workflow with a simple non-AI fill. You can set up the model later from Settings.",
            "flask", group)
        for tile in (self.opt_download, self.opt_folder, self.opt_demo):
            ol.addWidget(tile)
            tile.radio.toggled.connect(self._sync_primary)
        self.opt_download.radio.setChecked(True)
        lay.addWidget(self.options)
        self.disk_label = label("", "caption", wrap=True)
        lay.addWidget(self.disk_label)
        self.model_error = Callout("", "danger", "alert")
        self.model_error.hide()
        lay.addWidget(self.model_error)
        lay.addStretch(1)
        return w

    def _progress_page(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        top = QHBoxLayout()
        self.pct = label("0%", "stat")
        top.addWidget(self.pct, 0, Qt.AlignBottom)
        self.amount = label("", "stat-sub")
        top.addWidget(self.amount, 0, Qt.AlignBottom)
        top.addStretch(1)
        self.rate = label("", "muted")
        top.addWidget(self.rate, 0, Qt.AlignBottom)
        lay.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(10)
        self.bar.setRange(0, 1000)
        lay.addWidget(self.bar)
        self.file_label = label("", "caption")
        lay.addWidget(self.file_label)
        self.progress_note = Callout("", "mint", "lock")
        lay.addWidget(self.progress_note)
        self.progress_error = Callout("", "danger", "alert")
        self.progress_error.hide()
        lay.addWidget(self.progress_error)
        lay.addStretch(1)
        return w

    def _done_page(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        row = QHBoxLayout()
        box = QFrame()
        box.setFixedSize(64, 64)
        box.setStyleSheet(f"background: {T().c('mint')}; border-radius: 32px;")
        bl = QHBoxLayout(box)
        ic = QLabel()
        ic.setPixmap(icons.pixmap("check", T().c("mint_text"), 32))
        bl.addWidget(ic, 0, Qt.AlignCenter)
        row.addWidget(box, 0, Qt.AlignTop)
        col = QVBoxLayout()
        self.done_title = label("", "h2")
        col.addWidget(self.done_title)
        self.done_text = label("", "muted", wrap=True)
        col.addWidget(self.done_text)
        row.addLayout(col, 1)
        lay.addLayout(row)
        tips = QFrame()
        tips.setProperty("role", "card-flat")
        tl = QVBoxLayout(tips)
        tl.setContentsMargins(18, 14, 18, 14)
        tl.setSpacing(6)
        tl.addWidget(label("How editing works", "h3"))
        for i, text in enumerate(("Import a portrait (or drag it onto the window).",
                                  "Click Clothing or Background, then fix the edges with the brush if needed.",
                                  "Pick an idea or describe the change, then press Generate locally.",
                                  "Compare, choose the version you like, and export it."), 1):
            tl.addWidget(label(f"{i}.  {text}", "muted", wrap=True))
        lay.addWidget(tips)
        lay.addStretch(1)
        return w

    # ------------------------------------------------------------------ navigation
    def _go(self, page: int) -> None:
        self.stack.setCurrentIndex(page)
        QTimer.singleShot(0, self.refit)
        self.skip_btn.setVisible(page == self.WELCOME)
        self.back_btn.setVisible(page == self.MODEL)
        self.secondary_btn.hide()
        self.primary_btn.show()
        self.primary_btn.setEnabled(True)
        if page == self.WELCOME:
            self.set_header("Welcome", "Welcome to Local Portrait Studio",
                            "Professional profile photos, edited by AI on this Mac.")
            self.primary_btn.setText("Continue")
        elif page == self.MODEL:
            self._refresh_model_page()
        elif page == self.PROGRESS:
            self.primary_btn.hide()
            self.secondary_btn.show()
            self.secondary_btn.setText("Pause" if not (self._job or {}).get("copy_from") else "Cancel")
            self.secondary_btn.setProperty("variant", "danger-outline")
            repolish(self.secondary_btn)
        elif page == self.DONE:
            self.set_header("All set", "You’re ready to edit", "")
            self.primary_btn.setText("Import a photo")
            self.secondary_btn.show()
            self.secondary_btn.setText("Close")
            self.secondary_btn.setProperty("variant", None)
            repolish(self.secondary_btn)
        self.primary_btn.setFocus()

    def _refresh_model_page(self) -> None:
        ctx = self.ctx
        ctx.refresh_model()
        r = ctx.readiness()
        m = ctx.model
        self.model_error.hide()
        ready = r["status"] == "ready"
        self.set_header("One-time setup", "The AI model" if not ready else "The AI model is ready",
                        "The editing model must be on this Mac before you can work offline." if not ready else "")
        self.ready_box.setVisible(ready)
        self.options.setVisible(not ready)
        self.disk_label.setVisible(not ready)
        if ready:
            where = "included with the app" if m.builtin else f"installed in {display_path(m.path)}"
            if self.ctx.parser is None:
                size = HELPER_MODELS[PARSER_KEY][2]
                self.ready_box.set_text(
                    f"<b>{m.name}</b> is {where}.<br><br>Recommended: add <b>portrait analysis</b> ({size}). It "
                    "finds your face, hair, clothes and background precisely, so Smart select is accurate and your "
                    "eyes, lips and skin are protected pixel by pixel. Licensed for non-commercial and educational "
                    "use.")
            else:
                self.ready_box.set_text(f"<b>{m.name}</b> is {where}, with portrait analysis. Everything needed "
                                        "to edit is on this Mac.")
        problem = None
        if r["status"] == "invalid":
            problem = f"The installed model needs attention: {r['detail']} Download it again or choose a folder."
        elif r["status"] == "deps":
            problem = f"{r['detail']}"
        self.problem_box.setVisible(problem is not None)
        if problem:
            self.problem_box.set_text(problem)
        models_dir = ctx.settings.models_dir
        try:
            free = shutil.disk_usage(models_dir if models_dir.exists() else models_dir.parent).free
            self.disk_label.setText(f"Models are stored in {display_path(models_dir)} · {human_size(free)} free "
                                    "on this Mac.")
        except OSError:
            self.disk_label.setText(f"Models are stored in {display_path(models_dir)}.")
        self._sync_primary()

    def _sync_primary(self, *_):
        if self.stack.currentIndex() != self.MODEL:
            return
        if self.ctx.readiness()["status"] == "ready":
            if self.ctx.parser is None:
                self.primary_btn.setText(f"Add portrait analysis ({HELPER_MODELS[PARSER_KEY][2]})")
                self.secondary_btn.show()
                self.secondary_btn.setText("Not now")
                self.secondary_btn.setProperty("variant", None)
                repolish(self.secondary_btn)
            else:
                self.primary_btn.setText("Continue")
            return
        key = self.model_combo.currentData()
        mem = physical_memory_gb()
        self.memory_note.setVisible(key == "sdxl" and mem is not None and mem < 15.5)
        self.memory_note.setText(f"This Mac has {mem:.0f} GB of memory; SDXL may be very slow or fail. "
                                 f"{KNOWN_MODELS[DEFAULT_MODEL][1]} is recommended." if mem else "")
        if self.opt_download.radio.isChecked():
            extra = f" + {HELPER_MODELS[PARSER_KEY][2]}" if self.ctx.parser is None else ""
            self.primary_btn.setText(f"Download ({KNOWN_MODELS[key][2]}{extra})")
        elif self.opt_folder.radio.isChecked():
            self.primary_btn.setText("Choose folder…")
        else:
            self.primary_btn.setText("Start in demo mode")

    def _back(self):
        if self.stack.currentIndex() == self.MODEL:
            self._go(self.WELCOME)

    def _primary(self):
        page = self.stack.currentIndex()
        if page == self.WELCOME:
            self._go(self.MODEL)
        elif page == self.MODEL:
            base = os.environ.get("LPS_MODEL_SOURCE", downloader.DEFAULT_BASE)
            if self.ctx.readiness()["status"] == "ready":
                if self.ctx.parser is None:
                    self._start({"keys": [PARSER_KEY], "dest": str(self.ctx.settings.models_dir), "base": base,
                                 "helper_only": True})
                else:
                    self._show_done(installed=False)
            elif self.opt_download.radio.isChecked():
                keys = [self.model_combo.currentData()] + ([PARSER_KEY] if self.ctx.parser is None else [])
                self._start({"keys": keys, "dest": str(self.ctx.settings.models_dir), "base": base})
            elif self.opt_folder.radio.isChecked():
                self._choose_folder()
            else:
                self.ctx.update_settings(engine="demo")
                self.accept()
        elif page == self.PROGRESS:
            self._start(self._job)            # "Try again"
        elif page == self.DONE:
            self.wants_import = True
            self.accept()

    def _secondary(self):
        page = self.stack.currentIndex()
        if page == self.MODEL:
            self._show_done(installed=False)
            return
        if page == self.PROGRESS:
            if self.client.running:
                self.secondary_btn.setEnabled(False)
                self.secondary_btn.setText("Pausing…")
                self.client.cancel()
            else:
                self._go(self.MODEL)
        elif page == self.DONE:
            self.accept()

    # ------------------------------------------------------------------ jobs
    def _choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose the model folder", os.path.expanduser("~"))
        if not folder:
            return
        check = check_model(folder)
        if not check.ok:
            self.model_error.set_text("<b>This folder is not a usable model.</b> " +
                                      (check.problems[0] if check.problems else "") +
                                      " Choose the folder that contains model_index.json.")
            self.model_error.show()
            return
        self._start({"copy_from": folder, "dest": str(self.ctx.settings.models_dir)})

    def _start(self, job: dict | None):
        if not job:
            return
        self._job = job
        copying = bool(job.get("copy_from"))
        if copying:
            name = os.path.basename(job["copy_from"].rstrip("/"))
            self.set_header("One-time setup", "Copying the AI model",
                            f"From {display_path(job['copy_from'])} to this Mac.")
            self.progress_note.set_text("Copying stays on this Mac. Nothing is uploaded or downloaded.")
        else:
            keys = job.get("keys") or [job.get("key")]
            main = keys[0]
            if main == PARSER_KEY:
                name, size = HELPER_MODELS[PARSER_KEY][1], HELPER_MODELS[PARSER_KEY][2]
                title = "Downloading portrait analysis"
            else:
                _repo, name, size, _note = KNOWN_MODELS[main]
                title = f"Downloading {name}"
                if PARSER_KEY in keys:
                    size = f"{size} + {HELPER_MODELS[PARSER_KEY][2]} for portrait analysis"
            self.set_header("One-time setup", title,
                            f"About {size}. You can keep using your Mac; the window shows the progress.")
            self.progress_note.set_text("A separate setup helper connects only to huggingface.co to fetch the "
                                        "model files, and checks each file against its published checksum. Your "
                                        "photos are never sent, and the editor itself stays offline.")
        self.progress_error.hide()
        self.pct.setText("0%")
        self.amount.setText("")
        self.rate.setText("Connecting…")
        self.file_label.setText("")
        self.bar.setValue(0)
        self._go(self.PROGRESS)
        self.secondary_btn.setEnabled(True)
        self.client.start(job)
        self.ctx.study.log("model_setup_start", mode="copy" if copying else "download")

    def _on_progress(self, ev: dict):
        total = max(1, ev["total"])
        frac = ev["done"] / total
        self.bar.setValue(int(frac * 1000))
        self.pct.setText(f"{frac * 100:.0f}%")
        self.amount.setText(f"  {human_size(ev['done'])} of {human_size(total)}")
        rate = ev["session_bytes"] / max(0.5, ev["elapsed"])
        if rate > 0 and ev["elapsed"] > 1.5:
            left = (total - ev["done"]) / rate
            mins = left / 60
            eta = "less than a minute left" if mins < 1 else f"about {mins:.0f} minute{'s' if mins >= 1.5 else ''} left"
            self.rate.setText(f"{human_size(rate)}/s · {eta}")
        if ev.get("file"):
            self.file_label.setText(ev["file"])

    def _on_finished(self, path: str):
        if (self._job or {}).get("helper_only"):
            self.ctx.refresh_model()
            self._show_done(installed=True)
            self.done_title.setText("Portrait analysis is installed")
            return
        self.ctx.update_settings(engine="diffusion", model_path=path)
        self.ctx.refresh_model()
        self.ctx.study.log("model_setup_done")
        if self.ctx.readiness()["ok"]:
            self._show_done(installed=True)
        else:
            self._on_failed("The model was installed but can't be used", self.ctx.readiness()["detail"])

    def _show_done(self, installed: bool):
        self._go(self.DONE)
        m = self.ctx.model
        name = m.name if m else "The AI model"
        self.done_title.setText(f"{name} is installed" if installed else f"{name} is ready")
        self.done_text.setText("From now on, editing never needs the internet. You can turn off Wi-Fi to be sure: "
                               "Settings → “Check that everything works offline” confirms it.")

    def _on_failed(self, title: str, message: str):
        self._go(self.PROGRESS)
        self.rate.setText("")
        self.progress_error.set_text(f"<b>{title}.</b> {message}")
        self.progress_error.show()
        self.secondary_btn.setEnabled(True)
        self.secondary_btn.setText("Back")
        self.secondary_btn.setProperty("variant", None)
        repolish(self.secondary_btn)
        self.primary_btn.show()
        self.primary_btn.setText("Try again")
        self.ctx.study.log("model_setup_error", title=title)

    def _on_canceled(self):
        copying = bool((self._job or {}).get("copy_from"))
        self._go(self.MODEL)
        if not copying:
            self.model_error.set_text("Download paused. Choose <b>Download</b> again to continue where it stopped.")
            self.model_error.show()

    def reject(self):
        if self.client.running:
            if not ConfirmDialog.ask(self, "Setup", "Pause the download?",
                                     "It continues where it stopped the next time you open the setup.",
                                     "Pause and close", icon_name="download"):
                return
            self.client.stop()
        self._finish()
        super().reject()

    def accept(self):
        self.client.stop()
        self._finish()
        super().accept()

    def _finish(self):
        if not self.ctx.settings.data.onboarded:
            self.ctx.update_settings(onboarded=True)
