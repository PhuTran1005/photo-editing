"""Modal overlay dialogs (import, pre-flight, export, confirmations, recovery, help)."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGraphicsDropShadowEffect,
                               QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QRadioButton,
                               QScrollArea, QSizePolicy, QSlider, QTableWidget, QTableWidgetItem, QTabWidget,
                               QVBoxLayout, QWidget)

from .. import APP_NAME, __version__, imaging, netguard
from ..fsutil import display_path, free_space, human_size, is_inside, same_file
from . import icons
from .theme import T
from .widgets import Callout, ElidedLabel, button, divider, frame, hbox, label, vbox


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------
class _FitScroll(QScrollArea):
    """Scroll area whose size hint is its content (Qt caps the default at ~24 text lines)."""

    def sizeHint(self):
        w = self.widget()
        if w is None:
            return super().sizeHint()
        hint = w.sizeHint()
        height = hint.height()
        layout = w.layout()
        width = max(self.width(), hint.width())
        if layout is not None and layout.hasHeightForWidth():
            height = layout.totalHeightForWidth(width)    # wrapped text at the real width, not the minimum
        return QSize(hint.width(), min(height + 2, self.maximumHeight()))

    def minimumSizeHint(self):
        return QSize(120, min(self.sizeHint().height(), 160))


class OverlayDialog(QDialog):
    """Frameless modal card over a dimmed copy of the main window."""

    def __init__(self, parent: QWidget, eyebrow: str, title: str, subtitle: str = "", width: int = 760,
                 closable: bool = True):
        host = parent.window() if parent else None
        super().__init__(host)
        self._host = host
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        self.setWindowTitle(title)
        self.setAccessibleName(title)
        self._width = width
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.card = QFrame()
        self.card.setProperty("role", "dialog")
        self.card.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Maximum)
        shadow = QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(60)
        shadow.setOffset(0, 18)
        shadow.setColor(QColor(0, 0, 0, 90))
        self.card.setGraphicsEffect(shadow)
        row.addWidget(self.card)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(1)

        card = QVBoxLayout(self.card)
        card.setContentsMargins(0, 0, 0, 0)
        card.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(34, 28, 22, 18)
        titles = QVBoxLayout()
        titles.setSpacing(6)
        self.eyebrow_label = label(eyebrow.upper(), "eyebrow")
        self.eyebrow_label.setVisible(bool(eyebrow))
        titles.addWidget(self.eyebrow_label)
        self.title_label = label(title, "title", wrap=True)
        titles.addWidget(self.title_label)
        self.subtitle_label = label(subtitle, "body", wrap=True)
        self.subtitle_label.setVisible(bool(subtitle))
        titles.addWidget(self.subtitle_label)
        head.addLayout(titles, 1)
        if closable:
            close = button("", "ghost", "x", tooltip="Close (Esc)")
            close.setFixedSize(36, 36)
            close.clicked.connect(self.reject)
            head.addWidget(close, 0, Qt.AlignTop)
        card.addLayout(head)
        card.addWidget(divider())
        self.scroll = _FitScroll()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        holder = QWidget()
        self.body = QVBoxLayout(holder)
        self.body.setContentsMargins(34, 24, 34, 24)
        self.body.setSpacing(16)
        self.scroll.setWidget(holder)
        card.addWidget(self.scroll, 1)
        card.addWidget(divider())
        self.footer = QHBoxLayout()
        self.footer.setContentsMargins(34, 18, 34, 22)
        self.footer.setSpacing(10)
        card.addLayout(self.footer)
        if host is not None:
            host.installEventFilter(self)
        self._sync_geometry()

    def _sync_geometry(self):
        if self._host is None:
            self.resize(self._width + 48, 760)
            self.card.setFixedWidth(self._width)
            return
        self.setGeometry(self._host.geometry())
        self.card.setFixedWidth(max(480, min(self._width, self._host.width() - 96)))
        self.scroll.setMaximumHeight(max(200, self._host.height() - 290))
        self.scroll.resize(self.card.width() - 2, self.scroll.height())
        self.scroll.updateGeometry()

    def eventFilter(self, obj, ev):
        if obj is self._host and ev.type() in (QEvent.Move, QEvent.Resize):
            self._sync_geometry()
        return super().eventFilter(obj, ev)

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, self.refit)      # wrapped text is measured correctly once the final width is known

    def refit(self) -> None:
        self.scroll.updateGeometry()
        self.card.updateGeometry()
        if self.layout() is not None:
            self.layout().activate()

    def paintEvent(self, _):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(8, 18, 28, 120 if not T().dark else 160))
        p.end()

    def done(self, result):
        if self._host is not None:
            self._host.removeEventFilter(self)
        super().done(result)

    def set_header(self, eyebrow: str, title: str, subtitle: str = "") -> None:
        self.eyebrow_label.setText(eyebrow.upper())
        self.eyebrow_label.setVisible(bool(eyebrow))
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)
        self.subtitle_label.setVisible(bool(subtitle))
        self.setWindowTitle(title)
        self.setAccessibleName(title)

    def add_footer(self, *widgets, left: tuple = ()):
        for w in left:
            self.footer.addWidget(w)
        self.footer.addStretch(1)
        for w in widgets:
            self.footer.addWidget(w)


def _key_value(key: str, value: str, value_role: str = "value") -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 10)
    lay.setSpacing(3)
    k = label(key.upper(), "caption")
    k.setStyleSheet("letter-spacing: 1px; font-weight: 700;")
    v = label(value, value_role, wrap=True)
    v.setTextInteractionFlags(Qt.TextSelectableByMouse)
    lay.addWidget(k)
    lay.addWidget(v)
    return w


# ---------------------------------------------------------------------------
# Simple confirmations
# ---------------------------------------------------------------------------
class ConfirmDialog(OverlayDialog):
    def __init__(self, parent, eyebrow, title, message, confirm_text="Continue", destructive=False,
                 details: list[str] | None = None, cancel_text="Cancel", icon_name: str | None = None):
        super().__init__(parent, eyebrow, title, width=620)
        row = QHBoxLayout()
        row.setSpacing(16)
        if icon_name:
            box = frame("iconbox", hbox(margins=(14, 14, 14, 14)))
            ic = QLabel()
            role = "danger_text" if destructive else "primary_text"
            ic.setPixmap(icons.pixmap(icon_name, T().c(role), 26))
            box.layout().addWidget(ic)
            box.setFixedSize(56, 56)
            if destructive:
                box.setStyleSheet(f"background: {T().c('danger_soft')}; border-radius: 14px;")
            row.addWidget(box, 0, Qt.AlignTop)
        text = label(message, "body", wrap=True)
        text.setTextFormat(Qt.RichText)
        row.addWidget(text, 1)
        self.body.addLayout(row)
        if details:
            box = frame("callout-neutral", vbox(*[label("•  " + d, "muted", wrap=True) for d in details],
                                                spacing=4, margins=(14, 12, 14, 12)))
            self.body.addWidget(box)
        cancel = button(cancel_text)
        cancel.clicked.connect(self.reject)
        ok = button(confirm_text, "danger" if destructive else "primary")
        ok.clicked.connect(self.accept)
        if cancel_text:
            self.add_footer(cancel, ok)
        else:
            self.add_footer(ok)
        ok.setDefault(True)
        (cancel if destructive else ok).setFocus()

    @classmethod
    def ask(cls, parent, *args, **kwargs) -> bool:
        return cls(parent, *args, **kwargs).exec() == QDialog.Accepted


class ChoiceDialog(OverlayDialog):
    """A question with several explicit answers; returns the chosen key (None when closed)."""

    def __init__(self, parent, eyebrow, title, message, choices: list[tuple[str, str, str | None]],
                 icon_name: str | None = "alert"):
        super().__init__(parent, eyebrow, title, width=640)
        self.choice = None
        row = QHBoxLayout()
        row.setSpacing(16)
        if icon_name:
            ic = QLabel()
            ic.setPixmap(icons.pixmap(icon_name, T().c("warn"), 28))
            row.addWidget(ic, 0, Qt.AlignTop)
        text = label(message, "body", wrap=True)
        text.setTextFormat(Qt.RichText)
        row.addWidget(text, 1)
        self.body.addLayout(row)
        buttons = []
        for key, text_, variant in choices:
            b = button(text_, variant)
            b.clicked.connect(lambda _=False, k=key: self._pick(k))
            buttons.append(b)
        self.add_footer(*buttons)
        buttons[-1].setDefault(True)
        buttons[-1].setFocus()

    def _pick(self, key):
        self.choice = key
        self.accept()

    @classmethod
    def ask(cls, parent, *args, **kwargs):
        dlg = cls(parent, *args, **kwargs)
        dlg.exec()
        return dlg.choice


def show_message(parent, title: str, message: str, eyebrow: str = "Notice", icon_name: str = "info",
                 details: list[str] | None = None, destructive: bool = False) -> None:
    ConfirmDialog(parent, eyebrow, title, message, "OK", destructive=False, details=details, cancel_text="",
                  icon_name=icon_name).exec()


class ResultsDialog(OverlayDialog):
    """Per-file outcomes of a cleanup, as the spec requires."""

    def __init__(self, parent, title: str, results: list[tuple[str, bool, str]], note: str = ""):
        deleted = sum(1 for r in results if r[1])
        kept = len(results) - deleted
        super().__init__(parent, "Cleanup report", title,
                         f"{deleted} file(s) deleted, {kept} kept." + (f" {note}" if note else ""), width=760)
        table = QTableWidget(len(results), 3)
        table.setHorizontalHeaderLabels(["FILE", "RESULT", "DETAIL"])
        table.verticalHeader().hide()
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionMode(QTableWidget.NoSelection)
        table.setShowGrid(False)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        for i, (rel, ok, detail) in enumerate(results):
            table.setItem(i, 0, QTableWidgetItem(rel))
            table.setItem(i, 1, QTableWidgetItem("Deleted" if ok else "Kept"))
            table.setItem(i, 2, QTableWidgetItem(detail))
        table.setMinimumHeight(min(380, 44 + 34 * len(results)))
        self.body.addWidget(table)
        ok = button("Done", "primary")
        ok.clicked.connect(self.accept)
        self.add_footer(ok)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
class ImportDialog(OverlayDialog):
    def __init__(self, parent, ctx, source: imaging.SourceImage):
        super().__init__(parent, "New session · step 1 of 3", "Open this photo for editing",
                         "The original stays exactly where it is. The app opens it read-only and never changes it.",
                         width=860)
        self.ctx = ctx
        self.source = source
        top = QHBoxLayout()
        top.setSpacing(24)
        thumb = QLabel()
        thumb.setFixedSize(220, 220)
        thumb.setAlignment(Qt.AlignCenter)
        thumb.setStyleSheet(f"background: {T().c('sunken')}; border-radius: 12px;")
        h, w = source.working.shape[:2]
        k = 440 / max(w, h)
        small = imaging.resize(source.working, (max(1, round(w * k)), max(1, round(h * k))))
        img = QImage(small.data, small.shape[1], small.shape[0], 3 * small.shape[1], QImage.Format_RGB888).copy()
        pm = QPixmap.fromImage(img)
        pm.setDevicePixelRatio(2)
        thumb.setPixmap(pm)
        top.addWidget(thumb, 0, Qt.AlignTop)

        info = QVBoxLayout()
        info.setSpacing(4)
        info.addWidget(_key_value("Original file", display_path(source.path)))
        dims = f"{source.width} × {source.height} px · {source.format} · {human_size(source.file_size)}"
        if source.scale < 1:
            dims += f"\nEdited as a {w} × {h} working copy in memory (original untouched)"
        info.addWidget(_key_value("Image", dims))
        name_lab = label("SESSION NAME", "caption")
        name_lab.setStyleSheet("letter-spacing: 1px; font-weight: 700;")
        self.name = QLineEdit(Path(source.name).stem.replace("_", " ").strip().capitalize()[:60] or "Portrait")
        self.name.setMaxLength(60)
        self.name.setAccessibleName("Session name")
        info.addWidget(name_lab)
        info.addWidget(self.name)
        info.addStretch(1)
        top.addLayout(info, 1)
        self.body.addLayout(top)

        self.body.addWidget(label("Where should working files go?", "h3"))
        persist_default = ctx.settings.data.persist_sessions
        session_path = display_path(ctx.settings.sessions_dir / "<new session>")
        self.persist = QRadioButton("Save working files in a private session folder (resume later)")
        self.memory = QRadioButton("Memory only: write nothing until I export")
        group = QButtonGroup(self)
        group.addButton(self.persist)
        group.addButton(self.memory)
        (self.persist if persist_default else self.memory).setChecked(True)
        self.body.addWidget(self.persist)
        self.body.addWidget(label(f"      Mask, generated versions, thumbnails and a session record → {session_path}",
                                  "caption", wrap=True))
        self.body.addWidget(self.memory)
        self.body.addWidget(label("      Versions are kept in RAM and discarded when you close the session.",
                                  "caption", wrap=True))

        notes = []
        if source.has_gps:
            notes.append("This photo contains <b>location (GPS) data</b>. Exports remove metadata by default.")
        elif source.has_exif:
            notes.append("This photo contains camera metadata. Exports remove it by default.")
        if source.icc_converted:
            notes.append("Colors were converted to sRGB for editing.")
        if notes:
            self.body.addWidget(Callout("<br>".join(notes), "neutral", "info"))
        cancel = button("Cancel")
        cancel.clicked.connect(self.reject)
        ok = button("Open in editor", "primary", "arrow_right")
        ok.clicked.connect(self.accept)
        ok.setDefault(True)
        self.add_footer(cancel, ok)

    def result_values(self) -> tuple[str, bool]:
        return (self.name.text().strip() or "Portrait", self.persist.isChecked())


# ---------------------------------------------------------------------------
# Pre-flight
# ---------------------------------------------------------------------------
class PreflightDialog(OverlayDialog):
    def __init__(self, parent, ctx, summary: dict, preview: QPixmap):
        minimal = ctx.settings.data.privacy_ui == "minimal" and ctx.study.active
        super().__init__(parent, "Ready to generate", "Confirm local generation",
                         "Review what the app will read, compute and keep." if not minimal else "", width=880)
        row = QHBoxLayout()
        row.setSpacing(26)
        pic = QLabel()
        pic.setPixmap(preview)
        pic.setFixedSize(preview.size() / preview.devicePixelRatio())
        pic.setStyleSheet(f"border: 6px solid {T().c('surface_alt')}; border-radius: 10px;")
        row.addWidget(pic, 0, Qt.AlignTop)
        rows = QVBoxLayout()
        rows.setSpacing(2)
        rows.addWidget(_key_value("Edit prompt", summary["prompt"]))
        rows.addWidget(_key_value("Run configuration", summary["config"]))
        if not minimal:
            rows.addWidget(_key_value("Model & compute", summary["model"]))
            rows.addWidget(_key_value("Storage", summary["storage"]))
            rows.addWidget(_key_value("Network", summary["network"]))
        rows.addStretch(1)
        row.addLayout(rows, 1)
        self.body.addLayout(row)
        self.body.addWidget(Callout(
            "Mask guidance limits changes to the purple region, and pixels outside it are copied back exactly. "
            "It cannot guarantee how the model renders the edited area itself.", "mint", "info"))
        self.always = QCheckBox("Show this summary before every generation")
        self.always.setChecked(True)
        back = button("Back to editor", icon="chevron_left")
        back.clicked.connect(self.reject)
        go = button("Start local generation", "primary", "sparkles")
        go.clicked.connect(self.accept)
        go.setDefault(True)
        go.setFocus()
        self.add_footer(back, go, left=(self.always,))


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
class ExportDialog(OverlayDialog):
    def __init__(self, parent, ctx, session, version_id: str):
        super().__init__(parent, "Export · step 3 of 3", "Export a profile-ready image",
                         "Only the file you export here is written outside the app's workspace.", width=900)
        self.ctx = ctx
        self.session = session
        self.version = session.get(version_id)
        self.result: dict | None = None
        s = ctx.settings.data
        x, y, size = session.frame

        row = QHBoxLayout()
        row.setSpacing(28)
        left = QVBoxLayout()
        self.preview = QLabel()
        self.preview.setFixedSize(260, 260)
        self.preview.setStyleSheet(f"border-radius: 12px; background: {T().c('sunken')};")
        img = session.image(version_id)
        crop = imaging.resize(np.ascontiguousarray(img[y:y + size, x:x + size]), (520, 520))
        qimg = QImage(crop.data, 520, 520, 1560, QImage.Format_RGB888).copy()
        pm = QPixmap.fromImage(qimg)
        pm.setDevicePixelRatio(2)
        self.preview.setPixmap(pm)
        left.addWidget(self.preview)
        left.addWidget(label(f"{self.version.label} · {self.version.title}", "h3"))
        left.addWidget(label("Exported from the square frame", "caption"))
        left.addStretch(1)
        row.addLayout(left)

        form = QGridLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(6)

        def cap(text):
            lab = label(text.upper(), "caption")
            lab.setStyleSheet("letter-spacing: 1px; font-weight: 700;")
            return lab

        base_name = Path(session.source.name).stem
        suffix = "" if self.version.kind == "original" else f"_{self.version.label.lower().replace(' ', '')}"
        self.filename = QLineEdit(f"{base_name}_profile{suffix}")
        self.filename.setAccessibleName("File name")
        default_dir = s.last_export_dir if s.last_export_dir and Path(s.last_export_dir).is_dir() else \
            str(Path.home() / "Pictures") if (Path.home() / "Pictures").is_dir() else str(Path.home())
        self.folder = default_dir
        self.folder_label = ElidedLabel(display_path(default_dir))
        self.folder_label.setStyleSheet(f"background: {T().c('input')}; border: 1px solid {T().c('border_strong')};"
                                        "border-radius: 8px; padding: 7px 8px;")
        browse = button("Choose…", icon="folder")
        browse.clicked.connect(self._browse)
        self.format = QComboBox()
        self.format.addItem("PNG (lossless)", "png")
        self.format.addItem("JPEG", "jpeg")
        self.format.setCurrentIndex(0 if s.export_format == "png" else 1)
        self.format.setAccessibleName("Format")
        self.size = QComboBox()
        sizes = [(512, "512 × 512 (profile standard)"), (1024, "1024 × 1024")]
        if size not in (512, 1024):
            sizes.append((size, f"{size} × {size} (frame resolution)"))
        for px, text in sizes:
            note = "  · upscaled" if px > size else ""
            self.size.addItem(text + note, px)
        idx = next((i for i in range(self.size.count()) if self.size.itemData(i) == s.export_size), 0)
        self.size.setCurrentIndex(idx)
        self.size.setAccessibleName("Size")
        self.quality = QSlider(Qt.Horizontal)
        self.quality.setRange(70, 100)
        self.quality.setValue(92)
        self.quality.setAccessibleName("JPEG quality")
        self.quality_label = label("Quality 92", "caption")
        self.quality.valueChanged.connect(lambda v: self.quality_label.setText(f"Quality {v}"))

        form.addWidget(cap("File name"), 0, 0, 1, 2)
        form.addWidget(self.filename, 1, 0, 1, 2)
        form.addWidget(cap("Destination"), 2, 0, 1, 2)
        dest = QHBoxLayout()
        dest.addWidget(self.folder_label, 1)
        dest.addWidget(browse)
        form.addLayout(dest, 3, 0, 1, 2)
        form.addWidget(cap("Format"), 4, 0)
        form.addWidget(cap("Size"), 4, 1)
        form.addWidget(self.format, 5, 0)
        form.addWidget(self.size, 5, 1)
        qrow = QHBoxLayout()
        qrow.addWidget(self.quality, 1)
        qrow.addWidget(self.quality_label)
        self.quality_row = QWidget()
        self.quality_row.setLayout(qrow)
        form.addWidget(self.quality_row, 6, 0, 1, 2)
        form.setRowMinimumHeight(7, 8)
        self.strip = QCheckBox("Remove photo metadata (location, camera, dates)")
        self.strip.setChecked(s.strip_metadata)
        self.ai_note = QCheckBox("Add an “AI-edited” note to the file’s metadata")
        self.ai_note.setChecked(s.ai_note)
        self.ai_note.setEnabled(self.version.kind == "edit")
        self.cleanup = QCheckBox("Clear this session’s working files after a successful export")
        self.cleanup.setEnabled(bool(session.dir))
        form.addWidget(self.strip, 8, 0, 1, 2)
        form.addWidget(self.ai_note, 9, 0, 1, 2)
        form.addWidget(self.cleanup, 10, 0, 1, 2)
        row.addLayout(form, 1)
        self.body.addLayout(row)

        self.notice = Callout("Clearing working files is explicit and irreversible. Your original photo and the "
                              "exported file are never deleted by the app.", "mint", "info")
        self.body.addWidget(self.notice)
        self.error = Callout("", "danger", "alert")
        self.error.hide()
        self.body.addWidget(self.error)

        self.format.currentIndexChanged.connect(self._format_changed)
        self._format_changed()
        cancel = button("Cancel")
        cancel.clicked.connect(self.reject)
        self.go = button("Export to this Mac", "primary", "download")
        self.go.clicked.connect(self._export)
        self.go.setDefault(True)
        self.add_footer(cancel, self.go)

    def _format_changed(self):
        self.quality_row.setVisible(self.format.currentData() == "jpeg")

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Choose export folder", self.folder)
        if folder:
            self.folder = folder
            self.folder_label.setFullText(display_path(folder))

    def _fail(self, text: str):
        self.error.set_text(text)
        self.error.show()

    def target_path(self) -> Path:
        fmt = self.format.currentData()
        ext = imaging.EXPORT_FORMATS[fmt][1]
        name = self.filename.text().strip()
        for e in (".png", ".jpg", ".jpeg"):
            if name.lower().endswith(e):
                name = name[: -len(e)]
        return Path(self.folder) / (name + ext)

    def _export(self):
        self.error.hide()
        name = self.filename.text().strip()
        if not name or any(c in name for c in '/\\:') or name.startswith("."):
            self._fail("Enter a file name without slashes or colons that does not start with a dot.")
            return
        path = self.target_path()
        folder = Path(self.folder)
        if is_inside(folder, self.ctx.settings.sessions_dir) or is_inside(folder, self.ctx.settings.models_dir):
            self._fail("Choose a folder outside the app's workspace, so session cleanup can never touch "
                       "your exported photo.")
            return
        if same_file(path, self.session.source.path):
            self._fail("That is your original photo. Exporting never overwrites the original. Choose another name.")
            return
        if not folder.is_dir():
            self._fail("The destination folder does not exist.")
            return
        if not os.access(folder, os.W_OK):
            self._fail("The app can't write to this folder. Choose another one (macOS may require permission).")
            return
        if path.exists():
            if not ConfirmDialog.ask(self, "File exists", f"Replace “{path.name}”?",
                                     f"A file with this name already exists in {display_path(folder)}. "
                                     "Replacing it cannot be undone.", "Replace", destructive=True,
                                     icon_name="alert"):
                return
        out_size = int(self.size.currentData())
        fmt = self.format.currentData()
        if free_space(folder) < out_size * out_size * 4 + 2_000_000:
            self._fail("There is not enough free disk space in that folder.")
            return
        try:
            im = imaging.render_export(self.session.image(self.version.id), self.session.frame, out_size)
            written = imaging.save_export(im, path, fmt, quality=self.quality.value(),
                                          strip_metadata=self.strip.isChecked(), ai_note=self.ai_note.isChecked(),
                                          exif_bytes=self.session.source.exif_bytes)
        except imaging.ExportError as exc:
            self._fail(f"<b>{exc.title}.</b> {exc.message} Your versions are unchanged.")
            return
        except Exception as exc:  # pragma: no cover - unexpected I/O failure
            self._fail(f"<b>Export failed.</b> {exc}. Your versions are unchanged.")
            return
        self.ctx.update_settings(last_export_dir=str(folder), export_format=fmt, export_size=out_size,
                                 strip_metadata=self.strip.isChecked(), ai_note=self.ai_note.isChecked())
        self.result = {"path": str(path), "bytes": written, "format": fmt, "size": out_size,
                       "stripped": self.strip.isChecked(), "cleanup": self.cleanup.isChecked() and self.cleanup.isEnabled()}
        self.accept()


# ---------------------------------------------------------------------------
# Network log
# ---------------------------------------------------------------------------
class NetworkLogDialog(OverlayDialog):
    def __init__(self, parent, ctx):
        events = netguard.events(include_self_test=True)
        count = netguard.blocked_count()
        super().__init__(parent, "Application request log", f"{count} outbound attempt(s) blocked this run",
                         "Every attempt by this app's own processes to open an internet connection or resolve a "
                         "host name is blocked and listed here. Self-tests are marked.", width=900)
        table = QTableWidget(len(events), 5)
        table.setHorizontalHeaderLabels(["TIME", "PROCESS", "ACTION", "TARGET", "ORIGIN"])
        table.verticalHeader().hide()
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setShowGrid(False)
        table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        for i, ev in enumerate(reversed(events)):
            vals = [time.strftime("%H:%M:%S", time.localtime(ev["time"])), ev.get("process", ""),
                    ev["kind"] + (" (self-test)" if ev.get("self_test") else ""), ev["target"], ev.get("origin", "")]
            for j, v in enumerate(vals):
                table.setItem(i, j, QTableWidgetItem(str(v)))
        table.setMinimumHeight(260)
        if not events:
            self.body.addWidget(Callout("No outbound attempts have been made by the app in this run.", "mint",
                                        "check"))
        else:
            self.body.addWidget(table)
        self.body.addWidget(label("Scope: Python-level guard inside the editor and engine processes. It is not an "
                                  "operating-system firewall and does not observe other apps.", "caption", wrap=True))
        ok = button("Close", "primary")
        ok.clicked.connect(self.accept)
        self.add_footer(ok)


# ---------------------------------------------------------------------------
# Help
# ---------------------------------------------------------------------------
SHORTCUTS = [
    ("⌘O", "Import a local photo", "Native file dialog; nothing is uploaded"),
    ("B / E", "Brush / Eraser", "When the canvas has focus"),
    ("F", "Frame tool (square crop)", "Drag inside to move, corners to resize"),
    ("H or Space + drag", "Pan the photo", "Space never paints"),
    ("[ / ]", "Smaller / larger brush", "Clamped to 2–600 px"),
    ("M", "Show or hide the mask overlay", ""),
    ("C", "Before/after compare", "← / → move the split (⇧ for bigger steps)"),
    ("Hold O", "Show the original while held", "Quick flick between before and after"),
    ("⌘Z / ⇧⌘Z", "Undo / Redo", "Mask strokes, frame, smart select, version switches"),
    ("⌘+ / ⌘− / ⌘0", "Zoom in / out / fit", "Pinch and two-finger scroll also work"),
    ("⌘↩", "Generate locally", "Only when mask, prompt and model are ready"),
    ("⌘.", "Cancel generation", "Esc never cancels a running generation"),
    ("⇧⌘E", "Export the selected version", ""),
    ("⌘,", "Settings", ""),
    ("⌘/", "This help", ""),
]


class HelpDialog(OverlayDialog):
    def __init__(self, parent, ctx, tab: int = 0):
        super().__init__(parent, "Help", APP_NAME, f"Version {__version__} · runs entirely on this computer",
                         width=900)
        tabs = QTabWidget()
        tabs.addTab(self._getting_started(), "Getting started")
        tabs.addTab(self._shortcuts(), "Keyboard")
        tabs.addTab(self._data(ctx), "Your data")
        tabs.addTab(self._about(ctx), "About")
        tabs.setCurrentIndex(tab)
        tabs.setMinimumHeight(430)
        self.body.addWidget(tabs)
        ok = button("Close", "primary")
        ok.clicked.connect(self.accept)
        self.add_footer(ok)

    def _getting_started(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 14, 4, 4)
        lay.setSpacing(12)
        steps = [
            ("Import a photo", "Home → Import a photo, or drag a picture onto the window. The original file is "
                               "never changed."),
            ("Choose the area to change", "Click Clothing or Background. The purple area will be regenerated. Fix "
                                          "the edges with the Brush (add) or Eraser (remove)."),
            ("Describe the change", "Click an idea such as “Navy blazer”, or write your own, for example “a white "
                                    "shirt with a grey jacket”. Describe clothes or scenery, not the person."),
            ("Generate", "Press Generate locally. It runs on this Mac; the first run loads the model and takes "
                         "longer. You can cancel at any time."),
            ("Compare and export", "Drag the split line to compare with the original. Use the version strip to "
                                   "switch results, then Export to save a 512 × 512 picture."),
            ("Clean up", "Privacy → Clear working files removes the temporary versions. Your original and exports "
                         "are kept."),
        ]
        for i, (title, text) in enumerate(steps, 1):
            row = QHBoxLayout()
            row.setSpacing(12)
            num = QLabel(str(i))
            num.setFixedSize(26, 26)
            num.setAlignment(Qt.AlignCenter)
            num.setStyleSheet(f"background: {T().c('primary_soft')}; color: {T().c('primary_text')};"
                              "border-radius: 13px; font-weight: 800;")
            row.addWidget(num, 0, Qt.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(2)
            col.addWidget(label(title, "h3"))
            col.addWidget(label(text, "muted", wrap=True))
            row.addLayout(col, 1)
            lay.addLayout(row)
        lay.addStretch(1)
        return w

    def _shortcuts(self):
        w = QWidget()
        grid = QGridLayout(w)
        grid.setContentsMargins(4, 14, 4, 4)
        grid.setVerticalSpacing(9)
        grid.setHorizontalSpacing(18)
        for i, (keys, action, note) in enumerate(SHORTCUTS):
            k = label(keys, "value")
            k.setStyleSheet(f"background: {T().c('surface_alt')}; border: 1px solid {T().c('border')};"
                            "border-radius: 6px; padding: 2px 8px;")
            grid.addWidget(k, i, 0, Qt.AlignLeft)
            grid.addWidget(label(action), i, 1)
            grid.addWidget(label(note, "caption"), i, 2)
        grid.setColumnStretch(2, 1)
        return w

    def _data(self, ctx):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 14, 4, 4)
        lay.setSpacing(10)
        items = [
            ("Original photo", "Opened read-only from where it is. Never copied, moved, modified or deleted."),
            ("Working files", f"Mask, versions, thumbnails and a session record in "
                              f"{display_path(ctx.settings.sessions_dir)}/<session>, a folder only your user account "
                              "can read. Or nothing at all in memory-only sessions."),
            ("Prompts", "Kept in the session record only if “Store prompts in session history” is on; "
                        "otherwise in memory only."),
            ("Exports", "Written only when you press Export, to the folder you choose. Metadata is removed by default."),
            ("Network", "No accounts, telemetry, cloud calls or downloads. A guard blocks and logs outbound "
                        "attempts from the app's own processes."),
            ("What the app can't control", "macOS features outside the app (Time Machine, iCloud Drive if you "
                                           "export into it, Spotlight, Recent Items, screenshots) and malware or "
                                           "other users with disk access. Local processing reduces exposure; it "
                                           "does not eliminate every risk."),
        ]
        for title, text in items:
            lay.addWidget(label(title, "h3"))
            lay.addWidget(label(text, "muted", wrap=True))
        lay.addStretch(1)
        return w

    def _about(self, ctx):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 14, 4, 4)
        lay.setSpacing(8)
        logo = QLabel()
        pm = icons.app_icon_pixmap(160)
        pm.setDevicePixelRatio(2)
        logo.setPixmap(pm)
        lay.addWidget(logo)
        lay.addWidget(label(f"{APP_NAME} {__version__}", "h2"))
        lay.addWidget(label("AI618 term project · Team 5 · offline AI profile-photo editing", "muted"))
        info = ctx.engine.info or {}
        model = ctx.model
        rows = [
            f"Python {sys.version.split()[0]} · {sys.platform}",
            f"Model: {ctx.model_label()}" + (f" ({model.repo_id})" if model and model.repo_id else ""),
            f"Model license: {model.license}" if model and model.license else "",
            f"Engine: {info.get('pipeline', 'not loaded')} · {info.get('device', '')} {info.get('dtype', '')}",
            "Icons adapted from Lucide (ISC License). Face detection: OpenCV Haar cascade (Apache 2.0).",
            "Generated images are produced by a diffusion model and may contain artifacts. Review every result "
            "before using it as your profile photo.",
        ]
        for r in rows:
            if r:
                lay.addWidget(label(r, "caption", wrap=True))
        lay.addStretch(1)
        return w
