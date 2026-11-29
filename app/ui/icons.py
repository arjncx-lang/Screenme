"""Screenme logo, drawn in code so it stays crisp at every size."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
)


def paint_logo(p: QPainter, size: float) -> None:
    """Rounded gradient tile with a screen-record ring and red dot."""
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    tile = QRectF(size * 0.03, size * 0.03, size * 0.94, size * 0.94)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#1e88e5"))
    grad.setColorAt(1.0, QColor("#5e35b1"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(grad)
    p.drawRoundedRect(tile, size * 0.22, size * 0.22)

    centre = QPointF(size / 2, size / 2)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#ffffff"), max(1.0, size * 0.075)))
    p.drawEllipse(centre, size * 0.29, size * 0.29)

    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#ff3b30"))
    p.drawEllipse(centre, size * 0.15, size * 0.15)


def logo_image(size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    paint_logo(p, float(size))
    p.end()
    return img


def logo_pixmap(size: int = 24, dpr: float = 1.0) -> QPixmap:
    px = QPixmap.fromImage(logo_image(max(1, int(round(size * dpr)))))
    px.setDevicePixelRatio(dpr)
    return px


def app_icon() -> QIcon:
    icon = QIcon()
    for s in (16, 20, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(QPixmap.fromImage(logo_image(s)))
    return icon
