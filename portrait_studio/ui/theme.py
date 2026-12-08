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

# A quiet, neutral interface: grey surfaces with a hint of warmth, one calm blue accent for actions and
# selection, and color for status only where it carries meaning.
LIGHT = dict(
    window="#F6F6F5", surface="#FFFFFF", surface_alt="#F3F3F2", sunken="#EBEBE9", input="#FFFFFF",
    border="#E4E4E1", border_strong="#D0D0CC",
    text="#1D1D1F", text_muted="#55555A", text_subtle="#6E6E73", text_disabled="#AEAEB2",
    rail="#EFEFED", rail_text="#55555A", rail_hover="#E6E6E3", rail_active="#DDDDD9", rail_accent="#2F64D6",
    primary="#2F64D6", primary_hover="#2856BC", primary_pressed="#224AA3", on_primary="#FFFFFF",
    primary_disabled="#B9C9EC", primary_soft="#EAF0FC", primary_text="#2453BA",
    mint="#EEF6F1", mint_text="#2D6A45", mint_border="#D6E9DD",
    violet="#7B5CC4", violet_soft="#F1ECFA", violet_text="#5E3FA6",
    warn="#B8741A", warn_soft="#FBF3E6", warn_text="#8A520D",
    danger="#C2413A", danger_hover="#A93832", danger_soft="#FBECEB", danger_text="#A3322B",
    canvas="#E8E8E6", focus="#2F64D6", selection="#2F64D6",
)

DARK = dict(
    window="#1C1C1E", surface="#242426", surface_alt="#2C2C2E", sunken="#19191B", input="#1F1F21",
    border="#333336", border_strong="#48484C",
    text="#ECECEE", text_muted="#B0B0B5", text_subtle="#8E8E93", text_disabled="#5A5A5E",
    rail="#202022", rail_text="#B0B0B5", rail_hover="#2C2C2E", rail_active="#38383B", rail_accent="#5B95F5",
    primary="#3F7BE6", primary_hover="#356DD3", primary_pressed="#2D60BD", on_primary="#FFFFFF",
    primary_disabled="#2C3B55", primary_soft="#1F2B40", primary_text="#8EB6FA",
    mint="#1E3328", mint_text="#86CFA0", mint_border="#2A4636",
    violet="#A68BE8", violet_soft="#2D2640", violet_text="#C8B5F5",
    warn="#D9963F", warn_soft="#3A2D1A", warn_text="#F0C07E",
    danger="#E0675E", danger_hover="#CC5A52", danger_soft="#3D2220", danger_text="#F4A59E",
    canvas="#141415", focus="#5B95F5", selection="#3F7BE6",
)

MASK_COLOR = {"light": (123, 92, 196), "dark": (166, 139, 232)}

QSS = Template(r"""
* { font-size: 13px; }
QWidget { color: $text; }
QMainWindow, #AppRoot, QDialog#Plain { background: $window; }
QToolTip { background: $surface; color: $text; border: 1px solid $border_strong; padding: 5px 8px;
           border-radius: 5px; }

/* ---------- navigation rail ---------- */
#Rail { background: $rail; border-right: 1px solid $border; }
#Rail QToolButton { color: $rail_text; background: transparent; border: none; border-radius: 8px;
                    padding: 8px 2px 7px 2px; font-size: 11px; font-weight: 500; }
#Rail QToolButton:hover { background: $rail_hover; color: $text; }
#Rail QToolButton:checked { background: $rail_active; color: $text; font-weight: 600; }
#Rail QToolButton:focus { border: 2px solid $focus; }
#RailLogo { background: transparent; }

/* ---------- top bar ---------- */
#TopBar { background: $window; border-bottom: 1px solid $border; }
QLabel[role="crumb"] { color: $text_muted; font-size: 13px; }
QLabel[role="crumb-sep"] { color: $text_disabled; font-size: 13px; }
QLabel[role="crumb-current"] { color: $text; font-size: 14px; font-weight: 600; }

/* ---------- typography ---------- */
QLabel[role="eyebrow"] { color: $text_subtle; font-size: 12px; font-weight: 500; }
QLabel[role="display"] { font-size: 26px; font-weight: 700; }
QLabel[role="title"] { font-size: 20px; font-weight: 700; }
QLabel[role="h2"] { font-size: 15px; font-weight: 600; }
QLabel[role="h3"] { font-size: 13px; font-weight: 600; }
QLabel[role="section"] { font-size: 13px; font-weight: 600; color: $text; }
QLabel[role="body"] { font-size: 13px; color: $text_muted; }
QLabel[role="muted"] { color: $text_muted; }
QLabel[role="caption"] { color: $text_subtle; font-size: 12px; }
QLabel[role="mono"] { font-family: "Menlo", "SF Mono", "DejaVu Sans Mono", monospace; font-size: 12px;
                      color: $text_muted; }
QLabel[role="value"] { color: $text_muted; font-weight: 500; }
QLabel[role="danger"] { color: $danger_text; }
QLabel[role="warn"] { color: $warn_text; }
QLabel[role="ok"] { color: $mint_text; font-weight: 500; }
QLabel[role="stat"] { font-size: 22px; font-weight: 600; }
QLabel[role="stat-sub"] { font-size: 14px; color: $text_subtle; }
QLabel:disabled { color: $text_disabled; }

/* ---------- surfaces ---------- */
QFrame[role="card"] { background: $surface; border: 1px solid $border; border-radius: 10px; }
QFrame[role="card-flat"] { background: $surface_alt; border: none; border-radius: 8px; }
QFrame[role="panel"] { background: $surface; border-left: 1px solid $border; }
QFrame[role="strip"] { background: $surface; border-top: 1px solid $border; }
QFrame[role="toolbar"] { background: $surface; border-bottom: 1px solid $border; }
QFrame[role="infobar"] { background: transparent; }
QFrame[role="divider"] { background: $border; border: none; max-height: 1px; min-height: 1px; }
QFrame[role="vdivider"] { background: $border; border: none; max-width: 1px; min-width: 1px; }
QFrame[role="callout"] { background: $surface_alt; border: none; border-radius: 8px; }
QFrame[role="callout"] QLabel { color: $text_muted; }
QFrame[role="callout-neutral"] { background: $surface_alt; border: none; border-radius: 8px; }
QFrame[role="callout-warn"] { background: $warn_soft; border: none; border-radius: 8px; }
QFrame[role="callout-warn"] QLabel { color: $warn_text; }
QFrame[role="callout-danger"] { background: $danger_soft; border: none; border-radius: 8px; }
QFrame[role="callout-danger"] QLabel { color: $danger_text; }
QFrame[role="dropzone"] { background: $surface; border: 1px dashed $border_strong; border-radius: 10px; }
QFrame[role="dropzone"][hover="true"] { background: $primary_soft; border: 1px dashed $primary; }
QFrame[role="dialog"] { background: $surface; border: 1px solid $border; border-radius: 12px; }
QFrame[role="row"] { background: transparent; border: none; border-bottom: 1px solid $border; }
QFrame[role="tile"] { background: $surface; border: 1px solid $border; border-radius: 8px; }
QFrame[role="tile"][selected="true"] { background: $surface; border: 2px solid $primary; }
QFrame[role="tile"]:hover { border-color: $border_strong; }
QFrame[role="tile"][selected="true"]:hover { border-color: $primary; }
QFrame[role="iconbox"] { background: transparent; border: none; }
QFrame[role="numbadge"] { background: transparent; border: 1px solid $border_strong; border-radius: 12px; }
QFrame[role="numbadge"] QLabel { color: $text_muted; font-weight: 600; font-size: 12px; }

/* ---------- status labels (small, sentence case) ---------- */
QFrame[pill] { border-radius: 5px; }
QFrame[pill="mint"] { background: $mint; border: none; }
QFrame[pill="mint"] QLabel { color: $mint_text; }
QFrame[pill="neutral"] { background: $surface_alt; border: none; }
QFrame[pill="neutral"] QLabel { color: $text_muted; }
QFrame[pill="violet"] { background: $violet_soft; border: none; }
QFrame[pill="violet"] QLabel { color: $violet_text; }
QFrame[pill="warn"] { background: $warn_soft; border: none; }
QFrame[pill="warn"] QLabel { color: $warn_text; }
QFrame[pill="danger"] { background: $danger_soft; border: none; }
QFrame[pill="danger"] QLabel { color: $danger_text; }
QFrame[pill="primary"] { background: $primary_soft; border: none; }
QFrame[pill="primary"] QLabel { color: $primary_text; }
QFrame[pill] QLabel { font-size: 12px; font-weight: 500; background: transparent; }
QPushButton[pill] { border-radius: 6px; padding: 4px 9px; font-size: 12px; font-weight: 500; border: none; }
QPushButton[pill="mint"] { background: transparent; color: $mint_text; }
QPushButton[pill="warn"] { background: $warn_soft; color: $warn_text; }
QPushButton[pill="danger"] { background: $danger_soft; color: $danger_text; }
QPushButton[pill="neutral"] { background: transparent; color: $text_muted; }
QPushButton[pill="primary"] { background: transparent; color: $primary_text; }
QPushButton[pill]:hover { background: $surface_alt; }
QPushButton[pill]:focus { border: 2px solid $focus; }

/* ---------- buttons ---------- */
QPushButton { background: $surface; color: $text; border: 1px solid $border_strong; border-radius: 6px;
              padding: 6px 12px; font-weight: 500; }
QPushButton:hover { background: $surface_alt; }
QPushButton:pressed { background: $sunken; }
QPushButton:disabled { color: $text_disabled; background: $surface_alt; border-color: $border; }
QPushButton:focus { border: 2px solid $focus; padding: 5px 11px; }
QPushButton[variant="primary"] { background: $primary; color: $on_primary; border: 1px solid $primary;
                                 font-weight: 600; }
QPushButton[variant="primary"]:hover { background: $primary_hover; border-color: $primary_hover; }
QPushButton[variant="primary"]:pressed { background: $primary_pressed; }
QPushButton[variant="primary"]:disabled { background: $primary_disabled; color: $on_primary;
                                         border-color: $primary_disabled; }
QPushButton[variant="primary"]:focus { border: 2px solid $focus; }
QPushButton[variant="danger"] { background: $danger; color: #FFFFFF; border: 1px solid $danger; }
QPushButton[variant="danger"]:hover { background: $danger_hover; }
QPushButton[variant="danger-outline"] { background: $surface; color: $danger_text; border: 1px solid $border_strong; }
QPushButton[variant="danger-outline"]:hover { background: $danger_soft; border-color: $danger; }
QPushButton[variant="ghost"] { background: transparent; border: 1px solid transparent; color: $text_muted; }
QPushButton[variant="ghost"]:hover { background: $surface_alt; color: $text; }
QPushButton[variant="link"] { background: transparent; border: none; color: $primary_text; padding: 2px 0px;
                              font-weight: 500; text-align: left; }
QPushButton[variant="link"]:hover { text-decoration: underline; }
QPushButton[variant="chip"] { background: $surface; border: 1px solid $border_strong; border-radius: 12px;
                              padding: 4px 10px; font-size: 12px; font-weight: 500; color: $text; }
QPushButton[variant="chip"]:hover { background: $surface_alt; }
QPushButton[variant="chip"]:checked { background: $primary_soft; color: $primary_text; border-color: $primary; }
QPushButton[size="lg"] { padding: 9px 16px; font-size: 14px; border-radius: 8px; }
QPushButton[size="lg"]:focus { padding: 8px 15px; }
QPushButton[size="sm"] { padding: 4px 10px; font-size: 12px; border-radius: 6px; }

QToolButton { background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 5px 8px;
              color: $text_muted; font-weight: 500; }
QToolButton:hover { background: $surface_alt; color: $text; }
QToolButton:checked { background: $sunken; color: $text; }
QToolButton:disabled { color: $text_disabled; }
QToolButton:focus { border: 2px solid $focus; }
QToolButton::menu-indicator { image: none; width: 0px; }
QFrame[role="segmented"] { background: $sunken; border-radius: 7px; }
QFrame[role="segmented"] QToolButton { border-radius: 5px; padding: 4px 8px; color: $text_muted; }
QFrame[role="segmented"] QToolButton:checked { background: $surface; color: $text; border: 1px solid $border; }

/* ---------- inputs ---------- */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: $input; border: 1px solid $border_strong; border-radius: 6px; padding: 5px 8px;
    selection-background-color: $selection; selection-color: #FFFFFF; }
QPlainTextEdit, QTextEdit { padding: 7px 9px; font-size: 13px; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 2px solid $focus; }
QLineEdit:disabled, QPlainTextEdit:disabled, QComboBox:disabled, QSpinBox:disabled {
    color: $text_disabled; background: $surface_alt; }
QComboBox { padding-right: 26px; min-height: 18px; }
QComboBox::drop-down { border: none; width: 24px; subcontrol-origin: padding; subcontrol-position: center right; }
QComboBox::down-arrow { image: url("$chevron"); width: 12px; height: 12px; }
QComboBox QAbstractItemView { background: $surface; border: 1px solid $border_strong; border-radius: 6px;
                              selection-background-color: $primary_soft; selection-color: $text; padding: 4px; }
QSpinBox::up-button, QSpinBox::down-button { width: 0px; border: none; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px; border: 1px solid $border_strong;
                       background: $input; }
QCheckBox::indicator:checked { background: $primary; border-color: $primary; image: url("$check"); }
QCheckBox::indicator:disabled { background: $surface_alt; border-color: $border; }
QCheckBox:focus { color: $primary_text; }
QRadioButton { spacing: 8px; }
QRadioButton::indicator { width: 14px; height: 14px; border-radius: 8px; border: 1px solid $border_strong;
                          background: $input; }
QRadioButton::indicator:checked { width: 8px; height: 8px; border: 4px solid $primary; background: #FFFFFF; }

QSlider { background: transparent; border: none; min-height: 22px; }
QSlider::groove:horizontal { height: 4px; background: $sunken; border-radius: 2px; border: none; }
QSlider::sub-page:horizontal { background: $primary; border-radius: 2px; }
QSlider::handle:horizontal { width: 16px; height: 16px; margin: -6px 0; border-radius: 8px;
                             background: #FFFFFF; border: 1px solid $border_strong; }
QSlider::handle:horizontal:hover { border-color: $primary; }
QSlider::handle:horizontal:focus { border: 2px solid $focus; }
QSlider::sub-page:horizontal:disabled { background: $text_disabled; }

QProgressBar { background: $sunken; border: none; border-radius: 2px; height: 4px; max-height: 4px; }
QProgressBar::chunk { border-radius: 2px; background: $primary; }

/* ---------- lists, tables, menus ---------- */
QTableWidget, QTreeWidget, QListWidget { background: $surface; border: 1px solid $border; border-radius: 8px;
    gridline-color: $border; selection-background-color: $primary_soft; selection-color: $text;
    alternate-background-color: $surface_alt; }
QHeaderView::section { background: $surface_alt; color: $text_subtle; border: none; border-bottom: 1px solid $border;
    padding: 7px 10px; font-size: 12px; font-weight: 500; }
QTableWidget::item { padding: 6px 8px; border: none; }
QMenu { background: $surface; border: 1px solid $border_strong; border-radius: 8px; padding: 5px; }
QMenu::item { padding: 6px 22px 6px 12px; border-radius: 5px; color: $text; }
QMenu::item:selected { background: $primary; color: #FFFFFF; }
QMenu::item:disabled { color: $text_disabled; }
QMenu::separator { height: 1px; background: $border; margin: 5px 8px; }
QMenuBar { background: $window; }
QMenuBar::item:selected { background: $sunken; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: transparent; color: $text_muted; padding: 7px 12px; border: none;
               border-bottom: 2px solid transparent; font-weight: 500; }
QTabBar::tab:selected { color: $text; border-bottom: 2px solid $primary; }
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

#Toast { background: $text; border-radius: 8px; }
#Toast QLabel { color: $window; font-weight: 500; }
#Toast QPushButton { background: transparent; color: $window; border: none; font-weight: 600; padding: 4px 8px;
                     text-decoration: underline; }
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
