"""PySide6 G-code Simulator canvas rendering bed, paper, margins, pen-up/pen-down paths, and bounds alerts."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import QWidget

from core.printer.machine_profile import MachineProfile
from core.simulation.simulator import SimulationResult
from ui.theme import get_palette


class GCodeCanvasWidget(QWidget):
    """Interactive simulator canvas displaying exact parsed G-code paths on printer bed."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._sim: SimulationResult | None = None
        self._machine: MachineProfile | None = None
        self._page_index: int = 0
        self._pass_filter: int | None = None
        self._show_pen_up: bool = True
        self._theme_name: str = "light_green"
        self._zoom: float = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._last_mouse: QPointF | None = None
        self.setMinimumSize(400, 440)

    def set_theme_name(self, theme_name: str) -> None:
        self._theme_name = theme_name
        self.update()

    def set_simulation(
        self,
        sim: SimulationResult | None,
        machine: MachineProfile | None,
        page_index: int = 0,
        pass_filter: int | None = None,
    ) -> None:
        self._sim = sim
        self._machine = machine
        self._page_index = page_index
        self._pass_filter = pass_filter
        self.update()

    def set_page_index(self, page_index: int) -> None:
        self._page_index = page_index
        self.update()

    def set_pass_filter(self, pass_index: int | None) -> None:
        self._pass_filter = pass_index
        self.update()

    def set_show_pen_up(self, show: bool) -> None:
        self._show_pen_up = show
        self.update()

    def zoom_in(self) -> None:
        self._zoom = min(10.0, self._zoom * 1.2)
        self.update()

    def zoom_out(self) -> None:
        self._zoom = max(0.25, self._zoom / 1.2)
        self.update()

    def reset_view(self) -> None:
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self._zoom = max(0.25, min(10.0, self._zoom * factor))
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._last_mouse = event.position()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._last_mouse is not None:
            self._pan += event.position() - self._last_mouse
            self._last_mouse = event.position()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._last_mouse = None

    def paintEvent(self, event) -> None:
        pal = get_palette(self._theme_name)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(pal.canvas_viewport_bg))

        if self._sim is None or self._machine is None:
            painter.setPen(QColor(pal.secondary_text))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Generate G-code to simulate printer motion.")
            return

        m = self._machine
        w, h = self.width(), self.height()
        pad = 28.0
        scale = min((w - 2 * pad) / m.bed_width_mm, (h - 2 * pad) / m.bed_depth_mm) * self._zoom
        bx0 = (w - m.bed_width_mm * scale) * 0.5 + self._pan.x()
        by0 = (h - m.bed_depth_mm * scale) * 0.5 + self._pan.y()

        def to_px(x_mm: float, y_mm: float) -> QPointF:
            # Machine bed Y=0 is at the front (bottom of screen), Y=bed_depth at rear (top of screen)
            return QPointF(bx0 + x_mm * scale, by0 + (m.bed_depth_mm - y_mm) * scale)

        # Printer bed outline
        bed_rect = QRectF(bx0, by0, m.bed_width_mm * scale, m.bed_depth_mm * scale)
        painter.fillRect(bed_rect, QColor(pal.sidebar_bg))
        painter.setPen(QPen(QColor(pal.border), 1.5))
        painter.drawRect(bed_rect)

        # Effective usable writing bounds (considering calibration & safety margin)
        ux0, uy0, ux1, uy1 = m.effective_usable_bounds()
        u_tl = to_px(ux0, uy1)
        u_br = to_px(ux1, uy0)
        usable_rect = QRectF(u_tl, u_br)
        painter.setPen(QPen(QColor(pal.success), 1.4, Qt.PenStyle.DashLine))
        painter.drawRect(usable_rect)

        # Paper footprint
        px0 = m.origin_x_mm + m.pen_offset_x_mm
        py0 = m.origin_y_mm + m.pen_offset_y_mm
        p_tl = to_px(px0, py0 + m.paper_height_mm)
        p_br = to_px(px0 + m.paper_width_mm, py0)
        paper_rect = QRectF(p_tl, p_br)
        painter.fillRect(paper_rect, QColor(pal.canvas_paper_bg))
        painter.setPen(QPen(QColor(pal.secondary_accent), 1.2))
        painter.drawRect(paper_rect)

        # Segments for selected page (and optional pass filter)
        segs = self._sim.segments_for_page(self._page_index)
        if self._pass_filter is not None:
            segs = [s for s in segs if s.pass_index == self._pass_filter]
        for seg in segs:
            p0 = to_px(seg.x0, seg.y0)
            p1 = to_px(seg.x1, seg.y1)
            if seg.out_of_bounds:
                painter.setPen(QPen(QColor(pal.error), 2.2))
                painter.drawLine(p0, p1)
            elif seg.is_pen_down:
                painter.setPen(QPen(QColor(pal.canvas_stroke_ink), max(1.1, 0.45 * scale), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(p0, p1)
            elif self._show_pen_up:
                pu = QColor(pal.canvas_pen_up)
                pu.setAlpha(150)
                painter.setPen(QPen(pu, 0.9, Qt.PenStyle.DotLine))
                painter.drawLine(p0, p1)
