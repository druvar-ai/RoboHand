"""Interactive vector document canvas with QPixmap caching, QPainterPath batching, dirty-region drag, and snapping."""

from __future__ import annotations

import json
import time

from PySide6.QtCore import QMimeData, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDrag,
    QDragEnterEvent,
    QDropEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from core.diagram.diagram_models import BBox, DrawingPage
from core.geometry.strokes import PageTrajectories, VectorStroke
from ui.theme import get_palette

DIAGRAM_MIME_TYPE = "application/x-handwrite-diagram"


def build_strokes_painter_path(strokes: list[VectorStroke]) -> QPainterPath:
    """Compile a sequence of VectorStrokes into a native C++ QPainterPath in millimeter coordinates."""
    path = QPainterPath()
    for st in strokes:
        pts = st.points
        if len(pts) < 2:
            continue
        path.moveTo(pts[0].x, pts[0].y)
        for pt in pts[1:]:
            path.lineTo(pt.x, pt.y)
    return path


def build_pen_up_painter_path(strokes: list[VectorStroke]) -> QPainterPath:
    """Compile pen-up rapid travel transitions between consecutive strokes in millimeter coordinates."""
    path = QPainterPath()
    for prev, curr in zip(strokes, strokes[1:]):
        if prev.points and curr.points:
            a, b = prev.points[-1], curr.points[0]
            path.moveTo(a.x, a.y)
            path.lineTo(b.x, b.y)
    return path


def _draw_mm_path(
    painter: QPainter,
    path: QPainterPath,
    *,
    origin_x: float,
    origin_y: float,
    scale: float,
    pen: QPen,
) -> None:
    if path.isEmpty():
        return
    # Transform path using C++ QPainter transform so width stays specified in device px or mm cleanly
    painter.save()
    painter.translate(origin_x, origin_y)
    painter.scale(scale, scale)
    scaled_pen = QPen(pen)
    scaled_pen.setWidthF(max(0.05, pen.widthF() / max(1e-3, scale)))
    painter.setPen(scaled_pen)
    painter.drawPath(path)
    painter.restore()


def _find_selected_bbox(
    drawing_page: DrawingPage,
    selected_kind: str,
    selected_id: str,
) -> BBox | None:
    if selected_kind == "text":
        for tb in drawing_page.text_blocks:
            if tb.id == selected_id:
                return tb.bbox_mm
    elif selected_kind == "table":
        for tbl in getattr(drawing_page, "table_blocks", []):
            if tbl.table_id == selected_id:
                return tbl.bbox_mm
    elif selected_kind == "diagram":
        for db in drawing_page.diagram_blocks:
            if db.diagram_id == selected_id:
                return db.bbox_mm
    elif selected_kind == "reserved":
        for rr in drawing_page.reserved_regions:
            if rr.diagram_id == selected_id:
                return rr.bbox_mm
    return None


def render_page_onto_painter(
    painter: QPainter,
    target_rect: QRectF,
    *,
    page: PageTrajectories,
    drawing_page: DrawingPage | None = None,
    theme_name: str = "light_green",
    stroke_thickness_pct: int = 100,
    show_pen_up: bool = False,
    pass_plans: list | None = None,
    active_pass_index: int | None = None,
    selected_kind: str = "",
    selected_id: str = "",
    live_ghost_box: tuple[str, str, BBox] | None = None,
    active_guides: list[tuple[str, float]] | None = None,
    show_selection_handles: bool = True,
    compact_mode: bool = False,
    compiled_hw_path: QPainterPath | None = None,
    compiled_diag_path: QPainterPath | None = None,
    compiled_table_path: QPainterPath | None = None,
    compiled_pen_up_path: QPainterPath | None = None,
    exclude_element: tuple[str, str] | None = None,
) -> tuple[float, float, float]:
    """Render paper, ruled lines, cached vector paths, multi-pass overlays, and selection boxes cleanly.

    Returns (origin_x_px, origin_y_px, px_per_mm).
    """
    pal = get_palette(theme_name)
    pw, ph = page.width_mm, page.height_mm
    pad = 6.0 if compact_mode else 16.0
    scale = min(
        max(0.1, (target_rect.width() - 2 * pad) / max(1.0, pw)),
        max(0.1, (target_rect.height() - 2 * pad) / max(1.0, ph)),
    )
    origin_x = target_rect.left() + (target_rect.width() - pw * scale) * 0.5
    origin_y = target_rect.top() + (target_rect.height() - ph * scale) * 0.5

    # Physical sheet
    paper_rect = QRectF(origin_x, origin_y, pw * scale, ph * scale)
    painter.fillRect(paper_rect, QColor(pal.canvas_paper_bg))
    painter.setPen(QPen(QColor(pal.border), 1.4 if compact_mode else 1.8))
    painter.drawRect(paper_rect)

    # Printable margin frame
    mx = origin_x + page.margin_left_mm * scale
    my = origin_y + page.margin_top_mm * scale
    mw = max(0.0, (pw - page.margin_left_mm - page.margin_right_mm) * scale)
    mh = max(0.0, (ph - page.margin_top_mm - page.margin_bottom_mm) * scale)
    painter.setPen(QPen(QColor(pal.secondary_accent), 0.75 if compact_mode else 1.0, Qt.PenStyle.DashLine))
    painter.drawRect(QRectF(mx, my, mw, mh))

    # Ruled baseline guides
    if getattr(page, "paper_type", "unruled") == "ruled":
        baselines = getattr(page, "ruled_baselines_mm", None) or []
        if baselines:
            rule_color = QColor("#8FB8A4") if pal.name != "dark" else QColor("#4A6B5C")
            rule_color.setAlpha(155)
            painter.setPen(QPen(rule_color, max(0.5, 0.85 if not compact_mode else 0.5), Qt.PenStyle.SolidLine))
            for y_mm in baselines:
                y_px = origin_y + y_mm * scale
                painter.drawLine(QPointF(mx, y_px), QPointF(mx + mw, y_px))

    # Reserved blank regions
    reserved = getattr(page, "reserved_regions_mm", None) or []
    for rx0, ry0, rw, rh in reserved:
        r_rect = QRectF(origin_x + rx0 * scale, origin_y + ry0 * scale, rw * scale, rh * scale)
        painter.setPen(QPen(QColor(pal.warning), 1.0, Qt.PenStyle.DashDotLine))
        painter.fillRect(r_rect, QColor(183, 129, 53, 28))
        painter.drawRect(r_rect)

    # Multi-pass overlay (full/interactive views)
    passes = list(pass_plans or [])
    if not compact_mode and len(passes) > 1:
        for pp in passes:
            y0_p = origin_y + pp.doc_y_start_mm * scale
            y1_p = origin_y + pp.doc_y_end_mm * scale
            is_active = active_pass_index is None or pp.pass_index == active_pass_index
            tint = (
                QColor(79, 143, 98, 18 if pp.pass_index % 2 == 0 else 28)
                if is_active
                else QColor(140, 150, 145, 14)
            )
            painter.fillRect(QRectF(paper_rect.left(), y0_p, paper_rect.width(), max(1.0, y1_p - y0_p)), tint)
            ov0, ov1 = pp.overlap_band_mm
            if ov1 > ov0:
                oy0 = origin_y + ov0 * scale
                oy1 = origin_y + ov1 * scale
                painter.fillRect(
                    QRectF(paper_rect.left(), oy0, paper_rect.width(), max(1.0, oy1 - oy0)),
                    QColor(183, 129, 53, 32),
                )
            painter.setPen(QPen(QColor("#B93838"), 1.2, Qt.PenStyle.DashDotLine))
            for rx_mm, ry_mm in pp.registration_marks_mm:
                rx_px = origin_x + rx_mm * scale
                ry_px = origin_y + ry_mm * scale
                painter.drawLine(QPointF(rx_px - 5, ry_px), QPointF(rx_px + 5, ry_px))
                painter.drawLine(QPointF(rx_px, ry_px - 5), QPointF(rx_px, ry_px + 5))

    # Pen-up travel paths (using QPainterPath)
    if show_pen_up and not compact_mode and len(page.strokes) > 1:
        pen_up_col = QColor(pal.canvas_pen_up)
        pen_up_col.setAlpha(140)
        up_pen = QPen(pen_up_col, 1.0, Qt.PenStyle.DotLine)
        up_path = compiled_pen_up_path or build_pen_up_painter_path(page.strokes)
        _draw_mm_path(painter, up_path, origin_x=origin_x, origin_y=origin_y, scale=scale, pen=up_pen)

    # Strokes rendered via batched C++ QPainterPath (20-50x faster than Python segment loops)
    pen_width = max(0.5 if compact_mode else 0.7, 0.45 * scale * (stroke_thickness_pct / 100.0))
    active_indices: set[int] | None = None
    if len(passes) > 1 and active_pass_index is not None:
        for pp in passes:
            if pp.pass_index == active_pass_index:
                active_indices = set(pp.original_stroke_indices)
                break

    handwriting_pen = QPen(
        QColor(pal.canvas_stroke_ink),
        pen_width,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    muted_col = QColor(pal.secondary_text)
    muted_col.setAlpha(70)
    unprinted_pen = QPen(muted_col, max(0.5, pen_width * 0.8), Qt.PenStyle.DashLine)
    diagram_pen = QPen(
        QColor(pal.canvas_diagram_ink),
        max(0.8 if compact_mode else 1.2, 0.50 * scale),
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )

    if active_indices is not None or exclude_element is not None:
        hw_strokes: list[VectorStroke] = []
        diag_strokes: list[VectorStroke] = []
        muted_strokes: list[VectorStroke] = []

        if exclude_element is not None and drawing_page is not None:
            ex_kind, ex_id = exclude_element
            for tb in drawing_page.text_blocks:
                if ex_kind == "text" and tb.id == ex_id:
                    continue
                hw_strokes.extend(tb.strokes)
            for tbl in getattr(drawing_page, "table_blocks", []):
                if ex_kind == "table" and tbl.table_id == ex_id:
                    continue
                hw_strokes.extend(tbl.all_cell_strokes())
                diag_strokes.extend(tbl.border_strokes)
            for db in drawing_page.diagram_blocks:
                if ex_kind == "diagram" and db.diagram_id == ex_id:
                    continue
                diag_strokes.extend(db.all_strokes())
        else:
            for s_idx, stroke in enumerate(page.strokes):
                if active_indices is not None and s_idx not in active_indices:
                    muted_strokes.append(stroke)
                elif getattr(stroke, "is_diagram", False):
                    diag_strokes.append(stroke)
                else:
                    hw_strokes.append(stroke)

        if muted_strokes:
            _draw_mm_path(
                painter,
                build_strokes_painter_path(muted_strokes),
                origin_x=origin_x,
                origin_y=origin_y,
                scale=scale,
                pen=unprinted_pen,
            )
        if hw_strokes:
            _draw_mm_path(
                painter,
                build_strokes_painter_path(hw_strokes),
                origin_x=origin_x,
                origin_y=origin_y,
                scale=scale,
                pen=handwriting_pen,
            )
        if diag_strokes:
            _draw_mm_path(
                painter,
                build_strokes_painter_path(diag_strokes),
                origin_x=origin_x,
                origin_y=origin_y,
                scale=scale,
                pen=diagram_pen,
            )
    else:
        if compiled_hw_path is None or compiled_diag_path is None:
            hw_list: list[VectorStroke] = []
            dg_list: list[VectorStroke] = []
            for st in page.strokes:
                if getattr(st, "is_diagram", False):
                    dg_list.append(st)
                else:
                    hw_list.append(st)
            hw_path = compiled_hw_path or build_strokes_painter_path(hw_list)
            dg_path = compiled_diag_path or build_strokes_painter_path(dg_list)
        else:
            hw_path = compiled_hw_path
            dg_path = compiled_diag_path

        _draw_mm_path(painter, hw_path, origin_x=origin_x, origin_y=origin_y, scale=scale, pen=handwriting_pen)
        _draw_mm_path(painter, dg_path, origin_x=origin_x, origin_y=origin_y, scale=scale, pen=diagram_pen)
        if compiled_table_path is not None and not compiled_table_path.isEmpty():
            _draw_mm_path(painter, compiled_table_path, origin_x=origin_x, origin_y=origin_y, scale=scale, pen=diagram_pen)

    # Subtle element boundaries + Selection box / Handles / Live ghost / Guides
    if drawing_page is not None:
        if not compact_mode:
            subtle_pen = QPen(QColor(79, 143, 98, 55), 0.9, Qt.PenStyle.DotLine)
            painter.setPen(subtle_pen)
            for db in drawing_page.diagram_blocks:
                r = QRectF(
                    origin_x + db.bbox_mm.x0 * scale,
                    origin_y + db.bbox_mm.y0 * scale,
                    db.bbox_mm.width * scale,
                    db.bbox_mm.height * scale,
                )
                painter.drawRect(r)
            for tbl in getattr(drawing_page, "table_blocks", []):
                r = QRectF(
                    origin_x + tbl.bbox_mm.x0 * scale,
                    origin_y + tbl.bbox_mm.y0 * scale,
                    tbl.bbox_mm.width * scale,
                    tbl.bbox_mm.height * scale,
                )
                painter.drawRect(r)

        if show_selection_handles and selected_kind and selected_id:
            sel_box = _find_selected_bbox(drawing_page, selected_kind, selected_id)
            if sel_box is not None:
                sr = QRectF(
                    origin_x + sel_box.x0 * scale,
                    origin_y + sel_box.y0 * scale,
                    sel_box.width * scale,
                    sel_box.height * scale,
                ).adjusted(-2.0, -2.0, 2.0, 2.0)
                painter.fillRect(sr, QColor(79, 143, 98, 22))
                painter.setPen(QPen(QColor(pal.primary_accent), 1.8 if not compact_mode else 1.4, Qt.PenStyle.DashLine))
                painter.drawRect(sr)

                if not compact_mode:
                    handle_pen = QPen(QColor("#FFFFFF"), 1.0)
                    for pt in (sr.topLeft(), sr.topRight(), sr.bottomLeft()):
                        painter.setPen(handle_pen)
                        painter.setBrush(QColor(pal.primary_accent))
                        painter.drawRect(QRectF(pt.x() - 3.5, pt.y() - 3.5, 7.0, 7.0))
                    br = sr.bottomRight()
                    painter.setPen(QPen(QColor("#FFFFFF"), 1.2))
                    painter.setBrush(
                        QColor(pal.warning if selected_kind in {"diagram", "table"} else pal.primary_accent)
                    )
                    painter.drawRect(QRectF(br.x() - 4.5, br.y() - 4.5, 9.0, 9.0))
                    painter.setBrush(Qt.BrushStyle.NoBrush)

        if live_ghost_box is not None and not compact_mode:
            _, _, gb = live_ghost_box
            gr = QRectF(
                origin_x + gb.x0 * scale,
                origin_y + gb.y0 * scale,
                gb.width * scale,
                gb.height * scale,
            )
            painter.setPen(QPen(QColor(pal.warning), 1.6, Qt.PenStyle.DashDotLine))
            painter.fillRect(gr, QColor(183, 129, 53, 28))
            painter.drawRect(gr)

    if active_guides and not compact_mode:
        painter.setPen(QPen(QColor("#D97706"), 1.1, Qt.PenStyle.DashLine))
        for axis, pos_mm in active_guides:
            if axis == "v":
                gx = origin_x + pos_mm * scale
                painter.drawLine(QPointF(gx, paper_rect.top()), QPointF(gx, paper_rect.bottom()))
            else:
                gy = origin_y + pos_mm * scale
                painter.drawLine(QPointF(paper_rect.left(), gy), QPointF(paper_rect.right(), gy))

    return origin_x, origin_y, scale


class StrokePreviewWidget(QWidget):
    """High-FPS interactive vector handwriting, table & diagram canvas with QPixmap + QPainterPath caching."""

    element_selected = Signal(str, str)  # (kind: ""|"text"|"table"|"diagram"|"reserved", element_id)
    text_moved = Signal(str, float, float)  # (block_id, dx_mm, dy_mm)
    table_moved = Signal(str, float, float)  # (table_id, dx_mm, dy_mm)
    table_resized = Signal(str, float)  # (table_id, new_width_mm)
    diagram_moved = Signal(str, float, float)  # (diagram_id, dx_mm, dy_mm)
    diagram_resized = Signal(str, float)  # (diagram_id, new_width_mm)
    library_diagram_dropped = Signal(str)  # (diagram_uid)
    zoom_changed = Signal(float)

    def __init__(self, parent: QWidget | None = None, *, scroll_sized: bool = False) -> None:
        super().__init__(parent)
        self._page: PageTrajectories | None = None
        self._drawing_page: DrawingPage | None = None
        self._page_index: int = 0
        self._show_pen_up: bool = False
        self._theme_name: str = "light_green"
        self._stroke_thickness_pct: int = 100
        self._pass_plans: list = []
        self._active_pass_index: int | None = None
        self._zoom: float = 1.0
        self._zoom_mode: str = "fit"  # "fit" | "actual" | "custom"
        self._pan_offset = QPointF(0.0, 0.0)
        self._scroll_sized = scroll_sized

        self._selected_kind: str = ""
        self._selected_id: str = ""
        self._snap_enabled: bool = True

        self._drag_mode: str = ""  # "pan" | "move_text" | "move_table" | "resize_table" | "move_diagram" | "resize_diagram"
        self._drag_start_px = QPointF(0.0, 0.0)
        self._drag_last_px = QPointF(0.0, 0.0)
        self._drag_started_qdrag = False
        self._live_ghost_box: tuple[str, str, BBox] | None = None
        self._active_guides: list[tuple[str, float]] = []

        # High-performance caches
        self._content_revision: int = 0
        self._compiled_hw_path: QPainterPath = QPainterPath()
        self._compiled_diag_path: QPainterPath = QPainterPath()
        self._compiled_pen_up_path: QPainterPath = QPainterPath()
        # (kind, id) -> (hw_path_mm, diag_path_mm, orig_bbox_mm)
        self._element_paths: dict[tuple[str, str], tuple[QPainterPath, QPainterPath, BBox]] = {}
        # Front-to-back spatial hit-test list: (kind, id, bbox)
        self._hit_index: list[tuple[str, str, BBox]] = []
        self._other_snap_boxes: list[BBox] = []
        self._snap_box_owner: str = ""

        self._base_cache_pixmap: QPixmap | None = None
        self._base_cache_key: tuple | None = None
        self._last_dirty_rect: QRect | None = None
        self._drag_exclude_key: tuple[str, str] | None = None

        # Telemetry for regression/performance verification
        self._base_cache_hits: int = 0
        self._base_cache_misses: int = 0
        self._last_paint_ms: float = 0.0

        self.setMinimumSize(360, 420)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)

    def compiled_paths_count(self) -> int:
        return len(self._element_paths)

    def _invalidate_pixmap_cache(self) -> None:
        self._base_cache_pixmap = None
        self._base_cache_key = None

    def _rebuild_vector_caches(self) -> None:
        self._content_revision += 1
        self._invalidate_pixmap_cache()
        self._element_paths.clear()
        self._hit_index.clear()
        self._other_snap_boxes.clear()
        self._snap_box_owner = ""

        if self._page is None:
            self._compiled_hw_path = QPainterPath()
            self._compiled_diag_path = QPainterPath()
            self._compiled_pen_up_path = QPainterPath()
            return

        hw_strokes = [s for s in self._page.strokes if not getattr(s, "is_diagram", False)]
        dg_strokes = [s for s in self._page.strokes if getattr(s, "is_diagram", False)]
        self._compiled_hw_path = build_strokes_painter_path(hw_strokes)
        self._compiled_diag_path = build_strokes_painter_path(dg_strokes)
        self._compiled_pen_up_path = build_pen_up_painter_path(self._page.strokes)

        if self._drawing_page is not None:
            # Build front-to-back hit-test list and element stroke caches
            for tbl in reversed(getattr(self._drawing_page, "table_blocks", [])):
                self._hit_index.append(("table", tbl.table_id, tbl.bbox_mm))
                self._element_paths[("table", tbl.table_id)] = (
                    build_strokes_painter_path(tbl.all_cell_strokes()),
                    build_strokes_painter_path(tbl.border_strokes),
                    tbl.bbox_mm,
                )
            for db in reversed(self._drawing_page.diagram_blocks):
                self._hit_index.append(("diagram", db.diagram_id, db.bbox_mm))
                self._element_paths[("diagram", db.diagram_id)] = (
                    QPainterPath(),
                    build_strokes_painter_path(db.all_strokes()),
                    db.bbox_mm,
                )
            for tb in reversed(self._drawing_page.text_blocks):
                self._hit_index.append(("text", tb.id, tb.bbox_mm))
                self._element_paths[("text", tb.id)] = (
                    build_strokes_painter_path(tb.strokes),
                    QPainterPath(),
                    tb.bbox_mm,
                )
            for rr in reversed(self._drawing_page.reserved_regions):
                self._hit_index.append(("reserved", rr.diagram_id, rr.bbox_mm))

    def set_theme_name(self, theme_name: str) -> None:
        if theme_name != self._theme_name:
            self._theme_name = theme_name
            self._invalidate_pixmap_cache()
            self.update()

    def set_stroke_thickness_pct(self, pct: int) -> None:
        val = max(50, min(150, int(pct)))
        if val != self._stroke_thickness_pct:
            self._stroke_thickness_pct = val
            self._invalidate_pixmap_cache()
            self.update()

    def set_snap_enabled(self, enabled: bool) -> None:
        self._snap_enabled = bool(enabled)

    def set_selection(self, kind: str, element_id: str) -> None:
        if kind != self._selected_kind or element_id != self._selected_id:
            self._selected_kind = kind
            self._selected_id = element_id
            self._invalidate_pixmap_cache()
            self.update()

    def set_drawing_page(
        self,
        drawing_page: DrawingPage | None,
        page_traj: PageTrajectories | None = None,
        *,
        reset_zoom: bool = True,
    ) -> None:
        self._drawing_page = drawing_page
        if drawing_page is not None:
            self._page_index = drawing_page.page_index
            if page_traj is None:
                from core.diagram.diagram_models import DrawingDocument

                tmp_doc = DrawingDocument(pages=[drawing_page])
                page_traj = tmp_doc.to_document_trajectories().pages[0]
        self._page = page_traj
        self._live_ghost_box = None
        self._drag_exclude_key = None
        self._active_guides.clear()
        self._rebuild_vector_caches()
        if reset_zoom:
            self.reset_view()
        else:
            self._update_scroll_geometry()
            self.update()

    def set_page(self, page: PageTrajectories | None, *, reset_zoom: bool = True) -> None:
        self._page = page
        if page is not None:
            self._page_index = page.page_index
        if self._drawing_page is not None and page is not None and self._drawing_page.page_index != page.page_index:
            self._drawing_page = None
        self._live_ghost_box = None
        self._drag_exclude_key = None
        self._rebuild_vector_caches()
        if reset_zoom:
            self.reset_view()
        else:
            self._update_scroll_geometry()
            self.update()

    def set_multipass_overlay(self, pass_plans: list, active_pass_index: int | None = None) -> None:
        self._pass_plans = list(pass_plans or [])
        self._active_pass_index = active_pass_index
        self._invalidate_pixmap_cache()
        self.update()

    def set_show_pen_up(self, show: bool) -> None:
        if show != self._show_pen_up:
            self._show_pen_up = show
            self._invalidate_pixmap_cache()
            self.update()

    def zoom_factor(self) -> float:
        return self._zoom

    def set_zoom(self, zoom: float) -> None:
        self._zoom_mode = "custom"
        self._zoom = max(0.25, min(8.0, float(zoom)))
        self._invalidate_pixmap_cache()
        self._update_scroll_geometry()
        self.update()
        self.zoom_changed.emit(self._zoom)

    def zoom_in(self) -> None:
        self.set_zoom(self._zoom * 1.2)

    def zoom_out(self) -> None:
        self.set_zoom(self._zoom / 1.2)

    def fit_to_window(self) -> None:
        self._zoom_mode = "fit"
        self._zoom = 1.0
        self._pan_offset = QPointF(0.0, 0.0)
        self._invalidate_pixmap_cache()
        self._update_scroll_geometry()
        self.update()
        self.zoom_changed.emit(self._zoom)

    def reset_view(self) -> None:
        self.fit_to_window()

    def actual_size(self) -> None:
        """Display paper at physical 1:1 millimeter scale relative to screen DPI."""
        if self._page is None:
            return
        dpi = max(72.0, float(self.logicalDpiX() or 96.0))
        target_px_per_mm = dpi / 25.4
        viewport_w = max(200.0, float(self.parentWidget().width() if self.parentWidget() else self.width()))
        viewport_h = max(200.0, float(self.parentWidget().height() if self.parentWidget() else self.height()))
        fit_scale = min(
            (viewport_w - 48.0) / max(1.0, self._page.width_mm),
            (viewport_h - 48.0) / max(1.0, self._page.height_mm),
        )
        new_zoom = max(0.25, min(8.0, target_px_per_mm / max(0.1, fit_scale)))
        self._zoom_mode = "actual"
        self._zoom = new_zoom
        self._pan_offset = QPointF(0.0, 0.0)
        self._invalidate_pixmap_cache()
        self._update_scroll_geometry()
        self.update()
        self.zoom_changed.emit(self._zoom)

    def _update_scroll_geometry(self) -> None:
        if not self._scroll_sized or self._page is None:
            return
        parent = self.parentWidget()
        vw = max(460, parent.width() - 8 if parent else 600)
        vh = max(420, parent.height() - 8 if parent else 540)
        if self._zoom_mode == "fit" and self._zoom <= 1.01:
            self.resize(QSize(vw, vh))
            return
        fit_scale = min((vw - 48.0) / max(1.0, self._page.width_mm), (vh - 48.0) / max(1.0, self._page.height_mm))
        eff_scale = fit_scale * self._zoom
        needed_w = max(vw, int(self._page.width_mm * eff_scale + 64))
        needed_h = max(vh, int(self._page.height_mm * eff_scale + 64))
        self.resize(QSize(needed_w, needed_h))

    def _paper_transform(self) -> tuple[float, float, float]:
        if self._page is None:
            return (0.0, 0.0, 1.0)
        w, h = float(self.width()), float(self.height())
        pw, ph = self._page.width_mm, self._page.height_mm
        pad = 24.0
        scale = min((w - 2 * pad) / max(1.0, pw), (h - 2 * pad) / max(1.0, ph))
        if not (self._scroll_sized and self._zoom > 1.01):
            scale *= self._zoom
        ox = (w - pw * scale) * 0.5 + self._pan_offset.x()
        oy = (h - ph * scale) * 0.5 + self._pan_offset.y()
        return ox, oy, scale

    def _px_to_mm(self, px: QPointF) -> tuple[float, float]:
        ox, oy, scale = self._paper_transform()
        return ((px.x() - ox) / max(1e-3, scale), (px.y() - oy) / max(1e-3, scale))

    def _bbox_to_widget_rect(self, bbox: BBox, margin_px: float = 16.0) -> QRect:
        ox, oy, scale = self._paper_transform()
        return QRectF(
            ox + bbox.x0 * scale - margin_px,
            oy + bbox.y0 * scale - margin_px,
            bbox.width * scale + margin_px * 2.0,
            bbox.height * scale + margin_px * 2.0,
        ).toAlignedRect()

    def _dirty_rect_for_drag(self, gb: BBox) -> QRect:
        rect = self._bbox_to_widget_rect(gb, margin_px=24.0)
        ox, oy, scale = self._paper_transform()
        if self._active_guides and self._page is not None:
            rect = rect.united(self._bbox_to_widget_rect(BBox(x0=0.0, y0=0.0, x1=self._page.width_mm, y1=self._page.height_mm), 4.0))
        else:
            # Keep compact guide lines bounded near paper edges if small
            _ = (ox, oy, scale)
        if self._last_dirty_rect is not None:
            united = rect.united(self._last_dirty_rect)
        else:
            united = rect
        self._last_dirty_rect = rect
        return united.intersected(self.rect())

    def _compute_snapped_delta(self, box: BBox, dx_mm: float, dy_mm: float) -> tuple[float, float]:
        self._active_guides.clear()
        if self._page is None:
            return (dx_mm, dy_mm)
        x_min = self._page.margin_left_mm
        y_min = self._page.margin_top_mm
        x_max = self._page.width_mm - self._page.margin_right_mm
        y_max = self._page.height_mm - self._page.margin_bottom_mm
        tx = box.x0 + dx_mm
        ty = box.y0 + dy_mm
        bw, bh = box.width, box.height

        if self._snap_enabled:
            tol = 3.0
            center_x = x_min + (x_max - x_min) * 0.5
            center_y = y_min + (y_max - y_min) * 0.5
            if abs((tx + bw * 0.5) - center_x) < tol:
                tx = center_x - bw * 0.5
                self._active_guides.append(("v", center_x))
            elif abs(tx - x_min) < tol:
                tx = x_min
                self._active_guides.append(("v", x_min))
            elif abs((tx + bw) - x_max) < tol:
                tx = x_max - bw
                self._active_guides.append(("v", x_max))

            if abs((ty + bh * 0.5) - center_y) < tol:
                ty = center_y - bh * 0.5
                self._active_guides.append(("h", center_y))
            elif abs(ty - y_min) < tol:
                ty = y_min
                self._active_guides.append(("h", y_min))

            if self._drawing_page is not None:
                if self._snap_box_owner != self._selected_id:
                    self._snap_box_owner = self._selected_id
                    self._other_snap_boxes = [
                        b for (_, eid, b) in self._hit_index if eid != self._selected_id
                    ]
                for other_box in self._other_snap_boxes:
                    if abs(tx - other_box.x0) < tol:
                        tx = other_box.x0
                        self._active_guides.append(("v", other_box.x0))
                    if abs(ty - (other_box.y1 + 4.0)) < tol:
                        ty = other_box.y1 + 4.0
                        self._active_guides.append(("h", ty))

        cx = max(x_min, min(max(x_min, x_max - bw), tx))
        cy = max(y_min, min(max(y_min, y_max - bh), ty))
        return (cx - box.x0, cy - box.y0)

    def wheelEvent(self, event: QWheelEvent) -> None:
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.set_zoom(self._zoom * factor)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasFormat("application/x-handwrite-library-diagram"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        fmt = "application/x-handwrite-library-diagram"
        if not event.mimeData().hasFormat(fmt):
            event.ignore()
            return
        try:
            payload = json.loads(bytes(event.mimeData().data(fmt)).decode("utf-8"))
            uid = str(payload["diagram_uid"])
        except Exception:
            event.ignore()
            return
        if uid:
            event.acceptProposedAction()
            self.library_diagram_dropped.emit(uid)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if event.button() == Qt.MouseButton.MiddleButton or event.button() == Qt.MouseButton.RightButton:
            self._drag_mode = "pan"
            self._drag_last_px = pos
            return

        if event.button() != Qt.MouseButton.LeftButton or self._page is None:
            return

        self._drag_started_qdrag = False
        self._last_dirty_rect = None
        if self._drawing_page is not None:
            ox, oy, scale = self._paper_transform()
            mx, my = self._px_to_mm(pos)

            # Check resize handle of currently selected diagram or table first
            if self._selected_kind in {"diagram", "table"} and self._selected_id:
                entry = self._element_paths.get((self._selected_kind, self._selected_id))
                sel_bbox = entry[2] if entry is not None else _find_selected_bbox(
                    self._drawing_page, self._selected_kind, self._selected_id
                )
                if sel_bbox is not None:
                    hx = ox + sel_bbox.x1 * scale
                    hy = oy + sel_bbox.y1 * scale
                    if abs(pos.x() - hx) <= 10.0 and abs(pos.y() - hy) <= 10.0:
                        self._drag_mode = f"resize_{self._selected_kind}"
                        self._drag_start_px = pos
                        self._drag_last_px = pos
                        self._drag_exclude_key = (self._selected_kind, self._selected_id)
                        self._invalidate_pixmap_cache()
                        return

            # Spatial front-to-back hit-testing using compiled _hit_index
            for kind, eid, bbox in self._hit_index:
                if bbox.contains_point(mx, my, margin=2.0):
                    self._selected_kind = kind
                    self._selected_id = eid
                    self._drag_start_px = pos
                    self._drag_last_px = pos
                    if kind == "reserved":
                        self._drag_mode = "pan"
                    else:
                        self._drag_mode = f"move_{kind}"
                        self._drag_exclude_key = (kind, eid)
                        self._invalidate_pixmap_cache()
                    self.element_selected.emit(kind, eid)
                    self.update()
                    return

            if self._selected_kind or self._selected_id:
                self._selected_kind = ""
                self._selected_id = ""
                self._invalidate_pixmap_cache()
                self.element_selected.emit("", "")
                self.update()

        self._drag_mode = "pan"
        self._drag_last_px = pos

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if not self._drag_mode:
            return
        if self._drag_mode == "pan":
            delta = pos - self._drag_last_px
            self._pan_offset += delta
            self._drag_last_px = pos
            self._invalidate_pixmap_cache()
            self.update()
            return

        if self._drawing_page is None or self._page is None:
            return

        _, _, scale = self._paper_transform()
        if self._drag_mode == "move_diagram":
            entry = self._element_paths.get(("diagram", self._selected_id))
            if entry is None:
                return
            orig_box = entry[2]
            if not self._drag_started_qdrag and (
                (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                or not self.rect().adjusted(-4, -4, 4, 4).contains(pos.toPoint())
            ):
                if (pos - self._drag_start_px).manhattanLength() >= 10:
                    self._drag_started_qdrag = True
                    self._drag_mode = ""
                    self._live_ghost_box = None
                    self._drag_exclude_key = None
                    self._active_guides.clear()
                    self._invalidate_pixmap_cache()
                    self.update()
                    drag = QDrag(self)
                    mime = QMimeData()
                    payload = json.dumps(
                        {"src_page_index": self._page_index, "diagram_id": self._selected_id}
                    ).encode("utf-8")
                    mime.setData(DIAGRAM_MIME_TYPE, payload)
                    drag.setMimeData(mime)
                    drag.exec(Qt.DropAction.MoveAction)
                    return

            dx_mm = (pos.x() - self._drag_start_px.x()) / max(1e-3, scale)
            dy_mm = (pos.y() - self._drag_start_px.y()) / max(1e-3, scale)
            sdx, sdy = self._compute_snapped_delta(orig_box, dx_mm, dy_mm)
            gb = BBox(
                x0=orig_box.x0 + sdx,
                y0=orig_box.y0 + sdy,
                x1=orig_box.x1 + sdx,
                y1=orig_box.y1 + sdy,
            )
            self._live_ghost_box = ("diagram", self._selected_id, gb)
            self.update(self._dirty_rect_for_drag(gb))

        elif self._drag_mode in {"move_text", "move_table"}:
            kind = "text" if self._drag_mode == "move_text" else "table"
            entry = self._element_paths.get((kind, self._selected_id))
            if entry is None:
                return
            orig_box = entry[2]
            dx_mm = (pos.x() - self._drag_start_px.x()) / max(1e-3, scale)
            dy_mm = (pos.y() - self._drag_start_px.y()) / max(1e-3, scale)
            sdx, sdy = self._compute_snapped_delta(orig_box, dx_mm, dy_mm)
            gb = BBox(
                x0=orig_box.x0 + sdx,
                y0=orig_box.y0 + sdy,
                x1=orig_box.x1 + sdx,
                y1=orig_box.y1 + sdy,
            )
            self._live_ghost_box = (kind, self._selected_id, gb)
            self.update(self._dirty_rect_for_drag(gb))

        elif self._drag_mode in {"resize_diagram", "resize_table"}:
            kind = "diagram" if self._drag_mode == "resize_diagram" else "table"
            entry = self._element_paths.get((kind, self._selected_id))
            if entry is None:
                return
            orig_box = entry[2]
            ox, oy, _ = self._paper_transform()
            cur_x_mm = (pos.x() - ox) / max(1e-3, scale)
            cur_y_mm = (pos.y() - oy) / max(1e-3, scale)
            aspect = max(0.1, orig_box.height / max(1e-3, orig_box.width))
            min_w = 25.0 if kind == "table" else 15.0
            cand_w = max(min_w, max(cur_x_mm - orig_box.x0, (cur_y_mm - orig_box.y0) / aspect))
            cand_h = cand_w * aspect
            gb = BBox(
                x0=orig_box.x0,
                y0=orig_box.y0,
                x1=orig_box.x0 + cand_w,
                y1=orig_box.y0 + cand_h,
            )
            self._live_ghost_box = (kind, self._selected_id, gb)
            self.update(self._dirty_rect_for_drag(gb))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        mode = self._drag_mode
        ghost = self._live_ghost_box
        self._drag_mode = ""
        self._live_ghost_box = None
        self._drag_exclude_key = None
        self._active_guides.clear()
        self._invalidate_pixmap_cache()

        if self._drawing_page is None or ghost is None:
            self.update()
            return

        kind, eid, gb = ghost
        entry = self._element_paths.get((kind, eid))
        orig_box = entry[2] if entry is not None else _find_selected_bbox(self._drawing_page, kind, eid)
        if orig_box is not None:
            if mode == "move_text" and kind == "text":
                dx, dy = gb.x0 - orig_box.x0, gb.y0 - orig_box.y0
                if abs(dx) >= 0.4 or abs(dy) >= 0.4:
                    self.text_moved.emit(eid, dx, dy)
            elif mode == "move_table" and kind == "table":
                dx, dy = gb.x0 - orig_box.x0, gb.y0 - orig_box.y0
                if abs(dx) >= 0.4 or abs(dy) >= 0.4:
                    self.table_moved.emit(eid, dx, dy)
            elif mode == "resize_table" and kind == "table":
                if abs(gb.width - orig_box.width) >= 0.5:
                    self.table_resized.emit(eid, gb.width)
            elif mode == "move_diagram" and kind == "diagram":
                dx, dy = gb.x0 - orig_box.x0, gb.y0 - orig_box.y0
                if abs(dx) >= 0.4 or abs(dy) >= 0.4:
                    self.diagram_moved.emit(eid, dx, dy)
            elif mode == "resize_diagram" and kind == "diagram":
                if abs(gb.width - orig_box.width) >= 0.5:
                    self.diagram_resized.emit(eid, gb.width)

        self.update()

    def paintEvent(self, event) -> None:
        t0 = time.perf_counter()
        pal = get_palette(self._theme_name)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        if self._page is None:
            painter.fillRect(self.rect(), QColor(pal.canvas_viewport_bg))
            painter.setPen(QColor(pal.secondary_text))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No handwriting trajectories generated yet.")
            self._last_paint_ms = (time.perf_counter() - t0) * 1000.0
            return

        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        cache_key = (
            self._content_revision,
            self.width(),
            self.height(),
            round(dpr, 2),
            round(self._zoom, 4),
            round(self._pan_offset.x(), 2),
            round(self._pan_offset.y(), 2),
            self._theme_name,
            self._stroke_thickness_pct,
            self._show_pen_up,
            self._active_pass_index,
            len(self._pass_plans),
            self._selected_kind,
            self._selected_id,
            self._drag_exclude_key,
        )

        ox, oy, scale = self._paper_transform()
        pw, ph = self._page.width_mm, self._page.height_mm
        target_rect = QRectF(ox - 16.0, oy - 16.0, pw * scale + 32.0, ph * scale + 32.0)

        if self._base_cache_pixmap is None or self._base_cache_key != cache_key:
            self._base_cache_misses += 1
            pix = QPixmap(max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr)))
            pix.setDevicePixelRatio(dpr)
            pix.fill(QColor(pal.canvas_viewport_bg))
            cache_painter = QPainter(pix)
            cache_painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            render_page_onto_painter(
                cache_painter,
                target_rect,
                page=self._page,
                drawing_page=self._drawing_page,
                theme_name=self._theme_name,
                stroke_thickness_pct=self._stroke_thickness_pct,
                show_pen_up=self._show_pen_up,
                pass_plans=self._pass_plans,
                active_pass_index=self._active_pass_index,
                selected_kind="" if self._drag_exclude_key is not None else self._selected_kind,
                selected_id="" if self._drag_exclude_key is not None else self._selected_id,
                live_ghost_box=None,
                active_guides=None,
                show_selection_handles=(self._drag_exclude_key is None),
                compact_mode=False,
                compiled_hw_path=self._compiled_hw_path if self._drag_exclude_key is None else None,
                compiled_diag_path=self._compiled_diag_path if self._drag_exclude_key is None else None,
                compiled_pen_up_path=self._compiled_pen_up_path,
                exclude_element=self._drag_exclude_key,
            )
            cache_painter.end()
            self._base_cache_pixmap = pix
            self._base_cache_key = cache_key
        else:
            self._base_cache_hits += 1

        painter.drawPixmap(QPointF(0.0, 0.0), self._base_cache_pixmap)

        # Lightweight incremental foreground overlay during active drag/resize (zero document regen)
        if self._live_ghost_box is not None and self._drawing_page is not None:
            g_kind, g_id, gb = self._live_ghost_box
            entry = self._element_paths.get((g_kind, g_id))
            if entry is not None:
                hw_p, dg_p, orig_box = entry
                pen_w_hw = max(0.7, 0.45 * scale * (self._stroke_thickness_pct / 100.0))
                hw_pen = QPen(QColor(pal.canvas_stroke_ink), pen_w_hw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                dg_pen = QPen(QColor(pal.canvas_diagram_ink), max(1.2, 0.50 * scale), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)

                painter.save()
                if "resize" in self._drag_mode and orig_box.width > 1e-3 and orig_box.height > 1e-3:
                    sx = gb.width / orig_box.width
                    sy = gb.height / orig_box.height
                    painter.translate(ox + gb.x0 * scale, oy + gb.y0 * scale)
                    painter.scale(scale * sx, scale * sy)
                    painter.translate(-orig_box.x0, -orig_box.y0)
                    eff_scale = max(1e-3, scale * (sx + sy) * 0.5)
                else:
                    dx_mm = gb.x0 - orig_box.x0
                    dy_mm = gb.y0 - orig_box.y0
                    painter.translate(ox + dx_mm * scale, oy + dy_mm * scale)
                    painter.scale(scale, scale)
                    eff_scale = max(1e-3, scale)

                if not hw_p.isEmpty():
                    p1 = QPen(hw_pen)
                    p1.setWidthF(max(0.05, pen_w_hw / eff_scale))
                    painter.setPen(p1)
                    painter.drawPath(hw_p)
                if not dg_p.isEmpty():
                    p2 = QPen(dg_pen)
                    p2.setWidthF(max(0.05, dg_pen.widthF() / eff_scale))
                    painter.setPen(p2)
                    painter.drawPath(dg_p)
                painter.restore()

            gr = QRectF(
                ox + gb.x0 * scale,
                oy + gb.y0 * scale,
                gb.width * scale,
                gb.height * scale,
            )
            painter.setPen(QPen(QColor(pal.warning), 1.6, Qt.PenStyle.DashDotLine))
            painter.fillRect(gr, QColor(183, 129, 53, 24))
            painter.drawRect(gr)

        if self._active_guides:
            paper_top = oy
            paper_bottom = oy + ph * scale
            paper_left = ox
            paper_right = ox + pw * scale
            painter.setPen(QPen(QColor("#D97706"), 1.1, Qt.PenStyle.DashLine))
            for axis, pos_mm in self._active_guides:
                if axis == "v":
                    gx = ox + pos_mm * scale
                    painter.drawLine(QPointF(gx, paper_top), QPointF(gx, paper_bottom))
                else:
                    gy = oy + pos_mm * scale
                    painter.drawLine(QPointF(paper_left, gy), QPointF(paper_right, gy))

        self._last_paint_ms = (time.perf_counter() - t0) * 1000.0
