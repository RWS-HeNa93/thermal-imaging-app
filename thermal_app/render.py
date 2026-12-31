"""Turns a temperature array into the annotated image that is shown, saved and recorded."""

from dataclasses import dataclass

import cv2
import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPen

from .measure import UNIT_C, to_display, unit_symbol

SCALE = 3      # thermal pixels are drawn 3x3 -> 768x576 image (plus the scale bar)
BAR_W = 96     # width of the colour scale panel on the right

HOT_COLOR = QColor(255, 70, 70)
COLD_COLOR = QColor(90, 170, 255)
POINT_COLOR = QColor(255, 255, 255)


@dataclass
class Marker:
    x: int                 # sensor pixel column
    y: int                 # sensor pixel row
    label: str
    kind: str = "point"    # point | hot | cold | center


def format_temp(t: float, unit: str = UNIT_C) -> str:
    return f"{to_display(t, unit):.1f} {unit_symbol(unit)}"


def extremes(temps: np.ndarray):
    """((x, y) of the coldest pixel, (x, y) of the hottest pixel)."""
    lo = np.unravel_index(int(np.argmin(temps)), temps.shape)
    hi = np.unravel_index(int(np.argmax(temps)), temps.shape)
    return (int(lo[1]), int(lo[0])), (int(hi[1]), int(hi[0]))


def colorize(temps: np.ndarray, lut: np.ndarray, vmin: float, vmax: float, scale: int = SCALE) -> np.ndarray:
    """Map temperatures to an upscaled RGB image (smooth bicubic interpolation)."""
    span = max(vmax - vmin, 0.1)
    norm = (temps.astype(np.float32) - vmin) * (255.0 / span)
    h, w = temps.shape
    big = cv2.resize(norm, (w * scale, h * scale), interpolation=cv2.INTER_CUBIC)
    return np.ascontiguousarray(lut[np.clip(big, 0, 255).astype(np.uint8)])


def compose(temps: np.ndarray, lut: np.ndarray, vmin: float, vmax: float,
            markers: list[Marker], scale: int = SCALE, unit: str = UNIT_C) -> QImage:
    rgb = colorize(temps, lut, vmin, vmax, scale)
    h, w = rgb.shape[:2]
    image = QImage(w + BAR_W, h, QImage.Format.Format_RGB888)
    image.fill(QColor(24, 24, 24))

    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.drawImage(0, 0, QImage(rgb.data, w, h, 3 * w, QImage.Format.Format_RGB888))
    _draw_scale_bar(p, lut, vmin, vmax, w, h, unit)
    font = QFont()
    font.setPixelSize(13)
    font.setBold(True)
    p.setFont(font)
    for m in markers:
        _draw_marker(p, m, scale, w, h)
    p.end()
    return image


def _draw_scale_bar(p: QPainter, lut, vmin, vmax, x0, h, unit: str = UNIT_C):
    top, bottom = 34, h - 22
    bar = QRectF(x0 + 12, top, 16, bottom - top)
    gradient = np.ascontiguousarray(lut[::-1].reshape(256, 1, 3))
    p.drawImage(bar, QImage(gradient.data, 1, 256, 3, QImage.Format.Format_RGB888))
    p.setPen(QPen(QColor(200, 200, 200), 1))
    p.drawRect(bar)

    font = QFont()
    font.setPixelSize(12)
    p.setFont(font)
    p.drawText(QRectF(x0, 8, BAR_W, 20), Qt.AlignmentFlag.AlignCenter, unit_symbol(unit))
    ticks = 6
    for i in range(ticks):
        frac = i / (ticks - 1)
        y = top + frac * (bottom - top)
        value = to_display(vmax - frac * (vmax - vmin), unit)
        p.drawLine(QPointF(bar.right(), y), QPointF(bar.right() + 5, y))
        p.drawText(QRectF(bar.right() + 8, y - 8, BAR_W - 36, 16),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{value:.1f}")


def _draw_marker(p: QPainter, m: Marker, scale: int, w: int, h: int):
    cx, cy = (m.x + 0.5) * scale, (m.y + 0.5) * scale
    color = {"hot": HOT_COLOR, "cold": COLD_COLOR}.get(m.kind, POINT_COLOR)
    outline = QPen(QColor(0, 0, 0, 200), 4)
    pen = QPen(color, 2)

    if m.kind == "point":
        for pen_ in (outline, pen):
            p.setPen(pen_)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), 7, 7)
            p.drawLine(QPointF(cx - 11, cy), QPointF(cx - 4, cy))
            p.drawLine(QPointF(cx + 4, cy), QPointF(cx + 11, cy))
            p.drawLine(QPointF(cx, cy - 11), QPointF(cx, cy - 4))
            p.drawLine(QPointF(cx, cy + 4), QPointF(cx, cy + 11))
    else:
        arm, gap = (8, 2) if m.kind == "center" else (13, 3)
        if m.kind != "center":
            outline, pen = QPen(QColor(0, 0, 0, 220), 5), QPen(color, 3)
        for pen_ in (outline, pen):
            p.setPen(pen_)
            p.drawLine(QPointF(cx - arm, cy), QPointF(cx - gap, cy))
            p.drawLine(QPointF(cx + gap, cy), QPointF(cx + arm, cy))
            p.drawLine(QPointF(cx, cy - arm), QPointF(cx, cy - gap))
            p.drawLine(QPointF(cx, cy + gap), QPointF(cx, cy + arm))

    # label in a dark box, kept inside the image
    fm = QFontMetricsF(p.font())
    tw, th = fm.horizontalAdvance(m.label) + 10, fm.height() + 4
    x = cx + 12 if cx + 12 + tw <= w else cx - 12 - tw
    y = cy - 12 - th if cy - 12 - th >= 0 else cy + 12
    y = min(y, h - th)
    box = QRectF(x, y, tw, th)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(0, 0, 0, 165))
    p.drawRoundedRect(box, 4, 4)
    p.setPen(color)
    p.drawText(box, Qt.AlignmentFlag.AlignCenter, m.label)


def qimage_to_rgb(image: QImage) -> np.ndarray:
    """Copy a QImage into an HxWx3 RGB numpy array."""
    img = image.convertToFormat(QImage.Format.Format_RGB888)
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    ptr = img.constBits()
    ptr.setsize(img.sizeInBytes())
    arr = np.frombuffer(ptr, np.uint8).reshape(h, bpl)[:, : w * 3]
    return arr.reshape(h, w, 3).copy()
