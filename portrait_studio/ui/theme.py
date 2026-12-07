"""Design tokens, light/dark themes and the application stylesheet."""

from __future__ import annotations

import atexit
import shutil
import subprocess
import sys
import tempfile
import weakref
from pathlib import Path
from string import Template

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QPalette

from . import icons

LIGHT = dict(
    window="#F4F6F8", surface="#FFFFFF", surface_alt="#F0F3F6", sunken="#E9EEF2", input="#FFFFFF",
    border="#DDE3E9", border_strong="#C5CFD8",
    text="#192E40", text_muted="#4F6275", text_subtle="#5E7183", text_disabled="#9AA8B5",
    rail="#142B3F", rail_text="#A7B9C9", rail_hover="#1C3A52", rail_active="#24506A", rail_accent="#4CC3B9",
    primary="#167781", primary_hover="#126670", primary_pressed="#0E5560", on_primary="#FFFFFF",
    primary_disabled="#A9C7CB", primary_soft="#E2F1F2", primary_text="#11666F",
    mint="#E3F5EF", mint_text="#145F4C", mint_border="#C2E6D9",
    violet="#8659BE", violet_soft="#F0E8FA", violet_text="#62399C",
    warn="#B5651D", warn_soft="#FCF0E3", warn_text="#86460E",
    danger="#AB4552", danger_hover="#953A46", danger_soft="#FAE9EB", danger_text="#952F3C",
    canvas="#E3E8ED", focus="#2E9AA6", selection="#167781",
)

DARK = dict(
    window="#12171C", surface="#1A2128", surface_alt="#212A33", sunken="#161C22", input="#151B21",
    border="#2A343E", border_strong="#3B4754",
    text="#E5ECF2", text_muted="#AAB7C3", text_subtle="#8D9CAB", text_disabled="#58656F",
    rail="#0C161F", rail_text="#93A6B8", rail_hover="#162839", rail_active="#1D3A4F", rail_accent="#4CC3B9",
    primary="#1A7F89", primary_hover="#166F78", primary_pressed="#135F67", on_primary="#FFFFFF",
    primary_disabled="#25454A", primary_soft="#16393F", primary_text="#73D0D6",
    mint="#163830", mint_text="#8BDDC6", mint_border="#245247",
    violet="#A47FDB", violet_soft="#2C2340", violet_text="#CDB2F5",
    warn="#D98A3D", warn_soft="#3A2A18", warn_text="#F2B77A",
    danger="#B9505E", danger_hover="#A3444F", danger_soft="#3B1F25", danger_text="#F2A3AC",
    canvas="#0E1216", focus="#4FB8C2", selection="#1A7F89",
)

MASK_COLOR = {"light": (134, 89, 190), "dark": (164, 127, 219)}

QSS = Template(r"""
* { font-size: 13px; }
QWidget { color: $text; }
QMainWindow, #AppRoot, QDialog#Plain { background: $window; }
QToolTip { background: $surface; color: $text; border: 1px solid $border_strong; padding: 6px 8px;
           border-radius: 6px; }

/* ---------- navigation rail ---------- */
#Rail { background: $rail; }
#Rail QToolButton { color: $rail_text; background: transparent; border: none; border-radius: 12px;
                    padding: 9px 2px 8px 2px; font-size: 11px; font-weight: 600; }
#Rail QToolButton:hover { background: $rail_hover; color: #FFFFFF; }
#Rail QToolButton:checked { background: $rail_active; color: #FFFFFF; }
#Rail QToolButton:focus { border: 2px solid $rail_accent; }
#RailLogo { background: transparent; }

/* ---------- top bar ---------- */
#TopBar { background: $surface; border-bottom: 1px solid $border; }
QLabel[role="crumb"] { color: $text_muted; font-size: 14px; }
QLabel[role="crumb-sep"] { color: $text_disabled; font-size: 14px; }
QLabel[role="crumb-current"] { color: $text; font-size: 14px; font-weight: 700; }

/* ---------- typography ---------- */
QLabel[role="eyebrow"] { color: $primary_text; font-size: 11px; font-weight: 800; letter-spacing: 1.6px; }
QLabel[role="display"] { font-size: 34px; font-weight: 800; letter-spacing: -0.8px; }
QLabel[role="title"] { font-size: 24px; font-weight: 800; letter-spacing: -0.4px; }
QLabel[role="h2"] { font-size: 17px; font-weight: 700; }
QLabel[role="h3"] { font-size: 14px; font-weight: 700; }
QLabel[role="body"] { font-size: 14px; color: $text_muted; }
QLabel[role="muted"] { color: $text_muted; }
QLabel[role="caption"] { color: $text_subtle; font-size: 12px; }
QLabel[role="mono"] { font-family: "Menlo", "SF Mono", "DejaVu Sans Mono", monospace; font-size: 12px;
                      color: $text_muted; }
QLabel[role="value"] { font-weight: 700; }
QLabel[role="danger"] { color: $danger_text; }
QLabel[role="warn"] { color: $warn_text; }
QLabel[role="ok"] { color: $mint_text; font-weight: 600; }
QLabel[role="stat"] { font-size: 30px; font-weight: 800; }
QLabel[role="stat-sub"] { font-size: 18px; color: $text_subtle; font-weight: 700; }
QLabel:disabled { color: $text_disabled; }

/* ---------- surfaces ---------- */
QFrame[role="card"] { background: $surface; border: 1px solid $border; border-radius: 14px; }
QFrame[role="card-flat"] { background: $surface_alt; border: none; border-radius: 12px; }
QFrame[role="panel"] { background: $surface; border-left: 1px solid $border; }
QFrame[role="strip"] { background: $surface; border-top: 1px solid $border; }
QFrame[role="toolbar"] { background: $surface; border-bottom: 1px solid $border; }
QFrame[role="infobar"] { background: transparent; }
QFrame[role="divider"] { background: $border; border: none; max-height: 1px; min-height: 1px; }
QFrame[role="vdivider"] { background: $border; border: none; max-width: 1px; min-width: 1px; }
QFrame[role="callout"] { background: $mint; border: 1px solid $mint_border; border-radius: 10px; }
QFrame[role="callout"] QLabel { color: $mint_text; }
QFrame[role="callout-neutral"] { background: $surface_alt; border: 1px solid $border; border-radius: 10px; }
QFrame[role="callout-warn"] { background: $warn_soft; border: 1px solid $warn_soft; border-radius: 10px; }
QFrame[role="callout-warn"] QLabel { color: $warn_text; }
QFrame[role="callout-danger"] { background: $danger_soft; border: 1px solid $danger_soft; border-radius: 10px; }
QFrame[role="callout-danger"] QLabel { color: $danger_text; }
QFrame[role="dropzone"] { background: $surface_alt; border: 2px dashed $border_strong; border-radius: 14px; }
QFrame[role="dropzone"][hover="true"] { background: $primary_soft; border: 2px dashed $primary; }
QFrame[role="dialog"] { background: $surface; border: 1px solid $border; border-radius: 18px; }
QFrame[role="row"] { background: transparent; border: none; border-bottom: 1px solid $border; }
QFrame[role="tile"] { background: $surface; border: 1px solid $border; border-radius: 12px; }
QFrame[role="tile"][selected="true"] { background: $primary_soft; border: 2px solid $primary; }
QFrame[role="tile"]:hover { border-color: $border_strong; }
QFrame[role="tile"][selected="true"]:hover { border-color: $primary; }
QFrame[role="iconbox"] { background: $primary_soft; border: none; border-radius: 14px; }
QFrame[role="numbadge"] { background: $primary_soft; border-radius: 15px; }
QFrame[role="numbadge"] QLabel { color: $primary_text; font-weight: 800; }

/* ---------- pills ---------- */
QFrame[pill] { border-radius: 12px; }
QFrame[pill="mint"] { background: $mint; border: 1px solid $mint_border; }
QFrame[pill="mint"] QLabel { color: $mint_text; }
QFrame[pill="neutral"] { background: $surface_alt; border: 1px solid $border; }
QFrame[pill="neutral"] QLabel { color: $text_muted; }
QFrame[pill="violet"] { background: $violet_soft; border: 1px solid $violet_soft; }
QFrame[pill="violet"] QLabel { color: $violet_text; }
QFrame[pill="warn"] { background: $warn_soft; border: 1px solid $warn_soft; }
QFrame[pill="warn"] QLabel { color: $warn_text; }
QFrame[pill="danger"] { background: $danger_soft; border: 1px solid $danger_soft; }
QFrame[pill="danger"] QLabel { color: $danger_text; }
QFrame[pill="primary"] { background: $primary_soft; border: 1px solid $primary_soft; }
QFrame[pill="primary"] QLabel { color: $primary_text; }
QFrame[pill] QLabel { font-size: 11px; font-weight: 800; letter-spacing: 0.6px; background: transparent; }
QPushButton[pill] { border-radius: 12px; padding: 4px 11px; font-size: 11px; font-weight: 800; letter-spacing: 0.6px; }
QPushButton[pill="mint"] { background: $mint; color: $mint_text; border: 1px solid $mint_border; }
QPushButton[pill="warn"] { background: $warn_soft; color: $warn_text; border: 1px solid $warn_soft; }
QPushButton[pill="danger"] { background: $danger_soft; color: $danger_text; border: 1px solid $danger_soft; }
QPushButton[pill="neutral"] { background: $surface_alt; color: $text_muted; border: 1px solid $border; }
QPushButton[pill="primary"] { background: $primary_soft; color: $primary_text; border: 1px solid $primary_soft; }
QPushButton[pill]:hover { border-color: $border_strong; }
QPushButton[pill]:focus { border: 2px solid $focus; }

/* ---------- buttons ---------- */
QPushButton { background: $surface; color: $text; border: 1px solid $border_strong; border-radius: 8px;
              padding: 7px 14px; font-weight: 600; }
QPushButton:hover { background: $surface_alt; }
QPushButton:pressed { background: $sunken; }
QPushButton:disabled { color: $text_disabled; background: $surface_alt; border-color: $border; }
QPushButton:focus { border: 2px solid $focus; padding: 6px 13px; }
QPushButton[variant="primary"] { background: $primary; color: $on_primary; border: 1px solid $primary; }
QPushButton[variant="primary"]:hover { background: $primary_hover; border-color: $primary_hover; }
QPushButton[variant="primary"]:pressed { background: $primary_pressed; }
QPushButton[variant="primary"]:disabled { background: $primary_disabled; color: $on_primary;
                                         border-color: $primary_disabled; }
QPushButton[variant="primary"]:focus { border: 2px solid $focus; }
QPushButton[variant="danger"] { background: $danger; color: #FFFFFF; border: 1px solid $danger; }
QPushButton[variant="danger"]:hover { background: $danger_hover; }
QPushButton[variant="danger-outline"] { background: $surface; color: $danger_text; border: 1px solid $danger; }
QPushButton[variant="danger-outline"]:hover { background: $danger_soft; }
QPushButton[variant="ghost"] { background: transparent; border: 1px solid transparent; color: $text_muted; }
QPushButton[variant="ghost"]:hover { background: $surface_alt; color: $text; }
QPushButton[variant="link"] { background: transparent; border: none; color: $primary_text; padding: 2px 0px;
                              font-weight: 700; text-align: left; }
QPushButton[variant="link"]:hover { text-decoration: underline; }
QPushButton[variant="chip"] { background: $surface_alt; border: 1px solid $border; border-radius: 13px;
                              padding: 4px 11px; font-size: 12px; font-weight: 600; color: $text_muted; }
QPushButton[variant="chip"]:hover { background: $primary_soft; color: $primary_text; border-color: $primary_soft; }
QPushButton[variant="chip"]:checked { background: $primary_soft; color: $primary_text; border-color: $primary; }
QPushButton[size="lg"] { padding: 11px 18px; font-size: 15px; border-radius: 11px; }
QPushButton[size="lg"]:focus { padding: 10px 17px; }
QPushButton[size="sm"] { padding: 4px 10px; font-size: 12px; border-radius: 7px; }

QToolButton { background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 5px 9px;
              color: $text_muted; font-weight: 600; }
QToolButton:hover { background: $surface_alt; color: $text; }
QToolButton:checked { background: $primary_soft; color: $primary_text; }
QToolButton:disabled { color: $text_disabled; }
QToolButton:focus { border: 2px solid $focus; }
QToolButton::menu-indicator { image: none; width: 0px; }
QFrame[role="segmented"] { background: $sunken; border-radius: 10px; }
QFrame[role="segmented"] QToolButton { border-radius: 8px; padding: 5px 8px; color: $text_muted; }
QFrame[role="segmented"] QToolButton:checked { background: $surface; color: $text; border: 1px solid $border; }

/* ---------- inputs ---------- */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: $input; border: 1px solid $border_strong; border-radius: 8px; padding: 6px 8px;
    selection-background-color: $selection; selection-color: #FFFFFF; }
QPlainTextEdit, QTextEdit { padding: 8px 10px; font-size: 14px; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 2px solid $focus; }
QLineEdit:disabled, QPlainTextEdit:disabled, QComboBox:disabled, QSpinBox:disabled {
    color: $text_disabled; background: $surface_alt; }
QComboBox { padding-right: 26px; min-height: 18px; }
QComboBox::drop-down { border: none; width: 24px; subcontrol-origin: padding; subcontrol-position: center right; }
QComboBox::down-arrow { image: url("$chevron"); width: 12px; height: 12px; }
QComboBox QAbstractItemView { background: $surface; border: 1px solid $border_strong; border-radius: 8px;
                              selection-background-color: $primary_soft; selection-color: $text; padding: 4px; }
QSpinBox::up-button, QSpinBox::down-button { width: 0px; border: none; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: 18px; height: 18px; border-radius: 5px; border: 1px solid $border_strong;
                       background: $input; }
QCheckBox::indicator:checked { background: $primary; border-color: $primary; image: url("$check"); }
QCheckBox::indicator:disabled { background: $surface_alt; border-color: $border; }
QCheckBox:focus { color: $primary_text; }
QRadioButton { spacing: 8px; }
QRadioButton::indicator { width: 16px; height: 16px; border-radius: 9px; border: 1px solid $border_strong;
                          background: $input; }
QRadioButton::indicator:checked { border: 5px solid $primary; background: #FFFFFF; }

QSlider { background: transparent; border: none; min-height: 24px; }
QSlider::groove:horizontal { height: 6px; background: $sunken; border-radius: 3px; border: none; }
QSlider::sub-page:horizontal { background: $primary; border-radius: 3px; }
QSlider::handle:horizontal { width: 18px; height: 18px; margin: -7px 0; border-radius: 9px;
                             background: #FFFFFF; border: 1px solid $border_strong; }
QSlider::handle:horizontal:hover { border-color: $primary; }
QSlider::handle:horizontal:focus { border: 2px solid $focus; }
QSlider::sub-page:horizontal:disabled { background: $text_disabled; }

QProgressBar { background: $sunken; border: none; border-radius: 4px; height: 8px; max-height: 8px; }
QProgressBar::chunk { border-radius: 4px; background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                      stop:0 $primary, stop:1 #45B7A8); }

/* ---------- lists, tables, menus ---------- */
QTableWidget, QTreeWidget, QListWidget { background: $surface; border: 1px solid $border; border-radius: 10px;
    gridline-color: $border; selection-background-color: $primary_soft; selection-color: $text;
    alternate-background-color: $surface_alt; }
QHeaderView::section { background: $surface_alt; color: $text_subtle; border: none; border-bottom: 1px solid $border;
    padding: 8px 10px; font-size: 11px; font-weight: 800; letter-spacing: 0.8px; }
QTableWidget::item { padding: 6px 8px; border: none; }
QMenu { background: $surface; border: 1px solid $border_strong; border-radius: 10px; padding: 6px; }
QMenu::item { padding: 7px 22px 7px 12px; border-radius: 6px; color: $text; }
QMenu::item:selected { background: $primary_soft; color: $text; }
QMenu::item:disabled { color: $text_disabled; }
QMenu::separator { height: 1px; background: $border; margin: 5px 8px; }
QMenuBar { background: $surface; }
QMenuBar::item:selected { background: $primary_soft; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: transparent; color: $text_muted; padding: 8px 14px; border: none;
               border-bottom: 2px solid transparent; font-weight: 700; }
QTabBar::tab:selected { color: $primary_text; border-bottom: 2px solid $primary; }
QTabBar::tab:hover { color: $text; }

QScrollArea { background: transparent; border: none; }
QScrollArea > QWidget > QWidget { background: transparent; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: $border_strong; border-radius: 3px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: $text_disabled; }
QScrollBar:horizontal { background: transparent; height: 10px; margin: 2px; }
QScrollBar::handle:horizontal { background: $border_strong; border-radius: 3px; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0px; height: 0px; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

#Toast { background: $text; border-radius: 12px; }
#Toast QLabel { color: $window; font-weight: 600; }
#Toast QPushButton { background: transparent; color: $rail_accent; border: none; font-weight: 800; padding: 4px 8px; }
""")


def _system_reduce_motion() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        res = subprocess.run(["defaults", "read", "com.apple.universalaccess", "reduceMotion"],
                             capture_output=True, text=True, timeout=3)
        return res.stdout.strip() == "1"
    except (OSError, subprocess.SubprocessError):
        return False


class ThemeManager(QObject):
    changed = Signal()
    _instance: "ThemeManager | None" = None

    def __init__(self, app):
        super().__init__(app)
        ThemeManager._instance = self
        self.app = app
        self.mode = "system"
        self.dark = False
        self.tokens = dict(LIGHT)
        self.reduce_motion_pref = "system"
        self._system_reduce = _system_reduce_motion()
        self._bindings: list[tuple[weakref.ref, object]] = []
        self._assets = Path(tempfile.mkdtemp(prefix="lps-ui-"))
        atexit.register(shutil.rmtree, self._assets, True)
        hints = app.styleHints()
        if hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(lambda *_: self.mode == "system" and self.apply())

    @classmethod
    def get(cls) -> "ThemeManager":
        return cls._instance

    @property
    def reduce_motion(self) -> bool:
        if self.reduce_motion_pref == "on":
            return True
        if self.reduce_motion_pref == "off":
            return False
        return self._system_reduce

    def _system_is_dark(self) -> bool:
        hints = self.app.styleHints()
        if hasattr(hints, "colorScheme"):
            return hints.colorScheme() == Qt.ColorScheme.Dark
        return self.app.palette().color(QPalette.Window).lightness() < 128

    def _asset(self, name: str, color: str, size: int = 14) -> str:
        path = self._assets / f"{name}-{color.strip('#')}.png"
        if not path.exists():
            icons.pixmap(name, color, size, stroke=3 if name == "check" else 2.4).save(str(path))
        return path.as_posix()

    def apply(self, mode: str | None = None) -> None:
        if mode is not None:
            self.mode = mode
        self.dark = self.mode == "dark" or (self.mode == "system" and self._system_is_dark())
        self.tokens = dict(DARK if self.dark else LIGHT)
        t = self.tokens
        qss = QSS.substitute(t, chevron=self._asset("chevron_down", t["text_muted"]),
                             check=self._asset("check", "#FFFFFF"))
        pal = QPalette()
        pal.setColor(QPalette.Window, QColor(t["window"]))
        pal.setColor(QPalette.WindowText, QColor(t["text"]))
        pal.setColor(QPalette.Base, QColor(t["input"]))
        pal.setColor(QPalette.AlternateBase, QColor(t["surface_alt"]))
        pal.setColor(QPalette.Text, QColor(t["text"]))
        pal.setColor(QPalette.Button, QColor(t["surface"]))
        pal.setColor(QPalette.ButtonText, QColor(t["text"]))
        pal.setColor(QPalette.Highlight, QColor(t["selection"]))
        pal.setColor(QPalette.HighlightedText, QColor("#FFFFFF"))
        pal.setColor(QPalette.ToolTipBase, QColor(t["surface"]))
        pal.setColor(QPalette.ToolTipText, QColor(t["text"]))
        pal.setColor(QPalette.PlaceholderText, QColor(t["text_subtle"]))
        pal.setColor(QPalette.Link, QColor(t["primary_text"]))
        pal.setColor(QPalette.Disabled, QPalette.Text, QColor(t["text_disabled"]))
        pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor(t["text_disabled"]))
        pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(t["text_disabled"]))
        self.app.setPalette(pal)
        self.app.setStyleSheet(qss)
        alive = []
        for ref, fn in self._bindings:
            widget = ref()
            if widget is None:
                continue
            try:
                fn()
                alive.append((ref, fn))
            except RuntimeError:  # underlying C++ object deleted
                pass
        self._bindings = alive
        self.changed.emit()

    def bind(self, widget, fn) -> None:
        """Run ``fn`` now and again whenever the theme changes, while ``widget`` lives."""
        self._bindings.append((weakref.ref(widget), fn))
        fn()

    def c(self, role: str) -> str:
        return self.tokens[role]

    def qc(self, role: str, alpha: int | None = None) -> QColor:
        col = QColor(self.tokens[role])
        if alpha is not None:
            col.setAlpha(alpha)
        return col

    @property
    def mask_rgb(self) -> tuple[int, int, int]:
        return MASK_COLOR["dark" if self.dark else "light"]


def T() -> ThemeManager:
    return ThemeManager.get()


def repolish(widget) -> None:
    """Re-evaluate the stylesheet after a dynamic property change."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_icon(button, name: str, role: str = "text_muted", size: int = 18, checked_role: str | None = None,
             disabled_role: str = "text_disabled") -> None:
    """Give ``button`` a theme-aware icon."""
    def apply():
        t = T()
        button.setIcon(icons.icon(name, t.c(role), size,
                                  checked=t.c(checked_role) if checked_role else None,
                                  disabled=t.c(disabled_role)))
    T().bind(button, apply)


def contrast_ratio(fg: str, bg: str) -> float:
    def lum(hex_color: str) -> float:
        c = QColor(hex_color)
        vals = []
        for v in (c.redF(), c.greenF(), c.blueF()):
            vals.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
        return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]

    a, b = lum(fg), lum(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)
