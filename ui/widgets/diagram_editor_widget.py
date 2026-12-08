"""Interactive vector diagram editor & reconstructed pen trajectory preview widget."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import QWidget

from core.diagram.diagram_models import BBox, DetectedDiagram, DrawingDiagramBlock
from ui.theme import get_palette


class DiagramVectorCanvas(QWidget):
    """Displays vectorized diagram pen paths with pick/drag/resize, snap guides, and pen-up preview."""

    component_selected = Signal(str, str)  # (kind: "shape"|"label"|"connector", component_id)
    component_moved = Signal(str, str, float, float)  # (kind, id, norm_dx, norm_dy)
    component_resized = Signal(str, str, float, float)  # (kind, id, new_norm_x1, new_norm_y1)
    diagram_transformed = Signal(float, float, float)  # (offset_x_mm, offset_y_mm, scale)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._diagram: DetectedDiagram | None = None
        self._vector_block: DrawingDiagramBlock | None = None
        self._selected_kind: str = ""
        self._selected_id: str = ""
        self._edit_mode: str = "page_placement"  # "page_placement" | "components"
        self._snap_enabled: bool = True
        self._show_pen_up: bool = True
        self._theme_name: str = "light_green"

        self._paper_w: float = 173.0
        self._paper_h: float = 210.0
        self._margin_l: float = 12.0
        self._margin_t: float = 14.0
        self._margin_r: float = 12.0
        self._margin_b: float = 14.0

        self._zoom: float = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._drag_mode: str = ""  # "pan" | "move" | "resize" | "diag_move" | "diag_resize"
        self._drag_start_px = QPointF(0.0, 0.0)
        self._drag_last_px = QPointF(0.0, 0.0)
        self._live_ghost_norm: BBox | None = None
        self._live_diag_delta_mm: tuple[float, float, float] | None = None  # (dx_mm, dy_mm, new_scale)
        self._active_guides: list[tuple[str, float]] = []
        self.setMinimumSize(360, 320)

    def set_theme_name(self, theme_name: str) -> None:
        self._theme_name = theme_name
        self.update()

    def set_edit_mode(self, mode: str) -> None:
        self._edit_mode = mode if mode in {"page_placement", "components"} else "page_placement"
        self._live_ghost_norm = None
        self._live_diag_delta_mm = None
        self._active_guides.clear()
        self.update()

    def set_snap_to_guides(self, enabled: bool) -> None:
        self._snap_enabled = bool(enabled)

    def set_show_pen_up(self, show: bool) -> None:
        self._show_pen_up = bool(show)
        self.update()

    def set_page_frame(
        self,
        paper_w_mm: float,
        paper_h_mm: float,
        margin_l: float,
        margin_t: float,
        margin_r: float,
        margin_b: float,
    ) -> None:
        self._paper_w = max(30.0, paper_w_mm)
        self._paper_h = max(30.0, paper_h_mm)
        self._margin_l = margin_l
        self._margin_t = margin_t
        self._margin_r = margin_r
        self._margin_b = margin_b
        self.update()

    def set_data(self, diagram: DetectedDiagram | None, block: DrawingDiagramBlock | None) -> None:
        self._diagram = diagram
        self._vector_block = block
        self._live_ghost_norm = None
        self._live_diag_delta_mm = None
        self.update()

    def set_selection(self, kind: str, comp_id: str) -> None:
        self._selected_kind = kind
        self._selected_id = comp_id
        self.update()

    def zoom_in(self) -> None:
        self._zoom = min(8.0, self._zoom * 1.2)
        self.update()

    def zoom_out(self) -> None:
        self._zoom = max(0.3, self._zoom / 1.2)
        self.update()

    def reset_view(self) -> None:
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self.update()

    def _canvas_frame(self) -> tuple[float, float, float, float]:
        """Return (ox, oy, draw_w, draw_h) in widget pixel coordinates."""
        w, h = self.width(), self.height()
        pad = 24.0
        if self._edit_mode == "page_placement":
            bw, bh = self._paper_w, self._paper_h
        elif self._vector_block is not None:
            bw = max(10.0, self._vector_block.bbox_mm.width)
            bh = max(10.0, self._vector_block.bbox_mm.height)
        elif self._diagram is not None:
            bw = max(10.0, self._diagram.page_bbox_pt.width)
            bh = max(10.0, self._diagram.page_bbox_pt.height)
        else:
            bw, bh = 100.0, 60.0
        scale = min((w - 2 * pad) / bw, (h - 2 * pad) / bh) * self._zoom
        dw, dh = bw * scale, bh * scale
        ox = (w - dw) * 0.5 + self._pan.x()
        oy = (h - dh) * 0.5 + self._pan.y()
        return ox, oy, dw, dh

    def _diagram_page_rect_mm(self) -> tuple[float, float, float, float]:
        """Compute diagram placement box (x0, y0, w, h) in page mm inside margins."""
        if self._diagram is None or self._vector_block is None:
            return (self._margin_l, self._margin_t, 80.0, 60.0)
        uw = max(20.0, self._paper_w - self._margin_l - self._margin_r)
        uh = max(20.0, self._paper_h - self._margin_t - self._margin_b)
        bw = self._vector_block.bbox_mm.width
        bh = self._vector_block.bbox_mm.height
        x0 = self._margin_l + max(0.0, (uw - bw) * 0.5) + self._diagram.offset_x_mm
        y0 = self._margin_t + max(0.0, (uh - bh) * 0.15) + self._diagram.offset_y_mm
        x0 = max(self._margin_l, min(self._paper_w - self._margin_r - bw, x0))
        y0 = max(self._margin_t, min(self._paper_h - self._margin_b - bh, y0))
        return (x0, y0, bw, bh)

    def _px_to_norm(self, px: QPointF) -> tuple[float, float]:
        ox, oy, dw, dh = self._canvas_frame()
        return ((px.x() - ox) / max(1.0, dw), (px.y() - oy) / max(1.0, dh))

    def wheelEvent(self, event: QWheelEvent) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self._zoom = max(0.3, min(8.0, self._zoom * factor))
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._diagram is None:
            return
        pos = event.position()

        if self._edit_mode == "page_placement" and self._vector_block is not None:
            ox, oy, dw, dh = self._canvas_frame()
            px_scale = dw / self._paper_w
            dx0, dy0, dbw, dbh = self._diagram_page_rect_mm()
            diag_rect = QRectF(ox + dx0 * px_scale, oy + dy0 * px_scale, dbw * px_scale, dbh * px_scale)
            hx, hy = diag_rect.right(), diag_rect.bottom()
            if abs(pos.x() - hx) <= 10 and abs(pos.y() - hy) <= 10:
                self._drag_mode = "diag_resize"
                self._drag_start_px = pos
                self._drag_last_px = pos
                return
            if diag_rect.adjusted(-6, -6, 6, 6).contains(pos):
                self._drag_mode = "diag_move"
                self._drag_start_px = pos
                self._drag_last_px = pos
                return
            self._drag_mode = "pan"
            self._drag_last_px = pos
            return

        nx, ny = self._px_to_norm(pos)
        sel_bbox = self._get_selected_bbox()
        if sel_bbox is not None:
            ox, oy, dw, dh = self._canvas_frame()
            hx = ox + sel_bbox.x1 * dw
            hy = oy + sel_bbox.y1 * dh
            if abs(pos.x() - hx) <= 10 and abs(pos.y() - hy) <= 10:
                self._drag_mode = "resize"
                self._drag_start_px = pos
                self._drag_last_px = pos
                return

        for lbl in self._diagram.active_labels():
            if lbl.bbox.contains_point(nx, ny, margin=0.018):
                self._selected_kind, self._selected_id = "label", lbl.id
                self.component_selected.emit("label", lbl.id)
                self._drag_mode = "move"
                self._drag_start_px = pos
                self._drag_last_px = pos
                self.update()
                return

        hits = [sh for sh in self._diagram.active_shapes() if sh.bbox.contains_point(nx, ny, margin=0.018)]
        if hits:
            hits.sort(key=lambda s: s.bbox.area)
            sh = hits[0]
            self._selected_kind, self._selected_id = "shape", sh.id
            self.component_selected.emit("shape", sh.id)
            self._drag_mode = "move"
            self._drag_start_px = pos
            self._drag_last_px = pos
            self.update()
            return

        self._drag_mode = "pan"
        self._drag_last_px = pos

    def _compute_snapped_diag_delta(self, pos: QPointF) -> tuple[float, float]:
        ox, oy, dw, _ = self._canvas_frame()
        px_scale = dw / self._paper_w
        dx_mm = (pos.x() - self._drag_start_px.x()) / max(1e-3, px_scale)
        dy_mm = (pos.y() - self._drag_start_px.y()) / max(1e-3, px_scale)

        dx0, dy0, dbw, dbh = self._diagram_page_rect_mm()
        target_x = dx0 + dx_mm
        target_y = dy0 + dy_mm
        self._active_guides.clear()

        if self._snap_enabled:
            center_x = self._margin_l + (self._paper_w - self._margin_l - self._margin_r) * 0.5
            center_y = self._margin_t + (self._paper_h - self._margin_t - self._margin_b) * 0.5
            tol = 3.5
            if abs((target_x + dbw * 0.5) - center_x) < tol:
                target_x = center_x - dbw * 0.5
                self._active_guides.append(("v", center_x))
            elif abs(target_x - self._margin_l) < tol:
                target_x = self._margin_l
                self._active_guides.append(("v", self._margin_l))
            if abs((target_y + dbh * 0.5) - center_y) < tol:
                target_y = center_y - dbh * 0.5
                self._active_guides.append(("h", center_y))
            elif abs(target_y - self._margin_t) < tol:
                target_y = self._margin_t
                self._active_guides.append(("h", self._margin_t))

        clamped_x = max(self._margin_l, min(self._paper_w - self._margin_r - dbw, target_x))
        clamped_y = max(self._margin_t, min(self._paper_h - self._margin_b - dbh, target_y))
        return (clamped_x - dx0, clamped_y - dy0)

    def _compute_proportional_scale(self, pos: QPointF) -> float:
        if self._diagram is None or self._vector_block is None:
            return 1.0
        ox, oy, dw, _ = self._canvas_frame()
        px_scale = dw / self._paper_w
        dx_mm = (pos.x() - self._drag_start_px.x()) / max(1e-3, px_scale)
        dx0, dy0, dbw, dbh = self._diagram_page_rect_mm()
        desired_w = max(20.0, dbw + dx_mm)
        max_w = max(20.0, self._paper_w - self._margin_r - dx0)
        max_h = max(20.0, self._paper_h - self._margin_b - dy0)
        aspect = dbh / max(1.0, dbw)
        allowed_w = min(max_w, desired_w, max_h / max(0.1, aspect))
        factor = allowed_w / max(1.0, dbw)
        return round(max(0.25, min(2.5, self._diagram.scale * factor)), 3)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._drag_mode:
            return
        pos = event.position()
        if self._drag_mode == "pan":
            self._pan += pos - self._drag_last_px
            self._drag_last_px = pos
            self.update()
            return

        if self._drag_mode == "diag_move" and self._diagram is not None:
            dx_mm, dy_mm = self._compute_snapped_diag_delta(pos)
            self._live_diag_delta_mm = (dx_mm, dy_mm, self._diagram.scale)
            self.update()
            return

        if self._drag_mode == "diag_resize" and self._diagram is not None:
            new_scale = self._compute_proportional_scale(pos)
            self._live_diag_delta_mm = (0.0, 0.0, new_scale)
            self.update()
            return

        ox, oy, dw, dh = self._canvas_frame()
        sel_bbox = self._get_selected_bbox()
        if sel_bbox is None:
            return
        if self._drag_mode == "move":
            dx = (pos.x() - self._drag_start_px.x()) / max(1.0, dw)
            dy = (pos.y() - self._drag_start_px.y()) / max(1.0, dh)
            nx0 = max(0.0, min(1.0 - sel_bbox.width, sel_bbox.x0 + dx))
            ny0 = max(0.0, min(1.0 - sel_bbox.height, sel_bbox.y0 + dy))
            self._live_ghost_norm = BBox(x0=nx0, y0=ny0, x1=nx0 + sel_bbox.width, y1=ny0 + sel_bbox.height)
            self.update()
        elif self._drag_mode == "resize":
            nx, ny = self._px_to_norm(pos)
            nx1 = max(sel_bbox.x0 + 0.04, min(1.0, nx))
            ny1 = max(sel_bbox.y0 + 0.04, min(1.0, ny))
            self._live_ghost_norm = BBox(x0=sel_bbox.x0, y0=sel_bbox.y0, x1=nx1, y1=ny1)
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._drag_mode or event.button() != Qt.MouseButton.LeftButton:
            self._drag_mode = ""
            return
        pos = event.position()
        ox, oy, dw, dh = self._canvas_frame()

        if self._drag_mode == "diag_move" and self._diagram is not None:
            dx_mm, dy_mm = self._compute_snapped_diag_delta(pos)
            self._live_diag_delta_mm = None
            self._active_guides.clear()
            if abs(dx_mm) > 0.3 or abs(dy_mm) > 0.3:
                self.diagram_transformed.emit(
                    round(self._diagram.offset_x_mm + dx_mm, 2),
                    round(self._diagram.offset_y_mm + dy_mm, 2),
                    self._diagram.scale,
                )
        elif self._drag_mode == "diag_resize" and self._diagram is not None:
            new_scale = self._compute_proportional_scale(pos)
            self._live_diag_delta_mm = None
            if abs(new_scale - self._diagram.scale) > 0.01:
                self.diagram_transformed.emit(
                    self._diagram.offset_x_mm,
                    self._diagram.offset_y_mm,
                    new_scale,
                )
        elif self._drag_mode == "move" and self._selected_id:
            dx = (pos.x() - self._drag_start_px.x()) / max(1.0, dw)
            dy = (pos.y() - self._drag_start_px.y()) / max(1.0, dh)
            self._live_ghost_norm = None
            if abs(dx) > 0.005 or abs(dy) > 0.005:
                self.component_moved.emit(self._selected_kind, self._selected_id, dx, dy)
        elif self._drag_mode == "resize" and self._selected_id:
            nx, ny = self._px_to_norm(pos)
            self._live_ghost_norm = None
            self.component_resized.emit(self._selected_kind, self._selected_id, nx, ny)
        self._drag_mode = ""
        self.update()

    def _get_selected_bbox(self) -> BBox | None:
        if self._diagram is None or not self._selected_id:
            return None
        if self._selected_kind == "shape":
            for s in self._diagram.active_shapes():
                if s.id == self._selected_id:
                    return s.bbox
        elif self._selected_kind == "label":
            for l in self._diagram.active_labels():
                if l.id == self._selected_id:
                    return l.bbox
        return None

    def paintEvent(self, event) -> None:
        pal = get_palette(self._theme_name)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(pal.canvas_viewport_bg))

        if self._diagram is None or self._vector_block is None:
            painter.setPen(QColor(pal.secondary_text))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                "Select a detected diagram to inspect & edit its vector pen trajectories.",
            )
            return

        ox, oy, dw, dh = self._canvas_frame()

        if self._edit_mode == "page_placement":
            px_scale = dw / self._paper_w
            paper_rect = QRectF(ox, oy, dw, dh)
            painter.fillRect(paper_rect, QColor(pal.canvas_paper_bg))
            painter.setPen(QPen(QColor(pal.border), 1.6))
            painter.drawRect(paper_rect)

            margin_rect = QRectF(
                ox + self._margin_l * px_scale,
                oy + self._margin_t * px_scale,
                max(0.0, (self._paper_w - self._margin_l - self._margin_r) * px_scale),
                max(0.0, (self._paper_h - self._margin_t - self._margin_b) * px_scale),
            )
            painter.setPen(QPen(QColor(pal.secondary_accent), 1.0, Qt.PenStyle.DashLine))
            painter.drawRect(margin_rect)

            dx0, dy0, dbw, dbh = self._diagram_page_rect_mm()
            ghost_scale = 1.0
            if self._live_diag_delta_mm is not None:
                gdx, gdy, gscale = self._live_diag_delta_mm
                dx0 += gdx
                dy0 += gdy
                ghost_scale = gscale / max(0.05, self._diagram.scale)

            bx0 = self._vector_block.bbox_mm.x0
            by0 = self._vector_block.bbox_mm.y0
            def mm_to_px(x_mm: float, y_mm: float) -> QPointF:
                lx = dx0 + (x_mm - bx0) * ghost_scale
                ly = dy0 + (y_mm - by0) * ghost_scale
                return QPointF(ox + lx * px_scale, oy + ly * px_scale)

            diag_px_rect = QRectF(
                ox + dx0 * px_scale,
                oy + dy0 * px_scale,
                dbw * ghost_scale * px_scale,
                dbh * ghost_scale * px_scale,
            )

            # Snap guides
            if self._active_guides:
                painter.setPen(QPen(QColor(pal.warning), 1.1, Qt.PenStyle.DotLine))
                for axis, pos_mm in self._active_guides:
                    if axis == "v":
                        gx = ox + pos_mm * px_scale
                        painter.drawLine(QPointF(gx, margin_rect.top()), QPointF(gx, margin_rect.bottom()))
                    else:
                        gy = oy + pos_mm * px_scale
                        painter.drawLine(QPointF(margin_rect.left(), gy), QPointF(margin_rect.right(), gy))
        else:
            sheet = QRectF(ox, oy, dw, dh)
            painter.fillRect(sheet, QColor(pal.canvas_paper_bg))
            painter.setPen(QPen(QColor(pal.border), 1.5))
            painter.drawRect(sheet)
            bx0 = self._vector_block.bbox_mm.x0
            by0 = self._vector_block.bbox_mm.y0
            bw_mm = max(1.0, self._vector_block.bbox_mm.width)
            bh_mm = max(1.0, self._vector_block.bbox_mm.height)
            def mm_to_px(x_mm: float, y_mm: float) -> QPointF:
                return QPointF(ox + ((x_mm - bx0) / bw_mm) * dw, oy + ((y_mm - by0) / bh_mm) * dh)
            diag_px_rect = sheet

        # Separate Pen-Up Travel (Orange Dotted)
        all_strokes = self._vector_block.all_strokes()
        if self._show_pen_up and len(all_strokes) > 1:
            pen_up_col = QColor(pal.canvas_pen_up)
            pen_up_col.setAlpha(155)
            painter.setPen(QPen(pen_up_col, 1.0, Qt.PenStyle.DotLine))
            for prev, curr in zip(all_strokes, all_strokes[1:]):
                if prev.points and curr.points:
                    painter.drawLine(
                        mm_to_px(prev.points[-1].x, prev.points[-1].y),
                        mm_to_px(curr.points[0].x, curr.points[0].y),
                    )

        # Draw outline-only strokes (shapes, connectors, handwritten labels)
        shape_pen = QPen(QColor(pal.canvas_diagram_ink), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        conn_pen = QPen(QColor(pal.primary_accent), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        lbl_pen = QPen(QColor(pal.canvas_stroke_ink), 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)

        for stroke in self._vector_block.shape_strokes:
            painter.setPen(shape_pen)
            for a, b in zip(stroke.points, stroke.points[1:]):
                painter.drawLine(mm_to_px(a.x, a.y), mm_to_px(b.x, b.y))

        for stroke in self._vector_block.connector_strokes:
            painter.setPen(conn_pen)
            for a, b in zip(stroke.points, stroke.points[1:]):
                painter.drawLine(mm_to_px(a.x, a.y), mm_to_px(b.x, b.y))

        for stroke in self._vector_block.label_strokes:
            painter.setPen(lbl_pen)
            for a, b in zip(stroke.points, stroke.points[1:]):
                painter.drawLine(mm_to_px(a.x, a.y), mm_to_px(b.x, b.y))

        # Selection handles around whole diagram (page_placement) or selected component (components)
        if self._edit_mode == "page_placement":
            painter.setPen(QPen(QColor(pal.primary_accent), 1.6, Qt.PenStyle.DashLine))
            painter.drawRect(diag_px_rect)
            for cx, cy in (
                (diag_px_rect.left(), diag_px_rect.top()),
                (diag_px_rect.right(), diag_px_rect.top()),
                (diag_px_rect.left(), diag_px_rect.bottom()),
            ):
                painter.fillRect(QRectF(cx - 4, cy - 4, 8, 8), QColor(pal.secondary_accent))
            # Primary proportional resize corner handle
            painter.fillRect(
                QRectF(diag_px_rect.right() - 6, diag_px_rect.bottom() - 6, 12, 12),
                QColor(pal.primary_accent),
            )
        else:
            sel_bbox = self._live_ghost_norm or self._get_selected_bbox()
            if sel_bbox is not None:
                r = QRectF(
                    ox + sel_bbox.x0 * dw,
                    oy + sel_bbox.y0 * dh,
                    sel_bbox.width * dw,
                    sel_bbox.height * dh,
                )
                painter.setPen(QPen(QColor(pal.warning), 1.8, Qt.PenStyle.DashLine))
                painter.drawRect(r)
                painter.fillRect(QRectF(r.right() - 5, r.bottom() - 5, 10, 10), QColor(pal.primary_accent))
