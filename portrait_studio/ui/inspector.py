"""Right-hand editing inspector: frame, region, prompt, options, generate/progress."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QProgressBar,
                               QScrollArea, QSizePolicy, QSlider, QSpinBox, QToolButton, QVBoxLayout, QWidget)

from ..config import QUALITY_PRESETS, SOFTNESS_PRESETS, STRENGTH_PRESETS
from .theme import T, set_icon
from .widgets import (Callout, FlowLayout, NumberBadge, Pill, Segmented, Spinner, button, divider, label)

PROMPT_LIMIT = 500

IDEAS = [
    ("Navy blazer", "a tailored navy blazer over a crisp white shirt, professional, natural fabric folds"),
    ("White shirt", "a crisp white button-down collared shirt, professional, natural fabric folds"),
    ("Charcoal suit", "a charcoal grey business suit jacket with a light blue shirt, professional"),
    ("Smart sweater", "a smart dark green merino crew-neck sweater, business casual"),
    ("Studio grey", "a plain smooth light grey studio background, evenly lit"),
    ("Soft office", "a softly blurred modern office interior background, warm natural light, bokeh, shallow depth of field"),
    ("Outdoor green", "a softly blurred green park background in daylight, shallow depth of field"),
    ("Clean white", "a clean plain white background, evenly lit"),
]


class Section(QWidget):
    def __init__(self, number: str, title: str, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.badge = NumberBadge(number)
        self.badge.setFixedSize(24, 24)
        self.title = label(title, "h3")
        head.addWidget(self.badge)
        head.addWidget(self.title)
        head.addStretch(1)
        self.right = QHBoxLayout()
        head.addLayout(self.right)
        lay.addLayout(head)
        self.body = lay


class Inspector(QFrame):
    generateRequested = Signal()
    cancelRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("role", "panel")
        self.setFixedWidth(396)                   # 384 px of content + the 10 px scrollbar (+2)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        head = QVBoxLayout()
        head.setContentsMargins(24, 22, 24, 12)
        head.setSpacing(4)
        head.addWidget(label("LOCAL INPAINTING", "eyebrow"))
        self.heading = label("Edit your portrait", "title")
        head.addWidget(self.heading)
        outer.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        self.content = QVBoxLayout(content)
        self.content.setContentsMargins(0, 0, 0, 8)
        self.content.setSpacing(0)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        self._build_tips()
        self._build_details()
        self._build_frame()
        self.content.addWidget(divider())
        self._build_region()
        self.content.addWidget(divider())
        self._build_prompt()
        self.content.addWidget(divider())
        self._build_options()
        self.content.addStretch(1)

        outer.addWidget(divider())
        self._build_footer(outer)

    # ------------------------------------------------------------------ sections
    def _build_tips(self):
        self.tips = QFrame()
        self.tips.setProperty("role", "callout")
        lay = QVBoxLayout(self.tips)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(4)
        lay.addWidget(label("New here? Three steps:", "h3"))
        for text in ("1. Under “Area to change”, click Clothing or Background.",
                     "2. Under “Describe the change”, click an idea or type your own.",
                     "3. Press Generate locally, then compare and export."):
            lay.addWidget(label(text, wrap=True))
        self.tips_close = button("Got it", size="sm")
        lay.addWidget(self.tips_close, 0, Qt.AlignRight)
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(20, 4, 20, 8)
        wl.addWidget(self.tips)
        self.tips_wrap = wrap
        self.content.addWidget(wrap)

    def _build_details(self):
        self.details = QFrame()
        self.details.setProperty("role", "card-flat")
        lay = QVBoxLayout(self.details)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(6)
        row = QHBoxLayout()
        self.details_pill = Pill("Edit 01", "primary", "history")
        row.addWidget(self.details_pill)
        row.addStretch(1)
        self.details_time = label("", "caption")
        row.addWidget(self.details_time)
        lay.addLayout(row)
        self.details_prompt = label("", "muted", wrap=True)
        self.details_prompt.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.details_prompt)
        self.details_meta = label("", "caption", wrap=True)
        lay.addWidget(self.details_meta)
        btns = QHBoxLayout()
        self.reuse_btn = button("Reuse prompt", "ghost", "refresh", size="sm")
        self.export_btn = button("Export…", "ghost", "download", size="sm")
        btns.addWidget(self.reuse_btn)
        btns.addWidget(self.export_btn)
        btns.addStretch(1)
        lay.addLayout(btns)
        self.rating_row = QWidget()
        rr = QHBoxLayout(self.rating_row)
        rr.setContentsMargins(0, 4, 0, 0)
        rr.addWidget(label("Acceptable as a profile photo?", "caption"))
        self.rate_buttons = {}
        for key, text in (("yes", "Yes"), ("no", "No"), ("unsure", "Unsure")):
            b = button(text, "chip")
            b.setCheckable(True)
            self.rate_buttons[key] = b
            rr.addWidget(b)
        rr.addStretch(1)
        lay.addWidget(self.rating_row)
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(20, 4, 20, 12)
        wl.addWidget(self.details)
        self.details_wrap = wrap
        self.content.addWidget(wrap)
        wrap.hide()

    def _build_frame(self):
        sec = Section("1", "Frame")
        self.frame_pill = Pill("1:1", "neutral", "frame")
        sec.right.addWidget(self.frame_pill)
        sec.body.addWidget(label("The square that becomes your profile photo. Edits are generated inside it.",
                                 "caption", wrap=True))
        row = QHBoxLayout()
        row.setSpacing(6)
        self.frame_tool_btn = button("Adjust", size="sm", tooltip="Move or resize the frame on the photo (F)")
        self.frame_tool_btn.setCheckable(True)
        self.auto_frame_btn = button("Auto-frame", size="sm", tooltip="Center a head-and-shoulders square on the "
                                                                      "detected face")
        self.full_frame_btn = button("Max square", size="sm", tooltip="Use the largest square that fits the photo")
        for b in (self.frame_tool_btn, self.auto_frame_btn, self.full_frame_btn):
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            row.addWidget(b)
        sec.body.addLayout(row)
        self.frame_section = sec
        self.content.addWidget(sec)

    def _build_region(self):
        sec = Section("2", "Area to change")
        self.mask_pill = Pill("No mask", "neutral")
        sec.right.addWidget(self.mask_pill)
        sec.body.addWidget(label("Paint over clothing or background. Pixels outside the purple area are kept "
                                 "exactly as they are.", "caption", wrap=True))
        sec.body.addWidget(label("Smart select (an estimate; refine with the brush)", "caption"))
        smart = QHBoxLayout()
        smart.setSpacing(6)
        self.smart_clothing = button("Clothing", size="sm", icon="shirt", icon_role="violet_text",
                                     tooltip="Estimate the clothing area below the face")
        self.smart_background = button("Background", size="sm", icon="mountain", icon_role="violet_text",
                                       tooltip="Estimate the background behind the person")
        self.invert_btn = button("", size="sm", icon="invert", icon_role="text_muted", tooltip="Invert mask (⌘I)")
        self.clear_btn = button("", size="sm", icon="trash", icon_role="text_muted", tooltip="Clear mask")
        for b in (self.invert_btn, self.clear_btn):
            b.setFixedWidth(34)
        smart.addWidget(self.smart_clothing)
        smart.addWidget(self.smart_background)
        smart.addStretch(1)
        smart.addWidget(self.invert_btn)
        smart.addWidget(self.clear_btn)
        sec.body.addLayout(smart)
        tools = QHBoxLayout()
        self.tool_seg = Segmented([("brush", "Brush"), ("eraser", "Eraser")], "brush",
                                  icons_map={"brush": "brush", "eraser": "eraser"})
        tools.addWidget(self.tool_seg, 1)
        sec.body.addLayout(tools)
        size_row = QHBoxLayout()
        size_row.addWidget(label("Brush size", "muted"))
        size_row.addStretch(1)
        self.brush_value = label("48 px", "value")
        size_row.addWidget(self.brush_value)
        sec.body.addLayout(size_row)
        self.brush_slider = QSlider(Qt.Horizontal)
        self.brush_slider.setRange(4, 300)
        self.brush_slider.setValue(48)
        self.brush_slider.setAccessibleName("Brush size")
        sec.body.addWidget(self.brush_slider)
        self.protect_face = QCheckBox("Protect detected face from edits")
        self.protect_face.setChecked(True)
        sec.body.addWidget(self.protect_face)
        self.protect_hair = QCheckBox("Keep hair unchanged")
        self.protect_hair.setChecked(True)
        self.protect_hair.setToolTip("Hair is part of how you look; it stays exactly as it is unless you untick this")
        self.protect_hair.hide()
        sec.body.addWidget(self.protect_hair)
        sec.body.addWidget(label("Edge blend", "muted"))
        self.softness = Segmented([(k, v[0]) for k, v in SOFTNESS_PRESETS.items()], "medium")
        self.softness.setToolTip("How softly the generated area blends into the untouched photo")
        sec.body.addWidget(self.softness)
        self.region_section = sec
        self.content.addWidget(sec)

    def _build_prompt(self):
        sec = Section("3", "Describe the change")
        self.prompt = QPlainTextEdit()
        self.prompt.setPlaceholderText("e.g. a tailored navy blazer over a white shirt")
        self.prompt.setFixedHeight(92)
        self.prompt.setTabChangesFocus(True)
        self.prompt.setAccessibleName("Edit prompt")
        sec.body.addWidget(self.prompt)
        self.face_note = label("This app is made for clothing and backgrounds. Asking to change the face, skin, "
                               "eyes or lips makes the photo look less like you, and protected face areas are "
                               "kept as they are.", "warn", wrap=True)
        self.face_note.hide()
        sec.body.addWidget(self.face_note)
        row = QHBoxLayout()
        row.addWidget(label("Describe the change, not the person’s identity.", "caption"))
        row.addStretch(1)
        self.prompt_count = label(f"0/{PROMPT_LIMIT}", "caption")
        row.addWidget(self.prompt_count)
        sec.body.addLayout(row)
        sec.body.addWidget(label("Ideas", "caption"))
        chips = QWidget()
        self.chip_layout = FlowLayout(chips, spacing=6)
        self.chips = []
        for text, prompt in IDEAS:
            b = button(text, "chip")
            b.setToolTip(prompt)
            b.setProperty("prompt", prompt)
            self.chip_layout.addWidget(b)
            self.chips.append(b)
        sec.body.addWidget(chips)
        self.prompt_section = sec
        self.content.addWidget(sec)

    def _build_options(self):
        sec = Section("4", "Options")

        def row(title, widget, note=None):
            head = QHBoxLayout()
            head.addWidget(label(title, "muted"))
            head.addStretch(1)
            if note is not None:
                head.addWidget(note)
            sec.body.addLayout(head)
            sec.body.addWidget(widget)

        self.quality = Segmented([(k, v[0]) for k, v in QUALITY_PRESETS.items()], "balanced")
        self.quality_note = label("30 steps", "caption")
        row("Quality", self.quality, self.quality_note)
        self.strength = Segmented([(k, v[0]) for k, v in STRENGTH_PRESETS.items()], "replace")
        self.strength.setToolTip("How strongly the masked area may change")
        row("Amount of change", self.strength)
        self.count = Segmented([(str(i), str(i)) for i in range(1, 5)], "1")
        row("Results per run", self.count, label("each adds to the wait", "caption"))

        self.adv_toggle = QToolButton()
        self.adv_toggle.setText("Advanced")
        self.adv_toggle.setCheckable(True)
        self.adv_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.adv_toggle.setCursor(Qt.PointingHandCursor)
        set_icon(self.adv_toggle, "chevron_right", "text_muted", 14, checked_role="text_muted")
        self.adv_toggle.toggled.connect(self._toggle_advanced)
        sec.body.addWidget(self.adv_toggle)
        self.advanced = QWidget()
        adv = QVBoxLayout(self.advanced)
        adv.setContentsMargins(0, 0, 0, 0)
        adv.setSpacing(8)
        self.photo_boost = QCheckBox("Photo-realism boost")
        self.photo_boost.setToolTip("Adds photo-quality keywords to your description so results look like a "
                                    "real photograph rather than a painting")
        self.photo_boost.setChecked(True)
        adv.addWidget(self.photo_boost)
        adv.addWidget(label("Avoid (negative prompt)", "muted"))
        self.negative = QLineEdit()
        self.negative.setAccessibleName("Negative prompt")
        adv.addWidget(self.negative)
        g = QHBoxLayout()
        g.addWidget(label("Prompt guidance", "muted"))
        g.addStretch(1)
        self.guidance_value = label("7.5", "value")
        g.addWidget(self.guidance_value)
        adv.addLayout(g)
        self.guidance = QSlider(Qt.Horizontal)
        self.guidance.setRange(10, 150)
        self.guidance.setValue(75)
        self.guidance.setAccessibleName("Prompt guidance scale")
        self.guidance.valueChanged.connect(lambda v: self.guidance_value.setText(f"{v / 10:.1f}"))
        adv.addWidget(self.guidance)
        s = QHBoxLayout()
        self.fixed_seed = QCheckBox("Fixed seed")
        self.seed = QSpinBox()
        self.seed.setRange(0, 2_147_483_647)
        self.seed.setValue(1234)
        self.seed.setEnabled(False)
        self.seed.setAccessibleName("Seed")
        self.fixed_seed.toggled.connect(self.seed.setEnabled)
        s.addWidget(self.fixed_seed)
        s.addStretch(1)
        s.addWidget(self.seed)
        adv.addLayout(s)
        self.advanced.hide()
        sec.body.addWidget(self.advanced)
        self.options_section = sec
        self.content.addWidget(sec)

    def _toggle_advanced(self, on):
        self.advanced.setVisible(on)
        set_icon(self.adv_toggle, "chevron_down" if on else "chevron_right", "text_muted", 14)

    def _build_footer(self, outer):
        foot = QVBoxLayout()
        foot.setContentsMargins(20, 14, 20, 16)
        foot.setSpacing(10)
        # Error card
        self.error = QFrame()
        self.error.setProperty("role", "callout-danger")
        el = QVBoxLayout(self.error)
        el.setContentsMargins(14, 12, 14, 12)
        el.setSpacing(6)
        self.error_title = label("", "h3")
        self.error_msg = label("", wrap=True)
        self.error_hint = label("", wrap=True)
        er = QHBoxLayout()
        self.error_retry = button("Try again", size="sm", icon="refresh", icon_role="text")
        self.error_settings = button("Open Settings", size="sm")
        self.error_dismiss = button("Dismiss", "ghost", size="sm")
        er.addWidget(self.error_retry)
        er.addWidget(self.error_settings)
        er.addStretch(1)
        er.addWidget(self.error_dismiss)
        for w in (self.error_title, self.error_msg, self.error_hint):
            el.addWidget(w)
        el.addLayout(er)
        self.error.hide()
        self.error_dismiss.clicked.connect(self.error.hide)
        foot.addWidget(self.error)

        # Progress card
        self.progress = QFrame()
        self.progress.setProperty("role", "card-flat")
        pl = QVBoxLayout(self.progress)
        pl.setContentsMargins(16, 14, 16, 14)
        pl.setSpacing(8)
        top = QHBoxLayout()
        self.spinner = Spinner(16)
        top.addWidget(self.spinner)
        top.addWidget(label("Generating locally", "h3"))
        top.addStretch(1)
        self.elapsed = label("0 s", "caption")
        top.addWidget(self.elapsed)
        pl.addLayout(top)
        steps_row = QHBoxLayout()
        self.step_big = label("–", "stat")
        self.step_total = label("", "stat-sub")
        steps_row.addWidget(self.step_big, 0, Qt.AlignBottom)
        steps_row.addWidget(self.step_total, 0, Qt.AlignBottom)
        steps_row.addStretch(1)
        self.result_of = label("", "caption")
        steps_row.addWidget(self.result_of, 0, Qt.AlignBottom)
        pl.addLayout(steps_row)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(8)
        pl.addWidget(self.bar)
        self.phase_labels = {}
        phases = QHBoxLayout()
        for key, text in (("load", "Load model"), ("denoise", "Denoise"), ("blend", "Blend")):
            lab = QLabel(text)
            lab.setProperty("role", "caption")
            self.phase_labels[key] = lab
            phases.addWidget(lab)
            if key != "blend":
                phases.addStretch(1)
        pl.addLayout(phases)
        self.phase_note = label("", "caption", wrap=True)
        pl.addWidget(self.phase_note)
        self.cancel_btn = button("Cancel generation", "danger-outline", "stop")
        self.cancel_btn.setToolTip("Cancel (⌘.)")
        self.cancel_btn.clicked.connect(self.cancelRequested.emit)
        pl.addWidget(self.cancel_btn)
        self.progress.hide()
        foot.addWidget(self.progress)

        self.privacy_note = Callout("Photo, mask and prompt stay on this computer.", "mint", "lock")
        foot.addWidget(self.privacy_note)
        self.generate_btn = button("Generate locally", "primary", "sparkles", size="lg")
        self.generate_btn.setToolTip("Generate locally (⌘↩)")
        self.generate_btn.clicked.connect(self.generateRequested.emit)
        foot.addWidget(self.generate_btn)
        self.reason = label("", "caption", wrap=True)
        self.reason.setAlignment(Qt.AlignCenter)
        foot.addWidget(self.reason)
        outer.addLayout(foot)

    # ------------------------------------------------------------------ helpers
    def set_phase(self, phase: str):
        t = T()
        order = ["load", "denoise", "blend"]
        idx = order.index(phase) if phase in order else -1
        for i, key in enumerate(order):
            lab = self.phase_labels[key]
            base = {"load": "Load model", "denoise": "Denoise", "blend": "Blend"}[key]
            if i < idx:
                lab.setText("✓ " + base)
                lab.setStyleSheet(f"color: {t.c('mint_text')}; font-weight: 700;")
            elif i == idx:
                lab.setText("● " + base)
                lab.setStyleSheet(f"color: {t.c('primary_text')}; font-weight: 800;")
            else:
                lab.setText(base)
                lab.setStyleSheet(f"color: {t.c('text_subtle')};")

    def set_mask_status(self, coverage: float, has_frame_mask: bool):
        if coverage <= 0:
            self.mask_pill.set("No mask", "neutral", None)
        else:
            pct = max(1, round(coverage * 100)) if coverage >= 0.005 else "<1"
            self.mask_pill.set(f"Mask {pct}%", "violet", "brush")

    def show_error(self, title: str, message: str, hint: str, settings_button: bool):
        self.error_title.setText(title)
        self.error_msg.setText(message)
        self.error_hint.setText(hint)
        self.error_settings.setVisible(settings_button)
        self.error.show()
