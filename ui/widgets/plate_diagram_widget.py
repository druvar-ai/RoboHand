"""Visual relationship diagram between Printer Bed, Physical Plate, Usable Travel, and Paper/Notebook."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from core.geometry.transforms import nozzle_to_pen_tip_xy
from core.printer.machine_profile import MachineProfile
from ui.theme import get_palette


class PlateRelationshipWidget(QWidget):
    """Renders physical bed, 230x230 wing plate, calibrated travel bounds, paper, and multi-pass zone."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._machine: MachineProfile | None = None
        self._paper_w: float = 173.0
        self._paper_h: float = 210.0
        self._theme_name: str = "light_green"
        self.setMinimumSize(320, 300)

    def set_theme_name(self, theme_name: str) -> None:
        self._theme_name = theme_name
        self.update()

    def set_geometry_state(
        self,
        machine: MachineProfile,
        *,
        paper_width_mm: float | None = None,
        paper_height_mm: float | None = None,
    ) -> None:
        self._machine = machine
        self._paper_w = paper_width_mm if paper_width_mm is not None else machine.paper_width_mm
        self._paper_h = paper_height_mm if paper_height_mm is not None else machine.paper_height_mm
        self.update()

    def paintEvent(self, event) -> None:
        pal = get_palette(self._theme_name)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(pal.canvas_viewport_bg))

        if self._machine is None:
            return

        m = self._machine
        ux0, uy0, ux1, uy1 = m.effective_usable_bounds()
        pen_tl = nozzle_to_pen_tip_xy(ux0, uy0, offset_x_mm=m.pen_offset_x_mm, offset_y_mm=m.pen_offset_y_mm)
        pen_br = nozzle_to_pen_tip_xy(ux1, uy1, offset_x_mm=m.pen_offset_x_mm, offset_y_mm=m.pen_offset_y_mm)
        max_w = max(m.bed_width_mm, m.plate_origin_x_mm + m.plate_x_mm, m.origin_x_mm + self._paper_w, pen_br.x) + 20.0
        max_h = max(m.bed_depth_mm, m.plate_origin_y_mm + m.plate_y_mm, m.origin_y_mm + self._paper_h, pen_br.y) + 20.0

        w, h = self.width(), self.height()
        pad = 24.0
        scale = min((w - 2 * pad) / max(50.0, max_w), (h - 2 * pad - 24.0) / max(50.0, max_h))
        ox = (w - max_w * scale) * 0.5 + 10.0 * scale
        oy = 16.0

        def _rect(x0: float, y0: float, rw: float, rh: float) -> QRectF:
            return QRectF(ox + x0 * scale, oy + y0 * scale, rw * scale, rh * scale)

        # 1. Physical Printer Bed
        bed_r = _rect(0.0, 0.0, m.bed_width_mm, m.bed_depth_mm)
        painter.fillRect(bed_r, QColor(200, 215, 200, 70))
        painter.setPen(QPen(QColor(pal.secondary_text), 1.4, Qt.PenStyle.SolidLine))
        painter.drawRect(bed_r)

        # 2. Physical Wing/Writing Plate (230 x 230 mm)
        plate_r = _rect(m.plate_origin_x_mm, m.plate_origin_y_mm, m.plate_x_mm, m.plate_y_mm)
        painter.fillRect(plate_r, QColor(79, 143, 98, 22))
        painter.setPen(QPen(QColor(pal.primary_accent), 1.6, Qt.PenStyle.DashLine))
        painter.drawRect(plate_r)

        # 3. Reachable Pen-Tip Travel Zone (nozzle usable bounds shifted by signed pen offset)
        travel_r = _rect(pen_tl.x, pen_tl.y, ux1 - ux0, uy1 - uy0)
        painter.fillRect(travel_r, QColor(57, 131, 84, 34))
        painter.setPen(QPen(QColor("#2E7D4F"), 1.6, Qt.PenStyle.SolidLine))
        painter.drawRect(travel_r)

        # 4. Paper / Notebook Sheet
        px0 = m.origin_x_mm + m.paper_start_x_mm
        py0 = m.origin_y_mm + m.paper_start_y_mm
        paper_r = _rect(px0, py0, self._paper_w, self._paper_h)
        painter.fillRect(paper_r, QColor(255, 255, 255, 215))
        painter.setPen(QPen(QColor("#1E3A8A" if pal.name != "dark" else "#93C5FD"), 1.8))
        painter.drawRect(paper_r)

        # Pass 1 boundary if notebook extends past travel span
        span_y = uy1 - uy0
        if self._paper_h > span_y + 0.5:
            split_y_px = oy + (py0 + span_y) * scale
            painter.setPen(QPen(QColor("#B93838"), 1.5, Qt.PenStyle.DashDotLine))
            painter.drawLine(QPointF(paper_r.left(), split_y_px), QPointF(paper_r.right(), split_y_px))
            painter.setPen(QColor("#B93838"))
            painter.drawText(
                QPointF(paper_r.left() + 4, split_y_px - 4),
                f"Pass 1 Limit ({span_y:.0f} mm)",
            )

        # Legend footer
        font = QFont()
        font.setPointSize(8)
        painter.setFont(font)
        painter.setPen(QColor(pal.primary_text))
        legend = (
            f"Bed: {m.bed_width_mm:.0f}×{m.bed_depth_mm:.0f}  |  "
            f"Offset(P-N): ({m.pen_offset_x_mm:+.1f},{m.pen_offset_y_mm:+.1f},{m.pen_offset_z_mm:+.1f})  |  "
            f"Usable: {ux1 - ux0:.0f}×{uy1 - uy0:.0f}  |  "
            f"Sheet: {self._paper_w:.0f}×{self._paper_h:.0f} mm"
        )
        painter.drawText(QRectF(6, h - 22, w - 12, 18), Qt.AlignmentFlag.AlignCenter, legend)
