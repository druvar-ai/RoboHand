"""Interactive Red Ink Removal editor canvas with brush, eraser/restore, rect selection, zoom, and before/after."""

from __future__ import annotations

from typing import Literal

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView, QWidget

from core.handwriting.red_ink_removal import RedInkEditorSession
from ui.widgets.canvas_viewer import bgr_to_qimage

EditorTool = Literal["pan", "brush_erase", "brush_restore", "rect_erase", "rect_restore"]


class RedInkEditorCanvas(QGraphicsView):
    """Interactive canvas supporting zoom, pan, brush erase/restore, rect selection, and before/after view."""

    session_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._pixmap_item = QGraphicsPixmapItem()
        self._scene.addItem(self._pixmap_item)

        self._rect_overlay = QGraphicsRectItem()
        self._rect_overlay.setPen(QPen(QColor("#38bdf8"), 2, Qt.PenStyle.DashLine))
        self._rect_overlay.setVisible(False)
        self._scene.addItem(self._rect_overlay)

        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)

        self._session: RedInkEditorSession | None = None
        self._tool: EditorTool = "pan"
        self._brush_radius: int = 12
        self._show_before: bool = False
        self._show_uncertain: bool = True

        self._drawing = False
        self._stroke_points: list[tuple[int, int]] = []
        self._rect_start: QPointF | None = None
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)

    def set_session(self, session: RedInkEditorSession | None) -> None:
        self._session = session
        self.refresh_display(fit=(session is not None))

    def set_tool(self, tool: EditorTool) -> None:
        self._tool = tool
        if tool == "pan":
            self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self.setCursor(Qt.CursorShape.CrossCursor)

    def set_brush_radius(self, radius: int) -> None:
        self._brush_radius = max(2, int(radius))

    def set_show_before(self, show_before: bool) -> None:
        self._show_before = show_before
        self.refresh_display(fit=False)

    def set_show_uncertain(self, show_uncertain: bool) -> None:
        self._show_uncertain = show_uncertain
        self.refresh_display(fit=False)

    def zoom_in(self) -> None:
        self.scale(1.2, 1.2)

    def zoom_out(self) -> None:
        self.scale(1 / 1.2, 1 / 1.2)

    def fit_view(self) -> None:
        if not self._pixmap_item.pixmap().isNull():
            self.fitInView(self._pixmap_item, Qt.AspectRatioMode.KeepAspectRatio)

    def refresh_display(self, fit: bool = False) -> None:
        if self._session is None:
            self._pixmap_item.setPixmap(QPixmap())
            return

        img = (
            self._session.original_bgr.copy()
            if self._show_before
            else self._session.current_bgr.copy()
        )
        if self._show_uncertain and not self._show_before and self._session.uncertain_regions:
            for ux, uy, uw, uh in self._session.uncertain_regions:
                cv2.rectangle(img, (ux, uy), (ux + uw, uy + uh), (0, 165, 255), 2)

        qimg: QImage = bgr_to_qimage(img)
        self._pixmap_item.setPixmap(QPixmap.fromImage(qimg))
        self._scene.setSceneRect(self._pixmap_item.boundingRect())
        if fit:
            self.fit_view()

    def wheelEvent(self, event) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._session is None or self._tool == "pan" or event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        scene_pt = self.mapToScene(event.position().toPoint())
        if self._tool in {"brush_erase", "brush_restore"}:
            self._drawing = True
            self._stroke_points = [(int(scene_pt.x()), int(scene_pt.y()))]
        elif self._tool in {"rect_erase", "rect_restore"}:
            self._drawing = True
            self._rect_start = scene_pt
            self._rect_overlay.setRect(QRectF(scene_pt, scene_pt))
            self._rect_overlay.setVisible(True)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._drawing or self._session is None:
            super().mouseMoveEvent(event)
            return

        scene_pt = self.mapToScene(event.position().toPoint())
        if self._tool in {"brush_erase", "brush_restore"}:
            self._stroke_points.append((int(scene_pt.x()), int(scene_pt.y())))
        elif self._tool in {"rect_erase", "rect_restore"} and self._rect_start is not None:
            rect = QRectF(self._rect_start, scene_pt).normalized()
            self._rect_overlay.setRect(rect)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._drawing or self._session is None or event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return

        self._drawing = False
        scene_pt = self.mapToScene(event.position().toPoint())

        if self._tool == "brush_erase":
            self._session.apply_stroke_points(self._stroke_points, self._brush_radius, "erase_red")
        elif self._tool == "brush_restore":
            self._session.apply_stroke_points(self._stroke_points, self._brush_radius, "restore_original")
        elif self._tool in {"rect_erase", "rect_restore"} and self._rect_start is not None:
            rect = QRectF(self._rect_start, scene_pt).normalized()
            self._rect_overlay.setVisible(False)
            if rect.width() >= 2 and rect.height() >= 2:
                mode = "erase_red" if self._tool == "rect_erase" else "restore_original"
                self._session.apply_region_rect(
                    int(rect.x()), int(rect.y()), int(rect.width()), int(rect.height()), mode
                )

        self._stroke_points.clear()
        self._rect_start = None
        self.refresh_display(fit=False)
        self.session_changed.emit()
