"""Editor view: canvas + versions strip + inspector, and the generation workflow."""

from __future__ import annotations

import random
import re
import time

import cv2
import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QStackedLayout, QToolButton,
                               QVBoxLayout, QWidget)

from .. import imaging
from ..config import PHOTO_SUFFIX, QUALITY_PRESETS, SOFTNESS_PRESETS, STRENGTH_PRESETS
from ..fsutil import display_path
from ..retouch import TouchUp, TouchUpEngine
from ..session import ExportRecord, SessionError
from . import icons
from .canvas import ImageCanvas
from .dialogs import ChoiceDialog, ConfirmDialog, ExportDialog, PreflightDialog, show_message
from .filmstrip import Filmstrip
from .inspector import PROMPT_LIMIT, Inspector
from .theme import T, set_icon
from .widgets import Card, Pill, button, divider, fmt_seconds, label, set_compact, tool_button


FACE_WORDS = re.compile(r"\b(face|faces|facial|skin|lips?|lipstick|makeup|make-up|eyes?|eyebrows?|nose|smile|"
                        r"teeth|beauty|beautif\w*|younger|older|slimmer|thinner|wrinkles?|acne|blemish\w*|"
                        r"freckles?|retouch\w*|cheeks?|jaw)\b", re.I)


class MaskEdit(QUndoCommand):
    def __init__(self, page, box, before, after, text):
        super().__init__(text)
        self.page, self.box, self.before, self.after = page, box, before, after
        self._skip = True

    def redo(self):
        if self._skip:
            self._skip = False
            return
        self.page.apply_mask_patch(self.box, self.after)

    def undo(self):
        self.page.apply_mask_patch(self.box, self.before)


class FrameEdit(QUndoCommand):
    def __init__(self, page, old, new, text="Change frame", applied=True):
        super().__init__(text)
        self.page, self.old, self.new = page, tuple(old), tuple(new)
        self._skip = applied

    def redo(self):
        if self._skip:
            self._skip = False
            return
        self.page.apply_frame(self.new)

    def undo(self):
        self.page.apply_frame(self.old)


class VersionSwitch(QUndoCommand):
    def __init__(self, page, old, new):
        super().__init__("Switch version")
        self.page, self.old, self.new = page, old, new
        self._skip = True

    def redo(self):
        if self._skip:
            self._skip = False
            return
        self.page.apply_active(self.new)

    def undo(self):
        self.page.apply_active(self.old)


class EditorPage(QWidget):
    busyChanged = Signal(bool)
    setupRequested = Signal()
    exportFinished = Signal(dict)
    sessionClearedRequest = Signal()
    navigateRequested = Signal(str)

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.undo = QUndoStack(self)
        self.undo.setUndoLimit(200)
        self._job: dict | None = None
        self._mask_timer = QTimer(self)
        self._mask_timer.setSingleShot(True)
        self._mask_timer.setInterval(700)
        self._mask_timer.timeout.connect(self._save_mask)
        self._meta_timer = QTimer(self)
        self._meta_timer.setSingleShot(True)
        self._meta_timer.setInterval(900)
        self._meta_timer.timeout.connect(lambda: self.session and self.session.touch())
        self._tick = QTimer(self)
        self._tick.setInterval(250)
        self._tick.timeout.connect(self._update_elapsed)
        self._coverage = 0.0
        # Portrait analysis (face parts / hair / clothes / background), computed in the engine process.
        self._parse_cache: dict = {}        # (version id, frame) -> s x s category map, or None if unavailable
        self._parse_pending: dict = {}      # request id -> (key, crop size)
        self._parse_waiters: list = []      # (key, callback)
        self._protect_follows_parse = False  # no face detected yet: turn protection on once analysis finds one
        self._parse_timer = QTimer(self)
        self._parse_timer.setSingleShot(True)
        self._parse_timer.setInterval(700)
        self._parse_timer.timeout.connect(lambda: self.request_parse())
        # Touch-up tab: instant, non-AI adjustments previewed on the canvas until applied.
        self.mode = "ai"
        self._touch: TouchUpEngine | None = None
        self._touch_preview: np.ndarray | None = None
        self._touch_timer = QTimer(self)
        self._touch_timer.setSingleShot(True)
        self._touch_timer.setInterval(90)
        self._touch_timer.timeout.connect(self._render_touch)

        self.stack = QStackedLayout(self)
        self.empty = self._build_empty()
        self.stack.addWidget(self.empty)
        self.workspace = QWidget()
        self.stack.addWidget(self.workspace)
        self._build_workspace()
        self._wire()
        ctx.sessionChanged.connect(self.load_session)
        ctx.modelStatusChanged.connect(self.update_state)
        ctx.settingsChanged.connect(lambda _c: self.update_state())
        engine = ctx.engine
        engine.progress.connect(self._on_progress)
        engine.phaseChanged.connect(self._on_phase)
        engine.resultReady.connect(self._on_result)
        engine.jobFinished.connect(self._on_finished)
        engine.jobFailed.connect(self._on_failed)
        engine.warning.connect(self._on_warning)
        engine.parsed.connect(self._on_parsed)
        engine.parseFailed.connect(self._on_parse_failed)
        engine.loaded.connect(lambda _i: self._job and self._set_progress_phase("denoise"))
        self.load_session()

    @property
    def session(self):
        return self.ctx.session

    @property
    def busy(self) -> bool:
        return self._job is not None

    # ------------------------------------------------------------------ layout
    def _build_empty(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addStretch(1)
        card = Card(margins=(40, 36, 40, 36), spacing=12)
        card.setMaximumWidth(560)
        ic = QLabel()
        T().bind(ic, lambda: ic.setPixmap(icons.pixmap("image", T().c("primary_text"), 40)))
        card.body.addWidget(ic, 0, Qt.AlignHCenter)
        t = label("No photo open", "title")
        t.setAlignment(Qt.AlignCenter)
        card.body.addWidget(t)
        s = label("Import a portrait from this computer, or resume a recent session from Home.", "body", wrap=True)
        s.setAlignment(Qt.AlignCenter)
        card.body.addWidget(s)
        row = QHBoxLayout()
        row.addStretch(1)
        self.empty_import = button("Import a photo", "primary", "upload", size="lg")
        self.empty_home = button("Go to Home", icon="home")
        row.addWidget(self.empty_import)
        row.addWidget(self.empty_home)
        row.addStretch(1)
        card.body.addLayout(row)
        h = QHBoxLayout()
        h.addStretch(1)
        h.addWidget(card)
        h.addStretch(1)
        lay.addLayout(h)
        lay.addStretch(1)
        self.empty_home.clicked.connect(lambda: self.navigateRequested.emit("home"))
        return w

    def _build_workspace(self):
        root = QHBoxLayout(self.workspace)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(0)

        bar = QFrame()
        bar.setProperty("role", "toolbar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(14, 8, 14, 8)
        bl.setSpacing(4)
        cap = label("TOOLS", "caption")
        cap.setStyleSheet("font-weight: 800; letter-spacing: 1.4px;")
        self.tools_caption = cap
        bl.addWidget(cap)
        bl.addSpacing(6)
        self.tools = {
            "hand": tool_button("move", "", "Pan (H or hold Space)", True),
            "brush": tool_button("brush", "Brush", "Brush (B)", True),
            "eraser": tool_button("eraser", "Eraser", "Eraser (E)", True),
            "frame": tool_button("frame", "Frame", "Frame / square crop (F)", True),
        }
        for b in self.tools.values():
            bl.addWidget(b)
        bl.addSpacing(6)
        bl.addWidget(divider(vertical=True))
        bl.addSpacing(6)
        self.mask_btn = tool_button("eye", "Mask", "Show or hide the mask overlay (M)", True)
        self.mask_btn.setChecked(True)
        self.compare_btn = tool_button("compare", "Compare", "Before/after compare (C)", True)
        bl.addWidget(self.mask_btn)
        bl.addWidget(self.compare_btn)
        bl.addStretch(1)
        self.zoom_out_btn = tool_button("zoom_out", "", "Zoom out (⌘−)")
        self.zoom_label = QToolButton()
        self.zoom_label.setText("100%")
        self.zoom_label.setPopupMode(QToolButton.InstantPopup)
        self.zoom_label.setToolTip("Zoom presets")
        self.zoom_label.setMinimumWidth(58)
        zm = QMenu(self.zoom_label)
        for text, val in (("Fit to window", None), ("50%", 0.5), ("100%", 1.0), ("200%", 2.0)):
            act = zm.addAction(text)
            act.triggered.connect(lambda _=False, v=val: self.canvas.fit() if v is None else self.canvas.set_zoom(v))
        self.zoom_label.setMenu(zm)
        self.zoom_in_btn = tool_button("zoom_in", "", "Zoom in (⌘+)")
        self.fit_btn = tool_button("fit", "Fit", "Fit to window (⌘0)")
        for b in (self.zoom_out_btn, self.zoom_label, self.zoom_in_btn, self.fit_btn):
            bl.addWidget(b)
        bl.addSpacing(6)
        bl.addWidget(divider(vertical=True))
        bl.addSpacing(6)
        self.undo_btn = tool_button("undo", "Undo", "Undo (⌘Z)")
        self.redo_btn = tool_button("redo", "Redo", "Redo (⇧⌘Z)")
        bl.addWidget(self.undo_btn)
        bl.addWidget(self.redo_btn)
        left.addWidget(bar)

        info = QFrame()
        info.setProperty("role", "infobar")
        il = QHBoxLayout(info)
        il.setContentsMargins(18, 8, 18, 4)
        il.setSpacing(8)
        self.file_icon = QLabel()
        T().bind(self.file_icon, lambda: self.file_icon.setPixmap(icons.pixmap("image", T().c("text_muted"), 16)))
        self.file_label = label("", "h3")
        self.dims_label = label("", "caption")
        il.addWidget(self.file_icon)
        il.addWidget(self.file_label)
        il.addWidget(self.dims_label)
        il.addStretch(1)
        self.view_pill = Pill("Read-only original", "neutral", "lock")
        il.addWidget(self.view_pill)
        left.addWidget(info)

        self.canvas = ImageCanvas()
        left.addWidget(self.canvas, 1)
        self.hint = label("", "caption")
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setContentsMargins(0, 6, 0, 8)
        left.addWidget(self.hint)
        self.film = Filmstrip()
        left.addWidget(self.film)
        root.addLayout(left, 1)
        self.inspector = Inspector()
        root.addWidget(self.inspector)

    def _wire(self):
        c, ins = self.canvas, self.inspector
        for name, b in self.tools.items():
            b.clicked.connect(lambda _=False, n=name: self.set_tool(n))
        self.mask_btn.toggled.connect(self._set_mask_visible)
        self.compare_btn.toggled.connect(self.set_compare)
        self.zoom_in_btn.clicked.connect(lambda: c.zoom_by(1.25))
        self.zoom_out_btn.clicked.connect(lambda: c.zoom_by(0.8))
        self.fit_btn.clicked.connect(c.fit)
        self.undo_btn.clicked.connect(self.do_undo)
        self.redo_btn.clicked.connect(self.do_redo)
        self.undo.canUndoChanged.connect(lambda _v: self._sync_undo_buttons())
        self.undo.canRedoChanged.connect(lambda _v: self._sync_undo_buttons())
        self._sync_undo_buttons()

        c.strokeFinished.connect(self._on_stroke)
        c.frameChanged.connect(self._on_frame_dragged)
        c.toolRequested.connect(self.set_tool)
        c.maskToggleRequested.connect(lambda: self.mask_btn.setChecked(not self.mask_btn.isChecked()))
        c.compareToggleRequested.connect(lambda: self.compare_btn.setChecked(not self.compare_btn.isChecked()))
        c.brushStepRequested.connect(self._brush_step)
        c.viewChanged.connect(self._update_zoom_label)
        c.blockedInteraction.connect(lambda msg: self.hint.setText(msg))

        ins.tool_seg.changed.connect(self.set_tool)
        ins.brush_slider.valueChanged.connect(self._brush_changed)
        ins.frame_tool_btn.toggled.connect(lambda on: self.set_tool("frame" if on else "brush"))
        ins.auto_frame_btn.clicked.connect(self.auto_frame)
        ins.full_frame_btn.clicked.connect(self.full_frame)
        ins.smart_clothing.clicked.connect(lambda: self.smart_select("clothing"))
        ins.smart_background.clicked.connect(lambda: self.smart_select("background"))
        ins.smart_hair.clicked.connect(lambda: self.smart_select("hair"))
        ins.smart_face.clicked.connect(lambda: self.smart_select("face"))
        ins.invert_btn.clicked.connect(self.invert_mask)
        ins.clear_btn.clicked.connect(self.clear_mask)
        ins.protect_face.toggled.connect(self._protect_changed)
        ins.protect_face.clicked.connect(lambda _v: setattr(self, "_protect_follows_parse", False))
        ins.protect_hair.toggled.connect(lambda _v: self._update_face_guard())
        ins.softness.changed.connect(lambda v: self.ctx.update_settings(softness=v))
        ins.prompt.textChanged.connect(self._prompt_changed)
        ins.ideaChosen.connect(self._use_idea)
        ins.quality.changed.connect(self._quality_changed)
        ins.count.changed.connect(lambda _v: self.update_state())
        ins.strength.changed.connect(lambda v: self.ctx.update_settings(strength=v))
        ins.strength.changed.connect(lambda _v: self._update_face_note())
        ins.modeChanged.connect(self.set_mode)
        ins.touchChanged.connect(self._touch_timer.start)
        ins.applyTouchRequested.connect(self.apply_touch)
        ins.resetTouchRequested.connect(self.reset_touch)
        ins.touchSetupRequested.connect(self.setupRequested.emit)
        ins.count.changed.connect(lambda v: self.ctx.update_settings(results_per_run=int(v)))
        ins.negative.editingFinished.connect(self._negative_changed)
        ins.guidance.sliderReleased.connect(lambda: self.ctx.update_settings(guidance=ins.guidance.value() / 10))
        ins.photo_boost.toggled.connect(lambda v: self.ctx.update_settings(photo_boost=v))
        ins.generateRequested.connect(self.generate)
        ins.tips_close.clicked.connect(self._dismiss_tips)
        ins.cancelRequested.connect(self.cancel_generation)
        ins.error_retry.clicked.connect(self.generate)
        ins.error_settings.clicked.connect(lambda: self.navigateRequested.emit("settings"))
        ins.reuse_btn.clicked.connect(lambda: self.reuse_prompt(self.session.active_id))
        ins.export_btn.clicked.connect(self.export_active)
        for key, b in ins.rate_buttons.items():
            b.clicked.connect(lambda _=False, k=key: self._rate(k))
        self.film.selectRequested.connect(self.select_version)
        self.film.actionRequested.connect(self._version_action)
        self.film.variationRequested.connect(lambda: self.generate(variation=True))
        self.empty_import.clicked.connect(lambda: self.navigateRequested.emit("import"))
        self._load_option_defaults()

    def _dismiss_tips(self):
        self.inspector.tips_wrap.hide()
        self.ctx.update_settings(seen_editor_tips=True)

    def _load_option_defaults(self):
        s = self.ctx.settings.data
        ins = self.inspector
        ins.quality.set_value(s.quality)
        ins.strength.set_value(s.strength)
        ins.softness.set_value(s.softness)
        ins.count.set_value(str(s.results_per_run))
        ins.negative.setText(s.negative_prompt)
        ins.guidance.setValue(int(round(s.guidance * 10)))
        ins.photo_boost.setChecked(s.photo_boost)
        ins.quality_note.setText(f"{QUALITY_PRESETS.get(s.quality, QUALITY_PRESETS['balanced'])[1]} steps")

    # ------------------------------------------------------------------ session
    def load_session(self):
        s = self.session
        self.undo.clear()
        self.inspector.error.hide()
        self.inspector.tips_wrap.setVisible(not self.ctx.settings.data.seen_editor_tips)
        self._parse_cache.clear()
        self._parse_pending.clear()
        self._parse_waiters.clear()
        self.canvas.set_protect_mask(None)
        self.mode = "ai"
        self._touch = None
        self._touch_preview = None
        self.inspector.set_mode("ai")
        self.inspector.reset_touch()
        self.inspector.set_ideas("start")
        if s is None:
            self.stack.setCurrentWidget(self.empty)
            self.canvas.set_image(None)
            self.canvas.set_mask(None)
            return
        self.stack.setCurrentWidget(self.workspace)
        self.canvas.set_image(s.image(s.active_id), reset_view=True)
        self.canvas.set_before(s.source.working)
        self.canvas.set_mask(s.mask)
        self.canvas.set_frame(s.frame)
        self.compare_btn.setChecked(False)
        self.mask_btn.setChecked(True)
        self.set_tool("brush")
        self.inspector.prompt.blockSignals(True)
        self.inspector.prompt.setPlainText(s.prompt_draft or "")
        self.inspector.prompt.blockSignals(False)
        default_brush = max(8, int(s.frame[2] / 22))
        self.inspector.brush_slider.setValue(min(300, default_brush))
        self.canvas.set_brush(self.inspector.brush_slider.value())
        self.inspector.protect_face.setChecked(s.face is not None)
        self._protect_follows_parse = s.face is None
        self.file_label.setText(s.source.name)
        h, w = s.source.working.shape[:2]
        dims = f"· {s.source.width} × {s.source.height}"
        if s.source.scale < 1:
            dims += f" (editing a {w} × {h} working copy)"
        self.dims_label.setText(dims)
        self._recompute_coverage()
        self.refresh_versions()
        self.update_state()
        self.request_parse()          # prefetch: precise face protection and smart select need it
        QTimer.singleShot(0, self.canvas.setFocus)

    def refresh_versions(self):
        s = self.session
        if s is None:
            return
        self.film.busy = self.busy
        self.film.set_session(s, can_variation=self._variation_ok())
        self._update_details()
        self._update_view_pill()

    def _update_view_pill(self):
        s = self.session
        v = s.active
        if v.kind == "original":
            self.view_pill.set("Read-only original", "neutral", "lock")
        else:
            self.view_pill.set(f"Viewing {v.label}", "primary", "history")
        if self.mode == "touchup":
            self.inspector.heading.setText("Touch up your portrait")
        else:
            self.inspector.heading.setText("Edit your portrait" if not s.edits else "Refine the result")

    def _update_details(self):
        s = self.session
        ins = self.inspector
        v = s.active
        if v.kind != "edit":
            ins.details_wrap.hide()
            return
        ins.details_wrap.show()
        ins.details_pill.set(f"{v.label} · active", "primary", "history")
        ins.details_time.setText(time.strftime("%H:%M", time.localtime(v.created_at)))
        p = v.params
        base = s.get(v.base)
        if p.get("kind") == "touchup":
            ins.details_prompt.setText(TouchUp.from_params(p).describe())
            ins.details_meta.setText("Instant touch-up, no AI" + (f" · from {base.label}" if base else ""))
            ins.reuse_btn.setEnabled(False)
            ins.rating_row.setVisible(self.ctx.study.active and self.ctx.settings.data.ask_acceptability)
            for key, b in ins.rate_buttons.items():
                b.setChecked(v.rating == key)
            return
        prompt = v.prompt or "(prompt not stored)"
        ins.details_prompt.setText(f"“{prompt}”")
        bits = [f"{p.get('steps', '?')} steps", f"change {p.get('strength', '?')}", f"seed {v.seed}"]
        if v.runtime_s is not None:
            bits.append(f"{v.runtime_s:.0f} s")
        if v.device:
            bits.append(v.device)
        meta = " · ".join(bits) + f"\n{v.model or ''}" + (f" · from {base.label}" if base else "")
        ins.details_meta.setText(meta)
        ins.reuse_btn.setEnabled(bool(v.prompt))
        study = self.ctx.study.active and self.ctx.settings.data.ask_acceptability
        ins.rating_row.setVisible(study)
        for key, b in ins.rate_buttons.items():
            b.setChecked(v.rating == key)

    # ------------------------------------------------------------------ undo
    def do_undo(self):
        if not self.busy:
            self.undo.undo()

    def do_redo(self):
        if not self.busy:
            self.undo.redo()

    def _sync_undo_buttons(self):
        try:
            self.undo_btn.setEnabled(self.undo.canUndo() and not self.busy)
            self.redo_btn.setEnabled(self.undo.canRedo() and not self.busy)
        except RuntimeError:  # the undo stack signals while the page is being destroyed
            pass

    # ------------------------------------------------------------------ state
    def _can_generate(self) -> tuple[bool, str, str]:
        s = self.session
        if s is None:
            return False, "Import a photo first.", "none"
        r = self.ctx.readiness()
        if not r["ok"]:
            return False, f"{r['title']}. Set up a local model to generate.", "model"
        if self._coverage <= 0:
            return False, "Paint the area to change (it turns purple), or use Smart select.", "mask"
        prompt = self.inspector.prompt.toPlainText().strip()
        if not prompt:
            return False, "Describe the change you want in step 3.", "prompt"
        return True, "", ""

    def update_state(self):
        if self.session is None:
            return
        ins = self.inspector
        ok, reason, kind = self._can_generate()
        generating = self.busy
        ins.generate_btn.setVisible(not generating)
        ins.privacy_note.setVisible(not generating)
        ins.progress.setVisible(generating)
        if kind == "model":
            ins.generate_btn.setText("Set up a local model")
            ins.generate_btn.setEnabled(True)
        else:
            ins.generate_btn.setText("Generate locally")
            ins.generate_btn.setEnabled(ok)
        start = self.session.active
        if ok:
            eta = ""
            per_step = self.ctx.seconds_per_step.get(self.ctx.engine_key())
            if per_step:
                steps = QUALITY_PRESETS[ins.quality.value() or "balanced"][1]
                steps = max(1, int(steps * STRENGTH_PRESETS[ins.strength.value() or "replace"][1]))
                count = int(ins.count.value() or 1)
                total = per_step * steps * count
                eta = f"   ·   about {fmt_seconds(total)}"
            ins.reason.setText(f"Starts from: {start.label if start.kind == 'edit' else 'Original'}{eta}   ·   ⌘↩")
        else:
            ins.reason.setText(reason)
        demo = self.ctx.demo
        ins.privacy_note.set_text("Demo engine: a simple non-AI fill for trying the interface." if demo else
                                  "Photo, mask and prompt stay on this computer.")
        editable = not generating
        ins.mode.setEnabled(not generating)
        for w in (ins.frame_section, ins.region_section, ins.prompt_section, ins.options_section):
            w.setEnabled(editable)
        painting = editable and self.mode == "ai"
        self.canvas.set_editable(painting)
        for b in (self.tools["brush"], self.tools["eraser"], self.tools["frame"]):
            b.setEnabled(painting)
        face = self.session.face is not None and imaging.face_in_frame(self.session.face, self.session.frame)
        labels = self.parse_labels()
        precise = labels is not None and bool(np.isin(labels, imaging.FACE_CATEGORIES).any())
        face = face or precise
        ins.protect_face.setEnabled(bool(face) and editable)
        ins.protect_hair.setVisible(precise)
        ins.protect_hair.setEnabled(precise and editable and ins.protect_face.isChecked())
        ins.protect_face.setText("Protect detected face from edits" if face else "No face detected in the frame")
        ins.protect_face.setToolTip("Eyes, lips, skin and ears stay exactly as they are" if precise
                                    else "Keeps an oval around the detected face out of the edit")
        ins.smart_clothing.setEnabled((bool(face) or self.ctx.parser is not None) and editable)
        ins.smart_clothing.setToolTip("Estimate the clothing area below the face (refine with the brush)" if face
                                      else "Needs a detected face inside the frame")
        analysis = self.ctx.parser is not None
        for b, what in ((ins.smart_hair, "Select the hair and some room around it for a new hairstyle"),
                        (ins.smart_face, "Select the face for a light AI change (makeup, skin, a fresher look)")):
            b.setEnabled(analysis and editable)
            b.setToolTip(what if analysis else "Needs portrait analysis (Settings → Set up or change model…)")
        self._update_face_guard()
        self._update_face_note()
        self._update_hint()
        self.film.busy = generating
        self._sync_undo_buttons()

    def _update_face_guard(self):
        s = self.session
        if s is None:
            return
        if self.mode == "touchup":
            self.canvas.set_protect_mask(None)
            self.canvas.set_face_guard(None, False)
            return
        on = self.inspector.protect_face.isChecked() and self.inspector.protect_face.isEnabled()
        labels = self.parse_labels()
        if on and labels is not None and np.isin(labels, imaging.FACE_CATEGORIES).any():
            self.canvas.set_face_guard(None, False)
            shown = imaging.face_mask_from_labels(labels)
            hair = self.inspector.protect_hair.isChecked()
            if hair:
                shown[np.isin(labels, (imaging.HAIR, imaging.HAT))] = 255
            self.canvas.set_protect_mask(shown if self._coverage > 0 else None, s.frame,
                                         "FACE & HAIR PROTECTED" if hair else "FACE PROTECTED")
            return
        self.canvas.set_protect_mask(None)
        f = s.face if on else None
        ell = imaging.face_ellipse(f) if f else None
        self.canvas.set_face_guard(ell, ell is not None and self._coverage > 0)

    def _update_hint(self):
        if self.busy:
            text = "Generating locally. Editing is paused; you can still zoom, pan and compare."
        elif self.mode == "touchup":
            text = ("Preview, not saved yet. Apply to keep it as a new version; hold O to see the original."
                    if self._touch_preview is not None else
                    "Move a slider or pick a hair color to preview. Nothing changes until you apply it.")
        elif self.canvas.compare():
            text = "Drag the split handle (or press ← →) to inspect likeness and edit boundaries."
        elif self.canvas.tool() == "frame":
            text = "Drag inside the frame to move it, drag a corner to resize. Exports use this square."
        elif self._coverage <= 0:
            text = "Paint over the area you want to change, or use Smart select."
        elif not self.inspector.prompt.toPlainText().strip():
            text = "Purple overlay = area to be regenerated. Now describe the change in step 3."
        else:
            text = "Purple overlay = area to be regenerated. Everything else is kept pixel-for-pixel."
        self.hint.setText(text)

    def _recompute_coverage(self):
        s = self.session
        self._coverage = imaging.mask_coverage(s.mask, s.frame) if s else 0.0
        self.inspector.set_mask_status(self._coverage, True)
        if s:
            self.inspector.frame_pill.set(f"1:1 · {s.frame[2]} px", "neutral" if s.frame[2] >= 512 else "warn",
                                          "frame")

    # ------------------------------------------------------------------ tools
    def set_tool(self, tool: str):
        if self.busy and tool in ("brush", "eraser", "frame"):
            tool = "hand"
        for name, b in self.tools.items():
            b.setChecked(name == tool)
        self.canvas.set_tool(tool)
        self.inspector.frame_tool_btn.blockSignals(True)
        self.inspector.frame_tool_btn.setChecked(tool == "frame")
        self.inspector.frame_tool_btn.blockSignals(False)
        if tool in ("brush", "eraser"):
            self.inspector.tool_seg.set_value(tool)
            if not self.mask_btn.isChecked():
                self.mask_btn.setChecked(True)
            if self.compare_btn.isChecked():
                self.compare_btn.setChecked(False)
        self._update_hint()

    def _set_mask_visible(self, on: bool):
        self.canvas.set_show_mask(on)
        set_icon(self.mask_btn, "eye" if on else "eye_off", "text_muted", 18, checked_role="primary_text")

    def set_compare(self, on: bool):
        s = self.session
        if s is None:
            return
        if on and s.active.kind == "original":
            self.hint.setText("Select a generated version to compare it with the original.")
            self.compare_btn.blockSignals(True)
            self.compare_btn.setChecked(False)
            self.compare_btn.blockSignals(False)
            return
        self.canvas.set_compare(on, ("BEFORE · ORIGINAL", f"AFTER · {s.active.label.upper()}"))
        if on and self.canvas.tool() in ("brush", "eraser"):
            for name, b in self.tools.items():
                b.setChecked(name == "hand")
            self.canvas.set_tool("hand")
        self.ctx.study.log("compare", on=on)
        self._update_hint()

    def _brush_changed(self, value: int):
        self.canvas.set_brush(value)
        self.inspector.brush_value.setText(f"{value} px")

    def _brush_step(self, direction: int):
        v = self.inspector.brush_slider.value()
        step = max(2, int(v * 0.15))
        self.inspector.brush_slider.setValue(v + direction * step)

    def _update_zoom_label(self):
        self.zoom_label.setText(f"{self.canvas.zoom * 100:.0f}%")

    # ------------------------------------------------------------------ mask & frame edits
    def _on_stroke(self, box, before, after):
        label_text = "Erase mask" if self.canvas.tool() == "eraser" else "Paint mask"
        self.undo.push(MaskEdit(self, box, before, after, label_text))
        self._mask_changed()

    def apply_mask_patch(self, box, patch):
        s = self.session
        x0, y0, x1, y1 = box
        s.mask[y0:y1, x0:x1] = patch
        self.canvas.refresh_mask(box)
        self._mask_changed()

    def _replace_mask(self, new_mask: np.ndarray, text: str):
        s = self.session
        before = s.mask.copy()
        s.mask[...] = new_mask
        h, w = s.mask.shape
        self.undo.push(MaskEdit(self, (0, 0, w, h), before, s.mask.copy(), text))
        self.canvas.refresh_mask()
        self._mask_changed()

    def _mask_changed(self):
        self._recompute_coverage()
        self._mask_timer.start()
        self.update_state()
        self.refresh_versions_variation_only()

    def _variation_ok(self) -> bool:
        s = self.session
        return (bool(s and s.edits) and self._can_generate()[0] and not self.busy and self.mode == "ai"
                and s.active.params.get("kind") != "touchup")

    def refresh_versions_variation_only(self):
        """Keep the "New variation" button in sync without rebuilding thumbnails."""
        self.film.set_variation_enabled(self._variation_ok())

    def _save_mask(self):
        if self.session:
            self.session.save_mask()

    def smart_select(self, target: str):
        s = self.session
        if s is None or self.busy:
            return
        if self.ctx.parser is not None and self._parse_key() not in self._parse_cache:
            self.hint.setText("Analyzing the portrait (face, hair, clothes, background)…")
            self.request_parse(then=lambda _labels: self.smart_select(target))
            return
        labels = self.parse_labels()
        if target in ("hair", "face") and labels is None:
            show_message(self, "Portrait analysis needed", f"Selecting the {target} needs the portrait-analysis "
                         "model (0.3 GB). Add it in Settings → Set up or change model…, or paint the area with the "
                         "brush.", "Smart select", "info")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            base = s.image(s.active_id)
            x, y, size = s.frame
            if labels is not None:
                crop = np.ascontiguousarray(base[y:y + size, x:x + size])
                region = {"clothing": lambda: imaging.clothing_from_labels(labels, crop),
                          "background": lambda: imaging.background_from_labels(labels, crop),
                          "hair": lambda: imaging.hair_from_labels(labels),
                          "face": lambda: imaging.face_from_labels(labels)}[target]()
                if not region.any():
                    show_message(self, f"No {target} found", f"The portrait analysis found no {target} inside the "
                                 "frame. Paint the area with the brush instead.", "Smart select", "info")
                    return
            elif target == "clothing":
                region = imaging.clothing_mask(base, s.frame, s.face)
                if region is None:
                    show_message(self, "No face detected", "Clothing selection needs a detected face inside the "
                                 "frame. Paint the area with the brush instead.")
                    return
            else:
                region = imaging.background_mask(base, s.frame, s.face)
        finally:
            QApplication.restoreOverrideCursor()
        new = s.mask.copy()
        x, y, size = s.frame
        new[y:y + size, x:x + size] = region
        self._replace_mask(new, f"Select {target}")
        self.mask_btn.setChecked(True)
        self.compare_btn.setChecked(False)
        self.set_tool("brush")
        ins = self.inspector
        self._protect_follows_parse = False
        # Protection follows what was selected: the face and hair stay untouched unless they are the target.
        if target == "face":
            ins.protect_face.setChecked(False)
            ins.strength.set_value("light")
        else:
            if ins.protect_face.isEnabled():
                ins.protect_face.setChecked(True)
            ins.protect_hair.setChecked(target != "hair")
        ins.set_ideas(target)
        self.update_state()                     # before the hint below: it would replace it
        self.ctx.study.log("smart_select", target=target, coverage=round(self._coverage, 4))
        how = "Selected" if labels is not None else "Estimated"
        if target == "hair":
            text = ("Selected the hair with room around it; your face stays protected. Describe a hairstyle, or use "
                    "Touch-up for an instant color change.")
        elif target == "face":
            text = ("Selected the face with a Light change: the AI adjusts details and keeps your features. Larger "
                    "amounts make the photo look less like you.")
        else:
            text = f"{how} {target}. Check the edges, then refine with Brush (B) or Eraser (E)."
        self.hint.setText(text)

    def invert_mask(self):
        s = self.session
        if s is None or self.busy:
            return
        x, y, size = s.frame
        if not (s.mask[y:y + size, x:x + size] >= 128).any():
            self.hint.setText("Select or paint something first. Inverting an empty selection would select the "
                              "whole photo, including your face.")
            return
        new = s.mask.copy()
        x, y, size = s.frame
        new[y:y + size, x:x + size] = 255 - new[y:y + size, x:x + size]
        self._replace_mask(new, "Invert mask")

    def clear_mask(self):
        s = self.session
        if s is None or self.busy or not s.mask.any():
            return
        self._replace_mask(np.zeros_like(s.mask), "Clear mask")

    def _on_frame_dragged(self, old, new):
        self.undo.push(FrameEdit(self, old, new))
        self.apply_frame(new, from_canvas=True)

    def apply_frame(self, frame, from_canvas: bool = False):
        s = self.session
        s.frame = tuple(int(v) for v in frame)
        s.auto_framed = False
        if not from_canvas:
            self.canvas.set_frame(s.frame)
        self._recompute_coverage()
        self._meta_timer.start()
        self.update_state()
        self.refresh_versions()
        self._parse_timer.start()

    def _set_frame_cmd(self, frame, text):
        s = self.session
        if s is None or self.busy or tuple(frame) == tuple(s.frame):
            return
        self.undo.push(FrameEdit(self, s.frame, frame, text, applied=False))

    def auto_frame(self):
        s = self.session
        if s is None:
            return
        h, w = s.mask.shape
        if s.face is None:
            self.hint.setText("No face detected, so the frame was centered instead.")
        self._set_frame_cmd(imaging.auto_frame(w, h, s.face), "Auto-frame")

    def full_frame(self):
        s = self.session
        if s is None:
            return
        h, w = s.mask.shape
        self._set_frame_cmd(imaging.full_frame(w, h), "Largest square")

    def _protect_changed(self, _on):
        self._update_face_guard()
        self._update_face_note()
        self.inspector.protect_hair.setEnabled(self.inspector.protect_face.isChecked()
                                               and self.inspector.protect_hair.isVisible())

    # ------------------------------------------------------------------ prompt & options
    def _prompt_changed(self):
        ed = self.inspector.prompt
        text = ed.toPlainText()
        if len(text) > PROMPT_LIMIT:
            cursor = ed.textCursor()
            pos = min(cursor.position(), PROMPT_LIMIT)
            ed.blockSignals(True)
            ed.setPlainText(text[:PROMPT_LIMIT])
            cursor = ed.textCursor()
            cursor.setPosition(pos)
            ed.setTextCursor(cursor)
            ed.blockSignals(False)
            text = text[:PROMPT_LIMIT]
        self.inspector.prompt_count.setText(f"{len(text)}/{PROMPT_LIMIT}")
        self._update_face_note()
        if self.session:
            self.session.prompt_draft = text
            if self.session.store_prompts:
                self._meta_timer.start()
        self.update_state()
        self.refresh_versions_variation_only()

    def _update_face_note(self):
        """Explain what a face-related description will (not) do with the current protection and amount."""
        ins = self.inspector
        if not FACE_WORDS.search(ins.prompt.toPlainText()):
            ins.face_note.hide()
            return
        if ins.protect_face.isChecked() and ins.protect_face.isEnabled():
            text = ("Your face is protected, so this description cannot change it. To edit the face, use Smart "
                    "select → Face (a light AI change), or the Touch-up tab for skin (instant, no AI).")
        elif (ins.strength.value() or "replace") != "light":
            text = "Face edits keep your likeness best with Amount of change set to Light (step 4)."
        else:
            text = "Light change: the AI adjusts details and keeps your features. Compare before exporting."
        ins.face_note.setText(text)
        ins.face_note.show()

    def _negative_changed(self):
        # The "avoid" text is remembered as a default only when prompt history may be stored.
        if self.ctx.settings.data.store_prompts:
            self.ctx.update_settings(negative_prompt=self.inspector.negative.text())

    def _use_idea(self, prompt: str):
        self.inspector.prompt.setPlainText(prompt)
        self.inspector.prompt.setFocus()
        self.ctx.study.log("idea_chip")

    def _quality_changed(self, value: str):
        self.ctx.update_settings(quality=value)
        self.inspector.quality_note.setText(f"{QUALITY_PRESETS[value][1]} steps")

    def reuse_prompt(self, vid: str):
        v = self.session.get(vid) if self.session else None
        if v is None or not v.prompt:
            return
        if v.params.get("kind") == "touchup":
            self.hint.setText("Touch-up versions have no prompt. Open the Touch-up tab to adjust again.")
            return
        ins = self.inspector
        ins.prompt.setPlainText(v.prompt)
        p = v.params
        if p.get("quality") in QUALITY_PRESETS:
            ins.quality.set_value(p["quality"])
        if p.get("strength_key") in STRENGTH_PRESETS:
            ins.strength.set_value(p["strength_key"])
        if v.negative_prompt is not None:
            ins.negative.setText(v.negative_prompt)
        self.hint.setText(f"Prompt and settings from {v.label} restored.")

    # ------------------------------------------------------------------ versions
    def select_version(self, vid: str):
        s = self.session
        if s is None or vid == s.active_id:
            return
        old = s.active_id
        if self.apply_active(vid):
            self.undo.push(VersionSwitch(self, old, vid))
            self.ctx.study.log("select_version", version=vid)

    def apply_active(self, vid: str) -> bool:
        s = self.session
        if s is None or s.get(vid) is None:
            return False
        try:
            img = s.image(vid)
        except SessionError as exc:
            show_message(self, exc.title, exc.message, "Version", "alert")
            return False
        s.set_active(vid)
        self.canvas.set_image(img)
        if self.mode == "touchup":
            self._prepare_touch()
        if s.active.kind == "original" and self.canvas.compare():
            self.compare_btn.setChecked(False)
        elif self.canvas.compare():
            self.canvas.set_compare(True, ("BEFORE · ORIGINAL", f"AFTER · {s.active.label.upper()}"))
        self.refresh_versions()
        self.update_state()
        return True

    def _version_action(self, action: str, vid: str):
        s = self.session
        if s is None:
            return
        if action == "activate":
            self.select_version(vid)
        elif action == "compare":
            self.select_version(vid)
            self.compare_btn.setChecked(True)
        elif action == "reuse":
            self.reuse_prompt(vid)
        elif action == "export":
            self.select_version(vid)
            self.export_active()
        elif action == "delete":
            self.delete_version(vid)

    def delete_version(self, vid: str):
        s = self.session
        v = s.get(vid)
        if v is None or v.kind == "original" or self.busy:
            return
        detail = [f"{v.file} and {v.thumb} in the session folder"] if s.dir and v.file else \
            ["The in-memory image (nothing on disk)"]
        dependents = [x.label for x in s.edits if x.base == vid]
        if dependents:
            detail.append(f"{', '.join(dependents)} started from this version; they are complete images and stay.")
        if not ConfirmDialog.ask(self, "Delete version", f"Delete {v.label}?",
                                 "This removes only this temporary version. Your original photo and any exported "
                                 "files are not affected.", "Delete version", destructive=True, details=detail,
                                 icon_name="trash"):
            return
        s.delete_version(vid)
        self.canvas.set_image(s.image(s.active_id))
        if self.mode == "touchup":
            self._prepare_touch()
        if s.active.kind == "original":
            self.compare_btn.setChecked(False)
        self.film._thumbs.clear()
        self.undo.clear()
        self.refresh_versions()
        self.update_state()
        self.ctx.sessionUpdated.emit()
        self.ctx.study.log("delete_version")

    def _rate(self, key: str):
        s = self.session
        if s is None:
            return
        s.rate(s.active_id, key)
        self.ctx.study.log("acceptability", version=s.active_id, rating=key)
        self._update_details()

    # ------------------------------------------------------------------ portrait analysis
    def _parse_key(self, base_id: str | None = None):
        s = self.session
        return (base_id or s.active_id, tuple(s.frame))

    def parse_labels(self, base_id: str | None = None):
        if self.session is None:
            return None
        return self._parse_cache.get(self._parse_key(base_id))

    def request_parse(self, base_id: str | None = None, then=None) -> None:
        """Ask the engine to label face parts / hair / clothes / background in the current frame."""
        s = self.session
        if s is None:
            return
        key = self._parse_key(base_id)
        if self.ctx.parser is None or key in self._parse_cache:
            if then:
                then(self._parse_cache.get(key))
            return
        if then:
            self._parse_waiters.append((key, then))
        if key in [k for k, _ in self._parse_pending.values()]:
            return
        x, y, size = key[1]
        crop = np.ascontiguousarray(s.image(key[0])[y:y + size, x:x + size])
        if size > 768:
            crop = imaging.resize(crop, (768, 768))
        rid = self.ctx.engine.parse(crop, str(self.ctx.parser), self.ctx.settings.data.device)
        self._parse_pending[rid] = (key, size)

    def _on_parsed(self, ev: dict):
        entry = self._parse_pending.pop(ev.get("request_id"), None)
        if entry is None or self.session is None:
            return
        key, size = entry
        labels = ev["labels"]
        if labels.shape != (size, size):
            labels = cv2.resize(labels, (size, size), interpolation=cv2.INTER_NEAREST)
        self._parse_cache[key] = labels
        if self._protect_follows_parse and key == self._parse_key() and np.isin(labels, imaging.FACE_CATEGORIES).any():
            # The basic detector missed the face (e.g. against a bright white backdrop), the analysis found it.
            self._protect_follows_parse = False
            self.inspector.protect_face.setChecked(True)
        self._run_parse_waiters(key)
        self.update_state()

    def _on_parse_failed(self, ev: dict):
        entry = self._parse_pending.pop(ev.get("request_id"), None)
        if entry is None:
            return
        self._parse_cache[entry[0]] = None        # fall back to the basic detector for this frame
        self._run_parse_waiters(entry[0])

    def _run_parse_waiters(self, key):
        ready = [cb for k, cb in self._parse_waiters if k == key]
        self._parse_waiters = [(k, cb) for k, cb in self._parse_waiters if k != key]
        for cb in ready:
            cb(self._parse_cache.get(key))

    # ------------------------------------------------------------------ generation
    def generate(self, variation: bool = False):
        if self.busy or self.session is None:
            return
        if self.mode != "ai":
            self.set_mode("ai")
        ok, reason, kind = self._can_generate()
        if kind == "model":
            self.setupRequested.emit()
            self.update_state()
            return
        if not ok:
            self.hint.setText(reason)
            return
        s = self.session
        ins = self.inspector
        settings = self.ctx.settings.data
        protect = ins.protect_face.isChecked() and ins.protect_face.isEnabled()
        base_id = s.active_id
        if variation and s.active.kind == "edit":
            # A variation re-runs the same edit with a new seed, from the image that edit started from.
            base_id = s.active.base if s.active.base and s.get(s.active.base) else "v0"
        if self.ctx.parser is not None and self._parse_key(base_id) not in self._parse_cache:
            self.hint.setText("Analyzing the portrait before generating…")
            self.request_parse(base_id, then=lambda _labels: self.generate(variation))
            return
        labels = self.parse_labels(base_id)
        x, y, size = s.frame
        selected = s.mask[y:y + size, x:x + size] >= 128
        if labels is not None:
            face_area = np.isin(labels, imaging.FACE_CATEGORIES)
        else:
            face_area = np.zeros((size, size), bool)
            f = imaging.face_in_frame(s.face, s.frame)
            if f:
                tmp = np.zeros((size, size), np.uint8)
                imaging._draw_ellipse(tmp, imaging.face_ellipse(f), 255)
                face_area = tmp > 0
        overlap = float((selected & face_area).sum()) / max(1, int(face_area.sum()))
        amount = ins.strength.value() or "replace"
        if not protect and overlap > 0.05 and amount != "light":
            name = STRENGTH_PRESETS[amount][0]
            choice = ChoiceDialog.ask(
                self, "Your face", "The selection covers your face",
                f"About {overlap * 100:.0f}% of your face is selected and the amount of change is "
                f"<b>{name}</b>, so the AI would redraw your eyes, lips and skin from scratch. That usually makes the "
                "photo look less like you. A <b>Light</b> change keeps your features and adjusts details.",
                [("cancel", "Cancel", "ghost"), ("protect", "Protect my face", None),
                 ("anyway", f"Keep {name}", None), ("light", "Use a Light change", "primary")])
            if choice in (None, "cancel"):
                return
            if choice == "protect":
                ins.protect_face.setChecked(True)
                protect = True
            elif choice == "light":
                ins.strength.set_value("light")
        base = s.image(base_id)
        res = self.ctx.native_res
        softness_key = ins.softness.value() or "medium"
        inputs = imaging.prepare_generation(base, s.mask, s.frame, res, face=s.face, protect_face=protect,
                                            softness=SOFTNESS_PRESETS[softness_key][1], labels=labels,
                                            protect_hair=protect and ins.protect_hair.isChecked())
        if inputs.coverage <= 0:
            show_message(self, "Nothing to change", "After protecting the face and hair, the selection is empty. "
                         "To change the hair, untick “Keep hair unchanged” (or use Smart select → Hair); to change "
                         "the face, use Smart select → Face.", "Mask", "info")
            return
        quality = ins.quality.value() or "balanced"
        strength_key = ins.strength.value() or "replace"
        count = int(ins.count.value() or 1)
        steps = QUALITY_PRESETS[quality][1]
        strength = STRENGTH_PRESETS[strength_key][1]
        guidance = ins.guidance.value() / 10
        if ins.fixed_seed.isChecked() and not variation:
            seeds = [ins.seed.value() + i for i in range(count)]
        else:
            seeds = [random.randint(0, 2_147_483_647) for _ in range(count)]
        prompt = ins.prompt.toPlainText().strip()
        negative = ins.negative.text().strip()
        boost = ins.photo_boost.isChecked()
        model_prompt = prompt + (PHOTO_SUFFIX if boost else "")
        params = {"steps": steps, "quality": quality, "strength": strength, "strength_key": strength_key,
                  "guidance": guidance, "res": res, "size": [inputs.width, inputs.height], "softness": softness_key,
                  "protect_face": inputs.protected_face, "precise_face": inputs.precise_face, "photo_boost": boost}

        if settings.preflight:
            preview = self._preflight_preview(base, inputs)
            r = self.ctx.readiness()
            storage = (f"New versions are saved in {display_path(s.dir)}" if s.persist and s.dir
                       else "Memory only: nothing is written to disk")
            info = self.ctx.engine.info or {}
            device = info.get("device") or ("Apple GPU (Metal) if available, else CPU" if settings.device == "auto"
                                            else settings.device)
            summary = {
                "prompt": prompt,
                "config": f"{inputs.width} × {inputs.height} focus area · {steps} steps · change {strength} · "
                          f"{count} result(s)"
                          + (f" · seed {seeds[0]}" if ins.fixed_seed.isChecked() else ""),
                "model": f"{self.ctx.model_label()} · {device}"
                         + ("" if r.get("loaded", True) else " · loads on first use"),
                "storage": storage,
                "network": f"Outbound requests blocked for the editor and engine "
                           f"({self.ctx.blocked_count()} attempt(s) so far)",
            }
            dlg = PreflightDialog(self, self.ctx, summary, preview)
            accepted = dlg.exec()
            if not dlg.always.isChecked():
                self.ctx.update_settings(preflight=False)
            if not accepted:
                self.ctx.study.log("preflight_back")
                return
        job = {"image": inputs.image, "mask": inputs.mask, "res": res, "width": inputs.width,
               "height": inputs.height, "prompt": model_prompt, "negative_prompt": negative, "steps": steps,
               "guidance": guidance, "strength": strength, "seeds": seeds, "preview": True}
        cfg = self.ctx.engine_config()
        alpha = cv2.resize(inputs.blend, (256, 256), interpolation=cv2.INTER_AREA)
        k = 256.0 / size
        cx0, cy0, cx1, cy1 = inputs.crop
        preview_rect = (int(cx0 * k), int(cy0 * k), max(1, int(round((cx1 - cx0) * k))),
                        max(1, int(round((cy1 - cy0) * k))))
        self._job = {"inputs": inputs, "base_id": base_id, "base": base, "prompt": prompt, "negative": negative,
                     "params": params, "started": time.time(), "results": 0, "count": count, "alpha": alpha,
                     "model": self.ctx.model_label(), "loaded": self.ctx.engine.loaded_key == cfg["key"],
                     "preview_rect": preview_rect}
        self._job["id"] = self.ctx.engine.generate(cfg, job)
        ins.error.hide()
        self.set_tool("hand")
        self.compare_btn.setChecked(False)
        self.mask_btn.setChecked(True)
        self._begin_progress()
        self.update_state()
        self.busyChanged.emit(True)
        self.ctx.study.log("generate_start", steps=steps, count=count, coverage=round(inputs.coverage, 4),
                           prompt_chars=len(prompt), variation=variation)

    def _preflight_preview(self, base, inputs) -> QPixmap:
        x, y, s = inputs.frame
        crop = imaging.resize(np.ascontiguousarray(base[y:y + s, x:x + s]), (560, 560)).astype(np.float32)
        a = cv2.resize(inputs.blend, (560, 560), interpolation=cv2.INTER_AREA)[..., None] * 0.55
        r, g, b = T().mask_rgb
        mixed = (crop * (1 - a) + np.array([r, g, b], np.float32) * a).clip(0, 255).astype(np.uint8)
        img = QImage(mixed.data, 560, 560, 1680, QImage.Format_RGB888).copy()
        pm = QPixmap.fromImage(img)
        pm.setDevicePixelRatio(2)
        return pm

    def _begin_progress(self):
        ins = self.inspector
        ins.bar.setRange(0, 0)
        ins.step_big.setText("–")
        ins.step_total.setText("")
        ins.result_of.setText("")
        ins.elapsed.setText("0 s")
        loaded = self._job["loaded"]
        ins.set_phase("denoise" if loaded else "load")
        ins.phase_note.setText("Starting…" if loaded else
                               "Loading the model into memory. The first run can take a minute; "
                               "progress is not measurable during loading.")
        ins.cancel_btn.setEnabled(True)
        ins.cancel_btn.setText("Cancel generation")
        self._tick.start()

    def _set_progress_phase(self, phase: str):
        self.inspector.set_phase(phase)

    def _update_elapsed(self):
        if self._job:
            self.inspector.elapsed.setText(fmt_seconds(time.time() - self._job["started"]))

    def _on_phase(self, phase: str):
        if not self._job:
            return
        ins = self.inspector
        ins.set_phase("load")
        ins.bar.setRange(0, 0)
        ins.phase_note.setText("Importing the AI libraries…" if phase == "importing" else
                               "Loading model weights from disk (first run only)…")

    def _on_progress(self, ev: dict):
        if not self._job:
            return
        ins = self.inspector
        total = max(1, int(ev.get("total", 1)))
        step = int(ev.get("step", 0))
        ins.bar.setRange(0, total)
        ins.bar.setValue(step)
        ins.step_big.setText(str(step))
        ins.step_total.setText(f"/ {total}")
        count = ev.get("count", 1)
        ins.result_of.setText(f"Result {ev.get('index', 0) + 1} of {count}" if count > 1 else "denoising steps")
        if ev.get("phase") == "finishing":
            ins.set_phase("blend")
            ins.phase_note.setText("Decoding the image and blending it into your photo…")
        else:
            ins.set_phase("denoise")
            ins.phase_note.setText("Live preview (approximate) shown on the canvas.")
        preview = ev.get("preview")
        if preview is not None:
            self._show_preview(preview)

    def _show_preview(self, preview: np.ndarray):
        px, py, pw, ph = self._job["preview_rect"]
        pv = np.zeros((256, 256, 3), np.float32)
        patch = cv2.resize(preview, (pw, ph), interpolation=cv2.INTER_CUBIC).astype(np.float32)
        pv[py:py + ph, px:px + pw] = patch[:256 - py, :256 - px]
        a = self._job["alpha"][..., None]
        rgba = np.concatenate([pv * a, a * 255.0], axis=2).clip(0, 255).astype(np.uint8)
        rgba = np.ascontiguousarray(rgba)
        img = QImage(rgba.data, 256, 256, 1024, QImage.Format_RGBA8888_Premultiplied).copy()
        self.canvas.set_preview(img)

    def _on_result(self, ev: dict):
        job = self._job
        s = self.session
        if not job or s is None:
            return
        out = imaging.composite(job["base"], ev["image"], job["inputs"], seed=int(ev.get("seed", 0)))
        info = self.ctx.engine.info or {}
        previous = s.active_id
        s.add_version(out, base=job["base_id"], prompt=job["prompt"], negative_prompt=job["negative"],
                          params=job["params"], seed=ev["seed"], runtime_s=ev.get("runtime_s", 0),
                          model=job["model"], device=info.get("device", ""), frame=job["inputs"].frame,
                          coverage=job["inputs"].coverage)
        job["results"] += 1
        steps = max(1, int(job["params"].get("steps", 1) * job["params"].get("strength", 1.0)))
        if ev.get("runtime_s"):
            self.ctx.seconds_per_step[self.ctx.engine_key()] = float(ev["runtime_s"]) / steps
        if job["results"] == 1:
            self.canvas.set_image(out)          # show the first result as soon as it exists
        else:
            s.set_active(previous)              # later results are added without changing the view
        self.refresh_versions()
        self.ctx.sessionUpdated.emit()

    def _end_job(self):
        self._tick.stop()
        self.canvas.set_preview(None)
        job = self._job
        self._job = None
        s = self.session
        if s is not None:
            try:
                self.canvas.set_image(s.image(s.active_id))   # canvas always shows the active version
            except SessionError:
                pass
        self.update_state()
        self.refresh_versions()
        self.busyChanged.emit(False)
        return job

    def _on_finished(self, ev: dict):
        job = self._end_job()
        if job is None:
            return
        elapsed = time.time() - job["started"]
        if ev.get("canceled"):
            kept = job["results"]
            note = (f"Generation canceled. {kept} finished result{'s were' if kept > 1 else ' was'} kept; "
                    "your photo and mask are unchanged." if kept else
                    "Generation canceled. Your photo, mask and existing versions are unchanged.")
            self.ctx.toastRequested.emit(note, "info")
            self.ctx.study.log("generate_cancel", elapsed=round(elapsed, 1), results=job["results"])
            return
        n = job["results"]
        self.ctx.study.log("generate_done", elapsed=round(elapsed, 1), results=n)
        if n == 0:
            return
        s = self.session
        if s.active.kind == "edit":
            self.canvas.set_image(s.image(s.active_id))
            self.mask_btn.setChecked(False)
            self.compare_btn.setChecked(True)
            self.canvas.set_split(0.5)
        where = "saved in the session folder" if s.persist else "kept in memory only"
        self.ctx.toastRequested.emit(f"{n} new version{'s' if n > 1 else ''} in {fmt_seconds(elapsed)}, {where}. "
                                     "Drag the split to compare.", "check")

    def _on_failed(self, ev: dict):
        job = self._end_job()
        if job is None:
            return
        cat = ev.get("category", "engine")
        self.inspector.show_error(ev.get("title", "Generation failed"), ev.get("message", ""),
                                  ev.get("hint", "") + " Your photo, mask and existing versions are unchanged.",
                                  settings_button=cat in ("model_files", "dependency", "numerical", "out_of_memory",
                                                          "device", "network_blocked"))
        self.ctx.study.log("generate_error", category=cat)

    def _on_warning(self, ev: dict):
        self.ctx.toastRequested.emit(f"{ev.get('title', 'Note')}: {ev.get('message', '')}", "alert")

    def cancel_generation(self):
        if not self.busy:
            return
        self.inspector.cancel_btn.setEnabled(False)
        self.inspector.cancel_btn.setText("Canceling…")
        self.inspector.phase_note.setText("Canceling at the next step. The unfinished result is discarded; "
                                          "results that already finished are kept.")
        self.ctx.engine.cancel()

    # ------------------------------------------------------------------ touch-up (instant, no AI)
    def set_mode(self, mode: str):
        if self.session is None or (self.busy and mode != "ai"):
            self.inspector.set_mode(self.mode)
            return
        if mode == self.mode:
            self.inspector.set_mode(mode)
            return
        self.mode = mode
        self.inspector.set_mode(mode)
        if mode == "touchup":
            self._mask_was_shown = self.mask_btn.isChecked()
            self.mask_btn.setChecked(False)
            self.set_tool("hand")
            self._prepare_touch()
        else:
            self._touch_timer.stop()
            self._touch_preview = None
            self.canvas.set_image(self.session.image(self.session.active_id))
            self.mask_btn.setChecked(getattr(self, "_mask_was_shown", True))
            self.set_tool("brush")
        self.ctx.study.log("mode", mode=mode)
        self._update_view_pill()
        self.update_state()
        self.refresh_versions_variation_only()

    def _prepare_touch(self):
        """(Re)build the touch-up layers for the active version, once its portrait analysis is known."""
        s = self.session
        ins = self.inspector
        self._touch = None
        self._touch_preview = None
        if s is None:
            return
        if self.ctx.parser is None:
            ins.set_touch_state("Touch-up needs the portrait-analysis model (0.3 GB) to find skin and hair. It "
                                "downloads once and then works offline.", setup=True)
            self._update_hint()
            return
        key = self._parse_key()
        if key not in self._parse_cache:
            ins.set_touch_state("Analyzing the portrait (skin, eyes, lips, hair)…")
            self.request_parse(then=lambda _labels: self.mode == "touchup" and self._parse_key() == key
                               and self._prepare_touch())
            return
        labels = self._parse_cache.get(key)
        if labels is None:
            ins.set_touch_state("The portrait analysis did not work for this photo, so touch-up is not available.")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self._touch = TouchUpEngine(s.image(s.active_id), s.frame, labels)
        finally:
            QApplication.restoreOverrideCursor()
        face, hair = self._touch.has_face, self._touch.has_hair
        if not face and not hair:
            ins.set_touch_state("No face or hair found inside the frame.", face=False, hair=False)
        else:
            ins.set_touch_state(None, face=face, hair=hair)
        self._render_touch()

    def _render_touch(self):
        s = self.session
        if self.mode != "touchup" or s is None or self._touch is None:
            return
        t = self.inspector.touch_values()
        if t.active():
            self._touch_preview = self._touch.render(t)
            self.canvas.set_image(self._touch_preview)
        else:
            self._touch_preview = None
            self.canvas.set_image(s.image(s.active_id))
        ins = self.inspector
        ins.apply_touch_btn.setEnabled(self._touch_preview is not None)
        ins.touch_reason.setText(f"Starts from: {s.active.label if s.active.kind == 'edit' else 'Original'}"
                                 + ("   ·   " + t.describe()[len("Touch-up: "):] if t.active() else ""))
        self._update_hint()

    def apply_touch(self):
        s = self.session
        if s is None or self._touch is None or self.busy:
            return
        t = self.inspector.touch_values()
        if not t.active():
            return
        t0 = time.time()
        out = self._touch.render(t)
        base_id = s.active_id
        x, y, size = s.frame
        changed = float(np.mean(np.any(out[y:y + size, x:x + size] != s.image(base_id)[y:y + size, x:x + size],
                                       axis=2)))
        labels = self.parse_labels(base_id)
        v = s.add_version(out, base=base_id, prompt=t.describe(), negative_prompt="",
                          params={"kind": "touchup", **t.to_params()}, seed=0, runtime_s=time.time() - t0,
                          model="Touch-up (no AI)", device="this computer", frame=s.frame, coverage=changed,
                          title=t.title())
        if labels is not None:
            self._parse_cache[(v.id, tuple(s.frame))] = labels     # same people, same places: no new analysis
        self.inspector.reset_touch()
        self._touch_preview = None
        self.canvas.set_image(out)
        self.ctx.study.log("touchup_apply", **{k: round(float(val), 2) if isinstance(val, float) else val
                                                for k, val in t.to_params().items()})
        self.refresh_versions()
        self.ctx.sessionUpdated.emit()
        self._prepare_touch()
        self.compare_btn.setChecked(True)
        self.canvas.set_split(0.5)
        where = "saved in the session folder" if s.persist else "kept in memory only"
        self.ctx.toastRequested.emit(f"Touch-up saved as {v.label}, {where}. Drag the split to compare.", "check")

    def reset_touch(self):
        self.inspector.reset_touch()
        self._render_touch()

    # ------------------------------------------------------------------ export
    def export_active(self):
        s = self.session
        if s is None or self.busy:
            return
        if self.mode == "touchup" and self._touch_preview is not None:
            choice = ChoiceDialog.ask(self, "Touch-up", "Apply the touch-up first?",
                                      "The preview on the canvas is not a version yet. Export saves the active "
                                      f"version ({s.active.label}).",
                                      [("cancel", "Cancel", "ghost"), ("skip", "Export without it", None),
                                       ("apply", "Apply and export", "primary")], icon_name="info")
            if choice in (None, "cancel"):
                return
            if choice == "apply":
                self.apply_touch()
        dlg = ExportDialog(self, self.ctx, s, s.active_id)
        if dlg.exec() != ExportDialog.Accepted or not dlg.result:
            return
        r = dlg.result
        s.record_export(ExportRecord(r["path"], time.time(), s.active_id, r["size"], r["format"], r["bytes"],
                                     r["stripped"]))
        self.ctx.study.log("export", size=r["size"], format=r["format"], stripped=r["stripped"])
        self.ctx.sessionUpdated.emit()
        self.exportFinished.emit(r)
        if r["cleanup"]:
            self.sessionClearedRequest.emit()

    def on_theme_changed(self):
        self.film._thumbs.clear()
        if self.session is not None:
            self.refresh_versions()
            self.inspector.set_mask_status(self._coverage, True)
            self._recompute_coverage()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        width = self.width() - self.inspector.width()
        level = 2 if width < 880 else 1 if width < 1060 else 0
        if level != getattr(self, "_compact", None):
            self._compact = level
            for b in (*self.tools.values(), self.mask_btn, self.compare_btn):
                set_compact(b, level >= 2)
            for b in (self.fit_btn, self.undo_btn, self.redo_btn):
                set_compact(b, level >= 1)
            self.tools_caption.setVisible(level == 0)

    # ------------------------------------------------------------------ undo integration for menus
    def can_export(self) -> bool:
        return self.session is not None and not self.busy
