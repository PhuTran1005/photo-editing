"""Reusable widgets for the design system."""

from __future__ import annotations

import math

from PySide6.QtCore import (QEasingCurve, QPoint, QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer, Signal,
                            Property)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel,
                               QLayout, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from . import icons
from .theme import T, repolish, set_icon


def label(text: str = "", role: str | None = None, wrap: bool = False, selectable: bool = False) -> QLabel:
    lab = QLabel(text)
    if role:
        lab.setProperty("role", role)
    if wrap:
        lab.setWordWrap(True)
    if selectable:
        lab.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lab


def hbox(*items, spacing: int = 8, margins=(0, 0, 0, 0)) -> QHBoxLayout:
    lay = QHBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for item in items:
        _add(lay, item)
    return lay


def vbox(*items, spacing: int = 8, margins=(0, 0, 0, 0)) -> QVBoxLayout:
    lay = QVBoxLayout()
    lay.setSpacing(spacing)
    lay.setContentsMargins(*margins)
    for item in items:
        _add(lay, item)
    return lay


def _add(lay, item):
    if item is None:
        return
    if item == "stretch":
        lay.addStretch(1)
    elif isinstance(item, int):
        lay.addSpacing(item)
    elif isinstance(item, QLayout):
        lay.addLayout(item)
    else:
        lay.addWidget(item)


def frame(role: str, layout: QLayout | None = None, name: str | None = None) -> QFrame:
    f = QFrame()
    f.setProperty("role", role)
    if name:
        f.setObjectName(name)
    if layout is not None:
        f.setLayout(layout)
    return f


def divider(vertical: bool = False) -> QFrame:
    d = QFrame()
    d.setProperty("role", "vdivider" if vertical else "divider")
    return d


def button(text: str = "", variant: str | None = None, icon: str | None = None, size: str | None = None,
           icon_role: str | None = None, tooltip: str | None = None) -> QPushButton:
    b = QPushButton(text)
    if variant:
        b.setProperty("variant", variant)
    if size:
        b.setProperty("size", size)
    b.setCursor(Qt.PointingHandCursor)
    if icon:
        role = icon_role or {"primary": "on_primary", "danger": "on_primary", "danger-outline": "danger_text",
                             "link": "primary_text"}.get(variant or "", "text")
        set_icon(b, icon, role, 18 if size == "lg" else 16, disabled_role="on_primary" if variant == "primary" else
                 "text_disabled")
    if tooltip:
        b.setToolTip(tooltip)
    if not text and tooltip:
        b.setAccessibleName(tooltip)
    return b


def tool_button(icon: str, text: str = "", tooltip: str = "", checkable: bool = False,
                text_beside: bool = True) -> QToolButton:
    b = QToolButton()
    b.setText(text)
    b.setCheckable(checkable)
    b.setCursor(Qt.PointingHandCursor)
    b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if (text and text_beside) else
                         (Qt.ToolButtonTextUnderIcon if text else Qt.ToolButtonIconOnly))
    set_icon(b, icon, "text_muted", 18, checked_role="text")
    b.setIconSize(QSize(18, 18))
    if tooltip:
        b.setToolTip(tooltip)
        b.setAccessibleName(tooltip.split(" (")[0])
    set_compact(b, False)
    return b


def set_compact(b: QToolButton, compact: bool) -> None:
    """Icon-only in narrow windows; otherwise icon + text with a width that never elides the text."""
    text = b.text()
    if compact or not text:
        b.setToolButtonStyle(Qt.ToolButtonIconOnly)
        b.setMinimumWidth(34)
        return
    b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    font = QFont(b.font())
    font.setWeight(QFont.DemiBold)
    b.setMinimumWidth(QFontMetrics(font).horizontalAdvance(text) + b.iconSize().width() + 34)


class Pill(QFrame):
    """Small status label: icon + text, colored by variant; never color alone."""

    def __init__(self, text: str = "", variant: str = "neutral", icon: str | None = None, parent=None):
        super().__init__(parent)
        self._icon_name = icon
        self._variant = variant
        lay = QHBoxLayout(self)
        lay.setContentsMargins(7, 2, 8, 2)
        lay.setSpacing(5)
        self._icon = QLabel()
        self._text = QLabel(text)
        lay.addWidget(self._icon)
        lay.addWidget(self._text)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        T().bind(self, self._refresh)
        self.set(text, variant, icon)

    def _refresh(self):
        role = {"mint": "mint_text", "neutral": "text_muted", "violet": "violet_text", "warn": "warn_text",
                "danger": "danger_text", "primary": "primary_text"}.get(self._variant, "text_muted")
        if self._icon_name:
            self._icon.setPixmap(icons.pixmap(self._icon_name, T().c(role), 13, stroke=2.2))
            self._icon.show()
        else:
            self._icon.hide()

    def set(self, text: str, variant: str | None = None, icon: str | None = "__keep__"):
        self._text.setText(text)
        if variant:
            self._variant = variant
            self.setProperty("pill", variant)
        if icon != "__keep__":
            self._icon_name = icon
        self._refresh()
        repolish(self)
        for child in (self._text, self._icon):
            repolish(child)
        self.setAccessibleName(text)


class ClickablePill(QPushButton):
    def __init__(self, text: str = "", variant: str = "neutral", icon: str | None = None, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self._icon_name = icon
        self._variant = variant
        T().bind(self, self._refresh)
        self.set(text, variant, icon)

    def _refresh(self):
        role = {"mint": "mint_text", "neutral": "text_muted", "warn": "warn_text", "danger": "danger_text",
                "primary": "primary_text"}.get(self._variant, "text_muted")
        if self._icon_name:
            self.setIcon(icons.icon(self._icon_name, T().c(role), 13))
            self.setIconSize(QSize(13, 13))
        else:
            self.setIcon(icons.QIcon())

    def set(self, text: str, variant: str | None = None, icon: str | None = "__keep__"):
        self.setText(text)
        if variant:
            self._variant = variant
            self.setProperty("pill", variant)
        if icon != "__keep__":
            self._icon_name = icon
        self._refresh()
        repolish(self)
        self.setAccessibleName(text)


class Card(QFrame):
    def __init__(self, margins=(22, 20, 22, 20), spacing: int = 12, role: str = "card", parent=None):
        super().__init__(parent)
        self.setProperty("role", role)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(*margins)
        self.body.setSpacing(spacing)


class IconTitle(QWidget):
    """Icon + heading row used at the top of cards."""

    def __init__(self, icon_name: str, title: str, role: str = "h2", right: QWidget | None = None, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.icon = QLabel()
        T().bind(self.icon, lambda: self.icon.setPixmap(icons.pixmap(icon_name, T().c("text_muted"), 20)))
        self.title = label(title, role)
        lay.addWidget(self.icon)
        lay.addWidget(self.title)
        lay.addStretch(1)
        if right is not None:
            lay.addWidget(right)


class Callout(QFrame):
    def __init__(self, text: str, variant: str = "mint", icon: str | None = "lock", parent=None):
        super().__init__(parent)
        self.setProperty("role", {"mint": "callout", "neutral": "callout-neutral", "warn": "callout-warn",
                                  "danger": "callout-danger"}[variant])
        self._variant = variant
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedWidth(18)
        self.icon.setAlignment(Qt.AlignTop)
        self.text = label(text, wrap=True)
        self.text.setTextFormat(Qt.RichText)
        self.text.setOpenExternalLinks(False)
        self.text.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        lay.addWidget(self.icon, 0, Qt.AlignTop)
        lay.addWidget(self.text, 1, Qt.AlignTop)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self._icon_name = icon
        T().bind(self, self._refresh)

    def _refresh(self):
        role = {"mint": "mint_text", "neutral": "text_muted", "warn": "warn_text", "danger": "danger_text"}[
            self._variant]
        if self._icon_name:
            self.icon.setPixmap(icons.pixmap(self._icon_name, T().c(role), 17))

    def set_text(self, text: str):
        self.text.setText(text)


class ToggleSwitch(QAbstractButton):
    """An accessible on/off switch (keyboard: Space)."""

    def __init__(self, checked: bool = False, accessible_name: str = "", parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(accessible_name)
        self._pos = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.toggled.connect(self._animate)

    def sizeHint(self):
        return QSize(44, 26)

    def _get_knob(self):
        return self._pos

    def _set_knob(self, value):
        self._pos = value
        self.update()

    knob = Property(float, _get_knob, _set_knob)

    def _animate(self, checked):
        target = 1.0 if checked else 0.0
        if T().reduce_motion:
            self._set_knob(target)
            return
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(target)
        self._anim.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = T()
        r = QRectF(2, 3, 40, 20)
        on = QColor(t.c("primary"))
        off = QColor(t.c("border_strong"))
        if not self.isEnabled():
            on = QColor(t.c("primary_disabled"))
        track = QColor(
            int(off.red() + (on.red() - off.red()) * self._pos),
            int(off.green() + (on.green() - off.green()) * self._pos),
            int(off.blue() + (on.blue() - off.blue()) * self._pos))
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(r, 10, 10)
        x = r.x() + 2 + self._pos * (r.width() - 20)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(x, r.y() + 2, 16, 16))
        if self.hasFocus():
            p.setPen(QPen(QColor(t.c("focus")), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(-2, -2, 2, 2), 12, 12)
        p.end()


class Segmented(QFrame):
    """Exclusive choice rendered as a segmented control."""

    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], value: str | None = None, icons_map=None, parent=None):
        super().__init__(parent)
        self.setProperty("role", "segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QToolButton] = {}
        for key, text in options:
            b = QToolButton()
            b.setText(text)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            if icons_map and key in icons_map:
                set_icon(b, icons_map[key], "text_muted", 16, checked_role="text")
                b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            self.group.addButton(b)
            self.buttons[key] = b
            lay.addWidget(b)
            b.clicked.connect(lambda _=False, k=key: self.changed.emit(k))
        if value is not None:
            self.set_value(value)

    def set_value(self, value: str):
        if value in self.buttons:
            self.buttons[value].setChecked(True)

    def value(self) -> str | None:
        for key, b in self.buttons.items():
            if b.isChecked():
                return key
        return None


class FlowLayout(QLayout):
    """Wraps child widgets onto multiple lines (for prompt chips)."""

    def __init__(self, parent=None, spacing: int = 6):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        height = self._layout(rect, False)
        # Scroll areas size their content from size hints, not height-for-width: claim the wrapped height so the
        # rows below are pushed down instead of overlapping the last line of chips.
        owner = self.parentWidget()
        if owner is not None and owner.minimumHeight() != height:
            owner.setMinimumHeight(height)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _layout(self, rect, dry):
        x, y, line_h = rect.x(), rect.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            nx = x + hint.width() + self._spacing
            if nx - self._spacing > rect.right() + 1 and line_h > 0:
                x = rect.x()
                y += line_h + self._spacing
                nx = x + hint.width() + self._spacing
                line_h = 0
            if not dry:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = nx
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


class Spinner(QWidget):
    """Indeterminate activity indicator; static when reduced motion is on."""

    def __init__(self, size: int = 18, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)

    def showEvent(self, e):
        if not T().reduce_motion:
            self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def _tick(self):
        self._angle = (self._angle + 24) % 360
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        pen = QPen(T().qc("border_strong"), max(2, w // 8))
        p.setPen(pen)
        r = QRectF(2, 2, w - 4, w - 4)
        p.drawEllipse(r)
        pen.setColor(T().qc("primary"))
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(r, int(-self._angle * 16), 100 * 16)
        p.end()


class ElidedLabel(QLabel):
    """Single-line label that elides in the middle and shows the full text as a tooltip."""

    def __init__(self, text: str = "", role: str | None = None, mode=Qt.ElideMiddle, parent=None):
        super().__init__(parent)
        self._full = text
        self._mode = mode
        if role:
            self.setProperty("role", role)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(40)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.setFullText(text)

    def setFullText(self, text: str):
        self._full = text or ""
        self.setToolTip(self._full)
        self._update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update()

    def _update(self):
        fm = QFontMetrics(self.font())
        super().setText(fm.elidedText(self._full, self._mode, max(10, self.width())))


class Toast(QFrame):
    """Transient message at the bottom of the window, with an optional action."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("Toast")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 10, 10)
        lay.setSpacing(12)
        self.icon = QLabel()
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.action = QPushButton()
        self.action.setCursor(Qt.PointingHandCursor)
        self.close_btn = QPushButton("✕")
        self.close_btn.setAccessibleName("Dismiss")
        self.close_btn.clicked.connect(self.hide)
        lay.addWidget(self.icon)
        lay.addWidget(self.text, 1)
        lay.addWidget(self.action)
        lay.addWidget(self.close_btn)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(28)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 70))
        self.setGraphicsEffect(shadow)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self._callback = None
        self.action.clicked.connect(self._run)
        self.hide()

    def _run(self):
        if self._callback:
            self._callback()
        self.hide()

    def show_message(self, text: str, icon: str = "check", action: str | None = None, callback=None,
                     timeout_ms: int = 6000):
        self.text.setText(text)
        self.icon.setPixmap(icons.pixmap(icon, T().c("window"), 18))
        self._callback = callback
        self.action.setVisible(bool(action))
        self.action.setText(action or "")
        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_()
        self._timer.start(timeout_ms)

    def reposition(self):
        parent = self.parentWidget()
        if not parent:
            return
        width = min(620, parent.width() - 80)
        self.setFixedWidth(width)
        self.adjustSize()
        self.move((parent.width() - width) // 2, parent.height() - self.height() - 28)


class NumberBadge(QFrame):
    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setProperty("role", "numbadge")
        self.setFixedSize(24, 24)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lab = QLabel(text)
        lab.setAlignment(Qt.AlignCenter)
        lay.addWidget(lab)


def clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def fmt_seconds(s: float) -> str:
    s = max(0, float(s))
    if s < 60:
        return f"{s:.0f} s"
    m = math.floor(s / 60)
    return f"{m} min {s - 60 * m:.0f} s"
