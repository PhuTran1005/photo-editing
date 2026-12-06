"""The editor canvas: view transform, mask painting, square frame, compare split, live preview.

All edits are expressed in working-image coordinates; the view transform
(``zoom`` + ``offset``) never changes image data, so pointer-to-pixel mapping
is deterministic at any zoom or pan.
"""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import imaging
from .theme import T

HANDLE = 9          # frame handle hit radius (screen px)
MIN_ZOOM, MAX_ZOOM = 0.05, 8.0
BRUSH_MIN, BRUSH_MAX = 2, 600


def rgb_to_qimage(arr: np.ndarray) -> QImage:
    h, w = arr.shape[:2]
    arr = np.ascontiguousarray(arr)
    return QImage(arr.data, w, h, 3 * w, QImage.Format_RGB888).copy()


class ImageCanvas(QWidget):
    strokeFinished = Signal(tuple, object, object)   # box (x0, y0, x1, y1), before patch, after patch
    frameChanged = Signal(tuple, tuple)              # old frame, new frame (on release)
    toolRequested = Signal(str)
    maskToggleRequested = Signal()
    compareToggleRequested = Signal()
    brushStepRequested = Signal(int)
    viewChanged = Signal()
    blockedInteraction = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("Photo canvas")
        self.setAccessibleDescription("Paint the area to change. Keys: B brush, E eraser, F frame, H hand, "
                                      "M show mask, C compare, [ and ] brush size, Space+drag to pan.")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(320, 240)
        self._image: np.ndarray | None = None
        self._pixmap: QPixmap | None = None
        self._before_pixmap: QPixmap | None = None
        self._mask: np.ndarray | None = None
        self._overlay: np.ndarray | None = None
        self._overlay_qimg: QImage | None = None
        self._frame: tuple | None = None
        self._face_ellipse = None
        self._show_face_guard = False
        self._protect_img: QImage | None = None
        self._protect_arr = None
        self._protect_box = None        # (x0, y0, x1, y1) in image coordinates
        self._preview: QImage | None = None
        self._zoom = 1.0
        self._offset = QPointF(0, 0)
        self._fit = True
        self._tool = "brush"
        self._brush = 48.0
        self._editable = True
        self._show_mask = True
        self._compare = False
        self._split = 0.5
        self._peek = False              # holding O shows the original
        self._labels = ("BEFORE", "AFTER")
        self._drag: dict | None = None
        self._mouse: QPointF | None = None
        self._space = False
        self._cache: tuple | None = None
        self._cache_timer = QTimer(self)
        self._cache_timer.setSingleShot(True)
        self._cache_timer.setInterval(140)
        self._cache_timer.timeout.connect(self._rebuild_cache)
        self._fast = False
        T().changed.connect(self._theme_changed)

    # ------------------------------------------------------------------ setters
    def set_image(self, arr: np.ndarray | None, reset_view: bool = False) -> None:
        first = self._image is None or (arr is not None and arr.shape != self._image.shape)
        self._image = arr
        self._pixmap = QPixmap.fromImage(rgb_to_qimage(arr)) if arr is not None else None
        self._cache = None
        if arr is not None and (first or reset_view):
            self._fit = True
            self._apply_fit()
        self._schedule_cache(0)
        self.update()

    def set_before(self, arr: np.ndarray | None) -> None:
        self._before_pixmap = QPixmap.fromImage(rgb_to_qimage(arr)) if arr is not None else None
        self.update()

    def set_mask(self, mask: np.ndarray | None) -> None:
        self._mask = mask
        if mask is None:
            self._overlay = None
            self._overlay_qimg = None
        else:
            h, w = mask.shape
            self._overlay = np.zeros((h, w, 4), np.uint8)
            self._overlay_qimg = QImage(self._overlay.data, w, h, 4 * w, QImage.Format_ARGB32_Premultiplied)
            self.refresh_mask()
        self.update()

    def refresh_mask(self, box=None) -> None:
        if self._mask is None or self._overlay is None:
            return
        h, w = self._mask.shape
        x0, y0, x1, y1 = box if box else (0, 0, w, h)
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
        if x1 <= x0 or y1 <= y0:
            return
        m = self._mask[y0:y1, x0:x1].astype(np.uint16)
        a = (m * 150 + 127) // 255
        r, g, b = T().mask_rgb
        ov = self._overlay[y0:y1, x0:x1]
        ov[..., 0] = (a * b + 127) // 255
        ov[..., 1] = (a * g + 127) // 255
        ov[..., 2] = (a * r + 127) // 255
        ov[..., 3] = a
        self.update()

    def set_frame(self, frame) -> None:
        self._frame = tuple(frame) if frame else None
        self.update()

    def set_face_guard(self, ellipse, visible: bool) -> None:
        self._face_ellipse = ellipse
        self._show_face_guard = visible and ellipse is not None
        self.update()

    def set_protect_mask(self, mask, frame=None, label: str = "FACE PROTECTED") -> None:
        """Pixel-precise protected face area (frame-sized mask), drawn as a light tint with a label."""
        if mask is None or frame is None or not mask.any():
            self._protect_img = None
            self._protect_arr = None
            self.update()
            return
        x, y, s = frame
        h, w = mask.shape
        arr = np.zeros((h, w, 4), np.uint8)
        a = (mask > 0).astype(np.uint16) * 70
        arr[..., 0] = (a * 0xEF) // 255      # premultiplied BGRA, mint tint
        arr[..., 1] = (a * 0xF5) // 255
        arr[..., 2] = (a * 0xE3) // 255
        arr[..., 3] = a
        self._protect_arr = np.ascontiguousarray(arr)
        self._protect_label = label
        self._protect_img = QImage(self._protect_arr.data, w, h, 4 * w, QImage.Format_ARGB32_Premultiplied)
        ys, xs = np.nonzero(mask)
        k = s / float(w)
        self._protect_box = (x + xs.min() * k, y + ys.min() * k, x + (xs.max() + 1) * k, y + (ys.max() + 1) * k,
                             x, y, s)
        self.update()

    def set_preview(self, img: QImage | None) -> None:
        self._preview = img
        self.update()

    def set_tool(self, tool: str) -> None:
        self._tool = tool
        self._update_cursor()
        self.update()

    def tool(self) -> str:
        return self._tool

    def set_brush(self, diameter: float) -> None:
        self._brush = float(max(BRUSH_MIN, min(BRUSH_MAX, diameter)))
        self.update()

    def brush(self) -> float:
        return self._brush

    def set_editable(self, editable: bool) -> None:
        self._editable = editable
        if not editable and self._drag and self._drag["mode"] in ("paint", "frame-move", "frame-resize"):
            self._cancel_drag()
        self._update_cursor()
        self.update()

    def set_show_mask(self, show: bool) -> None:
        self._show_mask = show
        self.update()

    def show_mask(self) -> bool:
        return self._show_mask

    def set_compare(self, on: bool, labels=None) -> None:
        self._compare = on
        if labels:
            self._labels = labels
        self._update_cursor()
        self.update()

    def compare(self) -> bool:
        return self._compare

    def set_split(self, value: float) -> None:
        self._split = float(min(1.0, max(0.0, value)))
        self.update()

    # ------------------------------------------------------------------ view
    @property
    def zoom(self) -> float:
        return self._zoom

    def _image_size(self):
        if self._image is None:
            return 0, 0
        return self._image.shape[1], self._image.shape[0]

    def _apply_fit(self) -> None:
        w, h = self._image_size()
        if not w:
            return
        margin = 28
        avail_w = max(50, self.width() - 2 * margin)
        avail_h = max(50, self.height() - 2 * margin)
        self._zoom = max(MIN_ZOOM, min(avail_w / w, avail_h / h, MAX_ZOOM))
        self._offset = QPointF((self.width() - w * self._zoom) / 2, (self.height() - h * self._zoom) / 2)
        self.viewChanged.emit()

    def fit(self) -> None:
        self._fit = True
        self._apply_fit()
        self._schedule_cache(0)
        self.update()

    def set_zoom(self, zoom: float, anchor: QPointF | None = None) -> None:
        if self._image is None:
            return
        zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
        anchor = anchor or QPointF(self.width() / 2, self.height() / 2)
        img_pt = self.to_image(anchor)
        self._zoom = zoom
        self._offset = QPointF(anchor.x() - img_pt.x() * zoom, anchor.y() - img_pt.y() * zoom)
        self._fit = False
        self._fast = True
        self._schedule_cache()
        self.viewChanged.emit()
        self.update()

    def zoom_by(self, factor: float, anchor: QPointF | None = None) -> None:
        self.set_zoom(self._zoom * factor, anchor)

    def to_image(self, p: QPointF) -> QPointF:
        return QPointF((p.x() - self._offset.x()) / self._zoom, (p.y() - self._offset.y()) / self._zoom)

    def to_view(self, x: float, y: float) -> QPointF:
        return QPointF(self._offset.x() + x * self._zoom, self._offset.y() + y * self._zoom)

    def _image_rect(self) -> QRectF:
        w, h = self._image_size()
        return QRectF(self._offset.x(), self._offset.y(), w * self._zoom, h * self._zoom)

    def _frame_rect(self) -> QRectF | None:
        if not self._frame:
            return None
        x, y, s = self._frame
        tl = self.to_view(x, y)
        return QRectF(tl.x(), tl.y(), s * self._zoom, s * self._zoom)

    def resizeEvent(self, e):
        if self._fit:
            self._apply_fit()
            self._schedule_cache()
        super().resizeEvent(e)

    def _schedule_cache(self, delay: int | None = None) -> None:
        self._cache_timer.start(140 if delay is None else delay)

    def _rebuild_cache(self) -> None:
        self._fast = False
        if self._pixmap is None:
            self._cache = None
            return
        dpr = self.devicePixelRatioF()
        if self._zoom * dpr >= 1.0:
            self._cache = None
        else:
            w, h = self._image_size()
            pm = self._pixmap.scaled(max(1, round(w * self._zoom * dpr)), max(1, round(h * self._zoom * dpr)),
                                     Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            pm.setDevicePixelRatio(dpr)
            self._cache = (id(self._pixmap), self._zoom, pm, dpr)
        self.update()

    def _theme_changed(self):
        self.refresh_mask()
        self.update()

    # ------------------------------------------------------------------ painting
    def paintEvent(self, _):
        p = QPainter(self)
        t = T()
        p.fillRect(self.rect(), t.qc("canvas"))
        if self._image is None:
            p.setPen(t.qc("text_subtle"))
            p.drawText(self.rect(), Qt.AlignCenter, "No photo open")
            p.end()
            return
        img_rect = self._image_rect()
        # Soft shadow and white mat behind the photo
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        for i, alpha in enumerate((18, 12, 7)):
            p.setBrush(QColor(0, 0, 0, alpha))
            d = 2 + i * 3
            p.drawRoundedRect(img_rect.adjusted(-d, -d + 3, d, d + 3), 6 + i * 2, 6 + i * 2)
        p.setRenderHint(QPainter.SmoothPixmapTransform, not self._fast and self._zoom < 2)
        peek = self._peek and self._before_pixmap is not None
        self._draw_photo(p, img_rect, self._before_pixmap if peek else self._pixmap, use_cache=not peek)
        if peek:
            self._badge(p, QPointF(img_rect.center().x(), img_rect.top() + 22), "ORIGINAL · RELEASE O",
                        center=True)
            self._draw_brush_cursor(p)
            p.end()
            return
        if self._compare and self._before_pixmap is not None:
            split_x = img_rect.x() + img_rect.width() * self._split
            p.save()
            p.setClipRect(QRectF(img_rect.x(), img_rect.y(), split_x - img_rect.x(), img_rect.height()))
            self._draw_photo(p, img_rect, self._before_pixmap, use_cache=False)
            p.restore()
        fr = self._frame_rect()
        if self._preview is not None and fr is not None:
            p.save()
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.drawImage(fr, self._preview)
            p.restore()
        if self._show_mask and not self._compare and self._preview is None and self._overlay_qimg is not None:
            p.save()
            p.setRenderHint(QPainter.SmoothPixmapTransform, not (self._drag and self._drag["mode"] == "paint"))
            p.drawImage(img_rect, self._overlay_qimg)
            p.restore()
        if self._protect_img is not None and self._show_mask and not self._compare and self._preview is None:
            bx0, by0, bx1, by1, fx, fy, fs = self._protect_box
            tl = self.to_view(fx, fy)
            p.save()
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.drawImage(QRectF(tl.x(), tl.y(), fs * self._zoom, fs * self._zoom), self._protect_img)
            p.restore()
            top = self.to_view((bx0 + bx1) / 2, by0)
            self._badge(p, QPointF(top.x(), max(top.y() - 14, 12)), self._protect_label, center=True)
        if self._show_face_guard and self._face_ellipse and self._show_mask and not self._compare:
            cx, cy, ax, ay = self._face_ellipse
            c = self.to_view(cx, cy)
            pen = QPen(QColor(255, 255, 255, 220), 1.6, Qt.DashLine)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, ax * self._zoom, ay * self._zoom)
            self._badge(p, QPointF(c.x(), c.y() - ay * self._zoom - 14), "FACE PROTECTED", center=True)
        if fr is not None:
            self._draw_frame(p, img_rect, fr)
        if self._compare and self._before_pixmap is not None:
            self._draw_split(p, img_rect)
        self._draw_brush_cursor(p)
        if self.hasFocus() and self.focusPolicy() != Qt.NoFocus:
            p.setPen(QPen(t.qc("focus", 160), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        p.end()

    def _draw_photo(self, p: QPainter, rect: QRectF, pm: QPixmap | None, use_cache: bool) -> None:
        if pm is None:
            return
        if use_cache and self._cache and self._cache[0] == id(pm) and abs(self._cache[1] - self._zoom) < 1e-9 \
                and not self._fast:
            if self._cache[3] != self.devicePixelRatioF():   # moved to a display with another scale
                self._schedule_cache(0)
            p.drawPixmap(rect.topLeft(), self._cache[2])
        else:
            p.drawPixmap(rect, pm, QRectF(pm.rect()))

    def _badge(self, p: QPainter, pos: QPointF, text: str, center: bool = False, dark: bool = True) -> None:
        f = QFont(self.font())
        f.setPixelSize(11)
        f.setBold(True)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 0.8)
        p.setFont(f)
        fm = p.fontMetrics()
        w = fm.horizontalAdvance(text) + 18
        h = 22
        x = pos.x() - w / 2 if center else pos.x()
        r = QRectF(x, pos.y() - h / 2, w, h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(20, 33, 46, 205) if dark else QColor(255, 255, 255, 230))
        p.drawRoundedRect(r, 7, 7)
        p.setPen(QColor("#FFFFFF") if dark else QColor("#192E40"))
        p.drawText(r, Qt.AlignCenter, text)

    def _draw_frame(self, p: QPainter, img_rect: QRectF, fr: QRectF) -> None:
        path = QPainterPath()
        path.setFillRule(Qt.OddEvenFill)
        path.addRect(img_rect)
        path.addRect(fr)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(12, 22, 32, 120 if self._tool == "frame" else 92))
        p.drawPath(path)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 235), 1.5))
        p.drawRect(fr)
        if self._tool == "frame" and self._editable:
            p.setPen(QPen(QColor(255, 255, 255, 90), 1))
            for i in (1, 2):
                x = fr.x() + fr.width() * i / 3
                y = fr.y() + fr.height() * i / 3
                p.drawLine(QPointF(x, fr.top()), QPointF(x, fr.bottom()))
                p.drawLine(QPointF(fr.left(), y), QPointF(fr.right(), y))
            p.setPen(QPen(T().qc("primary"), 1.5))
            p.setBrush(QColor("#FFFFFF"))
            for c in (fr.topLeft(), fr.topRight(), fr.bottomLeft(), fr.bottomRight()):
                p.drawRoundedRect(QRectF(c.x() - 6, c.y() - 6, 12, 12), 3, 3)
            size = self._frame[2]
            note = f"1:1 · {size} px" + ("  ·  small for 512 export" if size < 512 else "")
            self._badge(p, QPointF(fr.x() + 6, fr.y() + 18), note)

    def _draw_split(self, p: QPainter, img_rect: QRectF) -> None:
        x = img_rect.x() + img_rect.width() * self._split
        p.setPen(QPen(QColor(255, 255, 255, 240), 2))
        p.drawLine(QPointF(x, img_rect.top()), QPointF(x, img_rect.bottom()))
        cy = img_rect.center().y()
        p.setPen(QPen(QColor(0, 0, 0, 40), 1))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QPointF(x, cy), 17, 17)
        p.setPen(QPen(T().qc("primary") if not T().dark else QColor("#167781"), 2.2, Qt.SolidLine, Qt.RoundCap,
                      Qt.RoundJoin))
        for d in (-1, 1):
            path = QPainterPath()
            path.moveTo(x + d * 4, cy - 5)
            path.lineTo(x + d * 9, cy)
            path.lineTo(x + d * 4, cy + 5)
            p.drawPath(path)
        top = img_rect.top() + 22
        self._badge(p, QPointF(img_rect.left() + 12, top), self._labels[0])
        f = QFont(self.font())
        f.setPixelSize(11)
        f.setBold(True)
        w = p.fontMetrics().horizontalAdvance(self._labels[1]) + 18
        self._badge(p, QPointF(img_rect.right() - 12 - w, top), self._labels[1])

    def _draw_brush_cursor(self, p: QPainter) -> None:
        if (self._mouse is None or self._tool not in ("brush", "eraser") or not self._editable or self._compare
                or self._space or (self._drag and self._drag["mode"] == "pan")):
            return
        r = self._brush * self._zoom / 2
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(0, 0, 0, 150), 2.5))
        p.drawEllipse(self._mouse, r, r)
        p.setPen(QPen(QColor(255, 255, 255, 240), 1.2,
                      Qt.DashLine if self._tool == "eraser" else Qt.SolidLine))
        p.drawEllipse(self._mouse, r, r)
        p.drawPoint(self._mouse)

    # ------------------------------------------------------------------ interaction
    def _update_cursor(self) -> None:
        if self._image is None:
            self.unsetCursor()
            return
        if self._space or self._tool == "hand":
            self.setCursor(Qt.ClosedHandCursor if (self._drag and self._drag["mode"] == "pan") else Qt.OpenHandCursor)
        elif self._compare:
            self.setCursor(Qt.SplitHCursor)
        elif self._tool in ("brush", "eraser") and self._editable:
            self.setCursor(Qt.BlankCursor if self._mouse is not None and self._image_rect().contains(self._mouse)
                           else Qt.CrossCursor)
        elif self._tool == "frame" and self._editable:
            hit = self._frame_hit(self._mouse) if self._mouse is not None else None
            self.setCursor({"tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor, "tr": Qt.SizeBDiagCursor,
                            "bl": Qt.SizeBDiagCursor, "move": Qt.SizeAllCursor}.get(hit, Qt.ArrowCursor))
        else:
            self.setCursor(Qt.ArrowCursor)

    def _frame_hit(self, pos: QPointF | None):
        fr = self._frame_rect()
        if fr is None or pos is None:
            return None
        corners = {"tl": fr.topLeft(), "tr": fr.topRight(), "bl": fr.bottomLeft(), "br": fr.bottomRight()}
        for key, c in corners.items():
            if abs(pos.x() - c.x()) <= HANDLE + 3 and abs(pos.y() - c.y()) <= HANDLE + 3:
                return key
        if fr.contains(pos):
            return "move"
        return None

    def mousePressEvent(self, e):
        self.setFocus(Qt.MouseFocusReason)
        if self._image is None:
            return
        pos = e.position()
        self._mouse = pos
        if e.button() == Qt.MiddleButton or (e.button() == Qt.LeftButton and (self._space or self._tool == "hand")):
            self._drag = {"mode": "pan", "start": pos, "offset": QPointF(self._offset)}
            self._update_cursor()
            return
        if e.button() != Qt.LeftButton:
            return
        if self._compare and self._before_pixmap is not None:
            self._drag = {"mode": "split"}
            self._move_split(pos)
            return
        if not self._editable:
            if self._tool in ("brush", "eraser", "frame"):
                self.blockedInteraction.emit("Editing is paused while the photo is being generated.")
            return
        if self._tool in ("brush", "eraser") and self._mask is not None:
            pt = self.to_image(pos)
            self._drag = {"mode": "paint", "before": self._mask.copy(), "last": pt,
                          "box": [10 ** 9, 10 ** 9, -1, -1]}
            self._paint_to(pt)
        elif self._tool == "frame" and self._frame:
            hit = self._frame_hit(pos)
            if hit:
                self._drag = {"mode": "frame-move" if hit == "move" else "frame-resize", "corner": hit,
                              "start": self.to_image(pos), "frame0": self._frame}

    def mouseMoveEvent(self, e):
        pos = e.position()
        self._mouse = pos
        d = self._drag
        if d is None:
            self._update_cursor()
            if self._tool in ("brush", "eraser"):
                self.update()
            return
        mode = d["mode"]
        if mode == "pan":
            self._offset = d["offset"] + (pos - d["start"])
            self._fit = False
            self.viewChanged.emit()
            self.update()
        elif mode == "split":
            self._move_split(pos)
        elif mode == "paint":
            self._paint_to(self.to_image(pos))
        elif mode in ("frame-move", "frame-resize"):
            self._drag_frame(self.to_image(pos))

    def mouseReleaseEvent(self, e):
        d = self._drag
        self._drag = None
        if d is None:
            return
        if d["mode"] == "paint":
            x0, y0, x1, y1 = d["box"]
            if x1 > x0 and y1 > y0:
                before = d["before"][y0:y1, x0:x1].copy()
                after = self._mask[y0:y1, x0:x1].copy()
                if not np.array_equal(before, after):
                    self.strokeFinished.emit((x0, y0, x1, y1), before, after)
            self.update()
        elif d["mode"] in ("frame-move", "frame-resize"):
            if self._frame != d["frame0"]:
                self.frameChanged.emit(d["frame0"], self._frame)
        elif d["mode"] == "pan":
            self._schedule_cache()
        self._update_cursor()

    def leaveEvent(self, e):
        self._mouse = None
        self.update()
        super().leaveEvent(e)

    def _paint_to(self, pt: QPointF) -> None:
        d = self._drag
        last = d["last"]
        box = imaging.paint_stroke(self._mask, (last.x(), last.y()), (pt.x(), pt.y()), self._brush,
                                   erase=self._tool == "eraser")
        d["last"] = pt
        b = d["box"]
        d["box"] = [min(b[0], box[0]), min(b[1], box[1]), max(b[2], box[2]), max(b[3], box[3])]
        self.refresh_mask(box)

    def _drag_frame(self, pt: QPointF) -> None:
        d = self._drag
        w, h = self._image_size()
        x0, y0, s0 = d["frame0"]
        if d["mode"] == "frame-move":
            dx, dy = pt.x() - d["start"].x(), pt.y() - d["start"].y()
            self._frame = imaging.clamp_frame((x0 + dx, y0 + dy, s0), w, h)
        else:
            corner = d["corner"]
            ax = x0 + s0 if "l" in corner else x0          # anchor = opposite corner
            ay = y0 + s0 if "t" in corner else y0
            size = max(abs(pt.x() - ax), abs(pt.y() - ay))
            max_x = ax if "l" in corner else w - ax
            max_y = ay if "t" in corner else h - ay
            size = int(max(imaging.MIN_FRAME, min(size, max_x, max_y)))
            nx = ax - size if "l" in corner else ax
            ny = ay - size if "t" in corner else ay
            self._frame = imaging.clamp_frame((nx, ny, size), w, h)
        self.update()

    def _move_split(self, pos: QPointF) -> None:
        r = self._image_rect()
        if r.width() > 0:
            self.set_split((pos.x() - r.x()) / r.width())

    def _cancel_drag(self) -> None:
        d = self._drag
        self._drag = None
        if d and d["mode"] == "paint":
            self._mask[...] = d["before"]
            self.refresh_mask()
        elif d and d["mode"] in ("frame-move", "frame-resize"):
            self._frame = d["frame0"]
        self.update()

    def wheelEvent(self, e):
        if self._image is None:
            return
        pixel = e.pixelDelta()
        mods = e.modifiers()
        if mods & (Qt.ControlModifier | Qt.MetaModifier) or pixel.isNull():
            delta = e.angleDelta().y() or pixel.y()
            self.zoom_by(1.0015 ** delta, e.position())
        else:
            self._offset += QPointF(pixel.x(), pixel.y())
            self._fit = False
            self.viewChanged.emit()
            self.update()
        e.accept()

    def event(self, e):
        if e.type() == QEvent.NativeGesture and e.gestureType() == Qt.ZoomNativeGesture:
            self.zoom_by(1.0 + e.value(), e.position())
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        key = e.key()
        mods = e.modifiers()
        plain = not (mods & (Qt.ControlModifier | Qt.MetaModifier | Qt.AltModifier))
        if key == Qt.Key_Space and plain:
            if not e.isAutoRepeat():
                self._space = True
                self._update_cursor()
                self.update()
            return
        if self._compare and key in (Qt.Key_Left, Qt.Key_Right):
            step = 0.1 if mods & Qt.ShiftModifier else 0.02
            self.set_split(self._split + (step if key == Qt.Key_Right else -step))
            return
        if key == Qt.Key_O and plain:
            if not e.isAutoRepeat() and self._before_pixmap is not None:
                self._peek = True
                self.update()
            return
        if key == Qt.Key_Escape and self._drag:
            self._cancel_drag()
            return
        if plain:
            mapping = {Qt.Key_B: "brush", Qt.Key_E: "eraser", Qt.Key_F: "frame", Qt.Key_H: "hand"}
            if key in mapping:
                self.toolRequested.emit(mapping[key])
                return
            if key == Qt.Key_M:
                self.maskToggleRequested.emit()
                return
            if key == Qt.Key_C:
                self.compareToggleRequested.emit()
                return
            if key == Qt.Key_BracketLeft:
                self.brushStepRequested.emit(-1)
                return
            if key == Qt.Key_BracketRight:
                self.brushStepRequested.emit(1)
                return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key_O and not e.isAutoRepeat():
            self._peek = False
            self.update()
            return
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._space = False
            self._update_cursor()
            self.update()
            return
        super().keyReleaseEvent(e)

    def focusOutEvent(self, e):
        self._space = False
        self._peek = False
        self.update()
        super().focusOutEvent(e)

    def focusInEvent(self, e):
        self.update()
        super().focusInEvent(e)

    def cursor_image_pos(self):
        if self._mouse is None or self._image is None:
            return None
        pt = self.to_image(self._mouse)
        w, h = self._image_size()
        if 0 <= pt.x() < w and 0 <= pt.y() < h:
            return int(pt.x()), int(pt.y())
        return None

    @staticmethod
    def global_cursor_pos():
        return QCursor.pos()
