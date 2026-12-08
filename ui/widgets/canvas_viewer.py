"""Reusable zoomable and pannable image viewer widget."""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtWidgets import QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QWidget


def bgr_to_qimage(bgr: np.ndarray) -> QImage:
    """Convert an OpenCV BGR or grayscale uint8 numpy array to QImage safely."""
    if bgr.ndim == 2:
        h, w = bgr.shape
        buf = np.ascontiguousarray(bgr)
        return QImage(buf.data, w, h, w, QImage.Format.Format_Grayscale8).copy()
    h, w, ch = bgr.shape
    rgb = np.ascontiguousarray(bgr[:, :, ::-1])
    return QImage(rgb.data, w, h, w * ch, QImage.Format.Format_RGB888).copy()


class ZoomPanImageViewer(QGraphicsView):
    """QGraphicsView with smooth mouse-wheel zoom and drag-to-pan."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._pixmap_item = QGraphicsPixmapItem()
        self._scene.addItem(self._pixmap_item)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self._zoom = 1.0

    def set_bgr_image(self, bgr: np.ndarray) -> None:
        qimg = bgr_to_qimage(bgr)
        self._pixmap_item.setPixmap(QPixmap.fromImage(qimg))
        self._scene.setSceneRect(self._pixmap_item.boundingRect())
        self.fit_in_view()

    def clear_image(self) -> None:
        self._pixmap_item.setPixmap(QPixmap())
        self._scene.setSceneRect(0, 0, 1, 1)

    def fit_in_view(self) -> None:
        if not self._pixmap_item.pixmap().isNull():
            self.fitInView(self._pixmap_item, Qt.AspectRatioMode.KeepAspectRatio)
            self._zoom = 1.0

    def zoom_in(self) -> None:
        self.scale(1.2, 1.2)
        self._zoom *= 1.2

    def zoom_out(self) -> None:
        self.scale(1 / 1.2, 1 / 1.2)
        self._zoom /= 1.2

    def wheelEvent(self, event) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)
        self._zoom *= factor
