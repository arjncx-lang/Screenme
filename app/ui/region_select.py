"""Fullscreen region selector overlay."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from app.capture.devices import list_monitors


class RegionSelector(QWidget):
    """Darken the screen and let the user drag a capture rectangle."""

    region_selected = Signal(int, int, int, int)  # x, y, w, h (physical pixels)
    cancelled = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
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

    @staticmethod
    def _to_physical_rect(global_tl: QPoint, w: int, h: int) -> tuple[int, int, int, int]:
        """Convert Qt logical screen coordinates to physical pixels for gdigrab."""
        center = QPoint(global_tl.x() + w // 2, global_tl.y() + h // 2)
        screen = QGuiApplication.screenAt(center) or QGuiApplication.primaryScreen()
        if not screen:
            return global_tl.x(), global_tl.y(), w, h

        sg = screen.geometry()
        s_name = screen.name().replace("\\\\.\\", "").strip("\\.")
        for m in list_monitors():
            if m.name == s_name and sg.width() > 0 and sg.height() > 0:
                px = m.x + round((global_tl.x() - sg.x()) * m.width / sg.width())
                py = m.y + round((global_tl.y() - sg.y()) * m.height / sg.height())
                pw = max(2, round(w * m.width / sg.width()))
                ph = max(2, round(h * m.height / sg.height()))
                return px, py, pw, ph

        dpr = float(screen.devicePixelRatio() or 1.0)
        return (
            round(global_tl.x() * dpr),
            round(global_tl.y() * dpr),
            max(2, round(w * dpr)),
            max(2, round(h * dpr)),
        )

    def paintEvent(self, event):
        p = QPainter(self)
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.OddEvenFill)
        path.addRect(QRectF(self.rect()))
        if not self._rubber.isNull():
            path.addRect(QRectF(self._rubber))
        p.fillPath(path, QColor(0, 0, 0, 120))

        if not self._rubber.isNull():
            pen = QPen(QColor(30, 136, 229), 2, Qt.PenStyle.SolidLine)
            p.setPen(pen)
            p.drawRect(self._rubber.adjusted(0, 0, -1, -1))
            _, _, pw, ph = self._to_physical_rect(
                self.mapToGlobal(self._rubber.topLeft()),
                self._rubber.width(),
                self._rubber.height(),
            )
            label = f"{pw} × {ph}"
            label_y = self._rubber.top() - 8 if self._rubber.top() >= 24 else self._rubber.top() + 20
            p.setPen(QColor(255, 255, 255))
            p.drawText(self._rubber.left() + 8, label_y, label)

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
                g = self.mapToGlobal(r.topLeft())
                px, py, pw, ph = self._to_physical_rect(g, r.width(), r.height())
                self.region_selected.emit(px, py, pw, ph)
                self.close()
            else:
                self._rubber = QRect()
                self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            self.close()
