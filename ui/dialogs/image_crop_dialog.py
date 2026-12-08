"""Interactive image crop dialog for individual handwriting sample cleanup."""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ui.widgets.canvas_viewer import bgr_to_qimage


class _CropCanvas(QWidget):
    def __init__(self, bgr: np.ndarray, initial_rect: tuple[int, int, int, int] | None = None, parent=None) -> None:
        super().__init__(parent)
        self._pixmap = QPixmap.fromImage(bgr_to_qimage(bgr))
        self._img_h, self._img_w = bgr.shape[:2]
        self._rect = (
            list(initial_rect)
            if initial_rect is not None
            else [0, 0, self._img_w, self._img_h]
        )
        self._dragging = False
        self._drag_start = QPointF(0.0, 0.0)
        self._scale = 1.0
        self._ox = 0.0
        self._oy = 0.0
        self.setMinimumSize(420, 320)

    def current_rect(self) -> tuple[int, int, int, int]:
        x = max(0, min(self._img_w - 16, int(self._rect[0])))
        y = max(0, min(self._img_h - 16, int(self._rect[1])))
        w = max(16, min(self._img_w - x, int(self._rect[2])))
        h = max(16, min(self._img_h - y, int(self._rect[3])))
        return (x, y, w, h)

    def set_rect(self, x: int, y: int, w: int, h: int) -> None:
        self._rect = [x, y, w, h]
        self.update()

    def _to_img_coords(self, pos: QPointF) -> tuple[int, int]:
        ix = int(round((pos.x() - self._ox) / max(1e-4, self._scale)))
        iy = int(round((pos.y() - self._oy) / max(1e-4, self._scale)))
        return max(0, min(self._img_w, ix)), max(0, min(self._img_h, iy))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._drag_start = event.position()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            x0, y0 = self._to_img_coords(self._drag_start)
            x1, y1 = self._to_img_coords(event.position())
            nx, ny = min(x0, x1), min(y0, y1)
            nw, nh = max(16, abs(x1 - x0)), max(16, abs(y1 - y0))
            self._rect = [nx, ny, nw, nh]
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#E7F2E5"))
        w, h = self.width(), self.height()
        pad = 12.0
        self._scale = min((w - 2 * pad) / max(1, self._img_w), (h - 2 * pad) / max(1, self._img_h))
        self._ox = (w - self._img_w * self._scale) * 0.5
        self._oy = (h - self._img_h * self._scale) * 0.5

        dest = QRectF(self._ox, self._oy, self._img_w * self._scale, self._img_h * self._scale)
        painter.drawPixmap(dest, self._pixmap, QRectF(0, 0, self._img_w, self._img_h))

        rx, ry, rw, rh = self.current_rect()
        sel = QRectF(
            self._ox + rx * self._scale,
            self._oy + ry * self._scale,
            rw * self._scale,
            rh * self._scale,
        )
        painter.setPen(QPen(QColor("#4F8F62"), 2.0, Qt.PenStyle.SolidLine))
        painter.fillRect(sel, QColor(79, 143, 98, 40))
        painter.drawRect(sel)


class ImageCropDialog(QDialog):
    """Modal dialog allowing mouse-drag or numeric crop of a sample image."""

    def __init__(
        self,
        bgr: np.ndarray,
        initial_crop: tuple[int, int, int, int] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Crop Handwriting Sample Region")
        self.resize(620, 480)
        h, w = bgr.shape[:2]

        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Drag a rectangle over the handwriting region to keep, or adjust coordinates below:"))
        self._canvas = _CropCanvas(bgr, initial_crop, self)
        lay.addWidget(self._canvas, 1)

        ctrl = QHBoxLayout()
        init = self._canvas.current_rect()
        self.sp_x = self._spin(0, w - 16, init[0], "X: ")
        self.sp_y = self._spin(0, h - 16, init[1], "Y: ")
        self.sp_w = self._spin(16, w, init[2], "W: ")
        self.sp_h = self._spin(16, h, init[3], "H: ")
        for sp in (self.sp_x, self.sp_y, self.sp_w, self.sp_h):
            sp.valueChanged.connect(self._sync_to_canvas)
            ctrl.addWidget(sp)

        rst_btn = QPushButton("Reset Full Image")
        rst_btn.setProperty("secondary", True)
        rst_btn.clicked.connect(lambda: self._reset_full(w, h))
        ctrl.addWidget(rst_btn)
        lay.addLayout(ctrl)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _spin(self, lo: int, hi: int, val: int, prefix: str) -> QSpinBox:
        sp = QSpinBox()
        sp.setRange(lo, max(lo + 1, hi))
        sp.setValue(val)
        sp.setPrefix(prefix)
        return sp

    def _sync_to_canvas(self) -> None:
        self._canvas.set_rect(self.sp_x.value(), self.sp_y.value(), self.sp_w.value(), self.sp_h.value())

    def _reset_full(self, w: int, h: int) -> None:
        self.sp_x.setValue(0)
        self.sp_y.setValue(0)
        self.sp_w.setValue(w)
        self.sp_h.setValue(h)

    def crop_rect(self) -> tuple[int, int, int, int]:
        return self._canvas.current_rect()
