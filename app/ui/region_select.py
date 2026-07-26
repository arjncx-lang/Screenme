"""Fullscreen region selector overlay."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QWidget


class RegionSelector(QWidget):
    """Darken the screen and let the user drag a capture rectangle."""

    region_selected = Signal(int, int, int, int)  # x, y, w, h
    cancelled = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._origin: QPoint | None = None
        self._current: QPoint | None = None
        self._rubber = QRect()

        # Cover virtual desktop
        screens = QGuiApplication.screens()
        if screens:
            geo = screens[0].geometry()
            for s in screens[1:]:
                geo = geo.united(s.geometry())
            self.setGeometry(geo)
        else:
            self.showFullScreen()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 120))
        if not self._rubber.isNull():
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            p.fillRect(self._rubber, Qt.GlobalColor.transparent)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            pen = QPen(QColor(30, 136, 229), 2, Qt.PenStyle.SolidLine)
            p.setPen(pen)
            p.drawRect(self._rubber.adjusted(0, 0, -1, -1))
            # Size label
            p.setPen(QColor(255, 255, 255))
            label = f"{self._rubber.width()} × {self._rubber.height()}"
            p.drawText(self._rubber.left() + 8, self._rubber.top() - 8, label)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.position().toPoint()
            self._current = self._origin
            self._rubber = QRect(self._origin, self._origin)
            self.update()

    def mouseMoveEvent(self, event):
        if self._origin is not None:
            self._current = event.position().toPoint()
            self._rubber = QRect(self._origin, self._current).normalized()
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._origin is not None:
            r = QRect(self._origin, event.position().toPoint()).normalized()
            self._origin = None
            if r.width() >= 16 and r.height() >= 16:
                # Map widget-local to global desktop coords
                g = self.mapToGlobal(r.topLeft())
                self.region_selected.emit(g.x(), g.y(), r.width(), r.height())
                self.close()
            else:
                self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            self.close()
