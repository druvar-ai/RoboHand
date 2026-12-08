"""Live paper layout preview widget for Page Configuration."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from core.handwriting.page_config import PageConfig
from ui.theme import get_palette


class PageConfigPreviewWidget(QWidget):
    """Draws a scaled live preview of paper boundaries, margins, ruled lines, and layout zones."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = PageConfig()
        self._included_diagrams: int = 0
        self._reserved_diagrams: int = 0
        self._usable_travel_y_mm: float = 200.0
        self._overlap_mm: float = 6.0
        self._pass_count: int = 1
        self._theme_name: str = "light_green"
        self.setMinimumSize(280, 320)

    def set_config(
        self,
        config: PageConfig,
        *,
        included_diagrams: int = 0,
        reserved_diagrams: int = 0,
        usable_travel_y_mm: float = 200.0,
        overlap_mm: float = 6.0,
        pass_count: int = 1,
    ) -> None:
        self._config = config.model_copy(deep=True)
        self._included_diagrams = included_diagrams
        self._reserved_diagrams = reserved_diagrams
        self._usable_travel_y_mm = usable_travel_y_mm
        self._overlap_mm = overlap_mm
        self._pass_count = pass_count
        self.update()

    def set_theme_name(self, theme_name: str) -> None:
        self._theme_name = theme_name
        self.update()

    def paintEvent(self, event) -> None:
        pal = get_palette(self._theme_name)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(pal.canvas_viewport_bg))

        pw, ph = self._config.effective_dimensions()
        w, h = self.width(), self.height()
        pad = 28.0
        scale = min((w - 2 * pad) / pw, (h - 2 * pad) / ph)

        ox = (w - pw * scale) * 0.5
        oy = (h - ph * scale) * 0.5

        # Drop shadow + paper sheet
        shadow_rect = QRectF(ox + 4, oy + 4, pw * scale, ph * scale)
        painter.fillRect(shadow_rect, QColor(0, 0, 0, 22))
        paper_rect = QRectF(ox, oy, pw * scale, ph * scale)
        painter.fillRect(paper_rect, QColor(pal.canvas_paper_bg))
        painter.setPen(QPen(QColor(pal.border), 1.6))
        painter.drawRect(paper_rect)

        # Margins box (usable area)
        x0, y0, x1, y1 = self._config.usable_box()
        usable_rect = QRectF(
            ox + x0 * scale,
            oy + y0 * scale,
            max(0.0, (x1 - x0) * scale),
            max(0.0, (y1 - y0) * scale),
        )
        painter.setPen(QPen(QColor(pal.secondary_accent), 1.1, Qt.PenStyle.DashLine))
        painter.drawRect(usable_rect)

        # Ruled lines or unruled spacing hint
        if self._config.paper_type == "ruled":
            baselines = self._config.ruled_baseline_positions()
            rule_col = QColor("#7EA996") if self._config.draw_ruled_lines else QColor("#A5C5B5")
            pen_style = Qt.PenStyle.SolidLine if self._config.draw_ruled_lines else Qt.PenStyle.DashLine
            painter.setPen(QPen(rule_col, 1.0, pen_style))
            for y_mm in baselines:
                py = oy + y_mm * scale
                painter.drawLine(QPointF(usable_rect.left(), py), QPointF(usable_rect.right(), py))

            # Sample handwriting baseline mock strokes on top 4 ruled lines
            painter.setPen(QPen(QColor(pal.canvas_stroke_ink), 1.2))
            cap_px = min(self._config.scaled_writing_size_mm(), self._config.rule_spacing_mm * 0.85) * scale
            for y_mm in baselines[:4]:
                py = oy + y_mm * scale
                seg_w = usable_rect.width() * 0.72
                painter.drawLine(
                    QPointF(usable_rect.left() + 4, py - cap_px * 0.35),
                    QPointF(usable_rect.left() + 4 + seg_w, py - cap_px * 0.35),
                )
        else:
            # Unruled sample text rows
            y_mm = y0 + self._config.scaled_writing_size_mm() + 2.0
            step = self._config.unruled_line_spacing_mm
            painter.setPen(QPen(QColor(pal.canvas_stroke_ink), 1.2))
            rows = 0
            while y_mm <= y1 - 4.0 and rows < 6:
                py = oy + y_mm * scale
                seg_w = usable_rect.width() * (0.78 if rows % 2 == 0 else 0.62)
                painter.drawLine(QPointF(usable_rect.left() + 4, py), QPointF(usable_rect.left() + 4 + seg_w, py))
                y_mm += step
                rows += 1

        # Approximate diagram placeholder box if any included or reserved diagrams exist
        if self._included_diagrams > 0 or self._reserved_diagrams > 0:
            box_h = min(usable_rect.height() * 0.28, 42.0 * scale)
            box_w = min(usable_rect.width() * 0.8, 100.0 * scale)
            diag_rect = QRectF(
                usable_rect.left() + (usable_rect.width() - box_w) * 0.5,
                usable_rect.bottom() - box_h - 4.0,
                box_w,
                box_h,
            )
            if self._included_diagrams > 0:
                painter.setPen(QPen(QColor(pal.primary_accent), 1.2))
                painter.fillRect(diag_rect, QColor(79, 143, 98, 25))
                painter.drawRect(diag_rect)
                painter.drawText(diag_rect, Qt.AlignmentFlag.AlignCenter, f"{self._included_diagrams} Diagram(s)")
            elif self._reserved_diagrams > 0:
                painter.setPen(QPen(QColor(pal.warning), 1.2, Qt.PenStyle.DashDotLine))
                painter.fillRect(diag_rect, QColor(183, 129, 53, 22))
                painter.drawRect(diag_rect)
                painter.drawText(diag_rect, Qt.AlignmentFlag.AlignCenter, f"{self._reserved_diagrams} Blank Space")

        # Pass boundary overlay & registration marks when multi-pass Y repositioning is active
        if self._pass_count > 1 and self._usable_travel_y_mm < ph - 0.5:
            split_y = oy + self._usable_travel_y_mm * scale
            ov_h = min(self._overlap_mm * scale, self._usable_travel_y_mm * scale * 0.25)
            overlap_rect = QRectF(paper_rect.left(), split_y - ov_h, paper_rect.width(), ov_h)
            painter.fillRect(overlap_rect, QColor(183, 129, 53, 38))
            painter.setPen(QPen(QColor("#B93838"), 1.4, Qt.PenStyle.DashDotLine))
            painter.drawLine(QPointF(paper_rect.left(), split_y), QPointF(paper_rect.right(), split_y))
            # Physical registration crosshair ticks at pass split
            for rx in (paper_rect.left() + 6, paper_rect.right() - 6):
                painter.drawLine(QPointF(rx - 4, split_y), QPointF(rx + 4, split_y))
                painter.drawLine(QPointF(rx, split_y - 4), QPointF(rx, split_y + 4))
            painter.setPen(QColor("#B93838"))
            painter.drawText(QPointF(paper_rect.left() + 8, split_y - ov_h - 4), f"Pass 1 End ({self._pass_count} passes)")

        # Dimensions footer label on viewport
        painter.setPen(QColor(pal.secondary_text))
        font = QFont()
        font.setPointSize(8)
        painter.setFont(font)
        usable_w, usable_h = self._config.usable_writing_area()
        footer = (
            f"{self._config.preset} ({pw:.1f} x {ph:.1f} mm, {self._config.orientation.title()})  |  "
            f"Usable: {usable_w:.1f} x {usable_h:.1f} mm  |  "
            f"Passes: {self._pass_count}"
        )
        painter.drawText(QRectF(8, h - 22, w - 16, 18), Qt.AlignmentFlag.AlignCenter, footer)
