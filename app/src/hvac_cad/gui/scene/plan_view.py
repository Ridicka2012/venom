"""QGraphicsView subclass with CAD zoom, pan, and adaptive engineering grid."""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import QGraphicsView

from hvac_cad.gui.scene.plan_scene import PlanScene


class PlanView(QGraphicsView):
    """Interactive CAD viewport for ventilation plan editing."""

    zoom_changed = Signal(float)

    def __init__(self, scene: PlanScene, parent=None) -> None:
        super().__init__(scene, parent)
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setBackgroundBrush(QColor("#F7F8FA"))

        self._panning = False
        self._pan_start = QPoint()
        self.show_grid = True
        self.grid_step_mm = 500.0

        # Initial fit: ~20 m x 15 m view
        self.setSceneRect(-10000, -10000, 80000, 60000)

    def wheelEvent(self, event: QWheelEvent) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        current_scale = self.transform().m11()
        new_scale = current_scale * factor
        if 0.003 <= new_scale <= 5.0:
            self.scale(factor, factor)
            self.zoom_changed.emit(new_scale)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_start = event.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._panning:
            delta = event.pos() - self._pan_start
            self._pan_start = event.pos()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._panning:
            self._panning = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawBackground(painter, rect)
        if not self.show_grid:
            return

        # Adapt grid spacing so lines stay readable at any zoom level
        scale = max(self.transform().m11(), 1e-6)
        step = self.grid_step_mm
        while step * scale < 16.0:
            step *= 2.0

        left = math.floor(rect.left() / step) * step
        top = math.floor(rect.top() / step) * step

        minor_pen = QPen(QColor("#E3E7EE"))
        minor_pen.setWidthF(0.8)
        minor_pen.setCosmetic(True)

        major_pen = QPen(QColor("#CBD3DF"))
        major_pen.setWidthF(1.2)
        major_pen.setCosmetic(True)

        major_step = step * 5.0

        x = left
        while x <= rect.right():
            is_major = abs((x / major_step) - round(x / major_step)) < 1e-4
            painter.setPen(major_pen if is_major else minor_pen)
            painter.drawLine(int(x), int(rect.top()), int(x), int(rect.bottom()))
            x += step

        y = top
        while y <= rect.bottom():
            is_major = abs((y / major_step) - round(y / major_step)) < 1e-4
            painter.setPen(major_pen if is_major else minor_pen)
            painter.drawLine(int(rect.left()), int(y), int(rect.right()), int(y))
            y += step
