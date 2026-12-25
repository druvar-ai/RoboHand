"""Interactive vector document canvas with QPixmap caching, QPainterPath batching, dirty-region drag, and snapping."""

from __future__ import annotations

import json
import time
from typing import Any

from PySide6.QtCore import QEvent, QMimeData, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QDrag,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTransform,
    QWheelEvent,
)
from PySide6.QtWidgets import QMenu, QPlainTextEdit, QWidget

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
    elif selected_kind == "image":
        for im in getattr(drawing_page, "image_blocks", []):
            if im.image_id == selected_id:
                return im.bbox_mm
    elif selected_kind == "separator":
        for sp in getattr(drawing_page, "separator_blocks", []):
            if sp.id == selected_id:
                return sp.bbox_mm
    elif selected_kind == "reserved":
        for rr in drawing_page.reserved_regions:
            if rr.diagram_id == selected_id:
                return rr.bbox_mm
    return None


def _draw_image_blocks(
    painter: QPainter,
    drawing_page: DrawingPage | None,
    *,
    origin_x: float,
    origin_y: float,
    scale: float,
    exclude_element: tuple[str, str] | None = None,
) -> None:
    if drawing_page is None:
        return
    for im in getattr(drawing_page, "image_blocks", []):
        if exclude_element == ("image", im.image_id):
            continue
        raw = im.get_image_bytes()
        if not raw:
            continue
        qimg = QImage.fromData(raw)
        if qimg.isNull():
            continue
        cb = im.crop_box
        src_rect = QRectF(
            cb.x0 * qimg.width(),
            cb.y0 * qimg.height(),
            max(1.0, cb.width * qimg.width()),
            max(1.0, cb.height * qimg.height()),
        )
        dst_rect = QRectF(
            origin_x + im.bbox_mm.x0 * scale,
            origin_y + im.bbox_mm.y0 * scale,
            max(4.0, im.bbox_mm.width * scale),
            max(4.0, im.bbox_mm.height * scale),
        )
        painter.save()
        if abs(im.rotation_deg) > 0.1:
            painter.translate(dst_rect.center())
            painter.rotate(im.rotation_deg)
            painter.translate(-dst_rect.center())
        painter.drawImage(dst_rect, qimg, src_rect)
        painter.restore()


def _draw_rulers_overlay(
    painter: QPainter,
    *,
    widget_rect: QRect,
    origin_x: float,
    origin_y: float,
    scale: float,
    pw_mm: float,
    ph_mm: float,
    pal,
) -> None:
    ruler_h = 18.0
    ruler_w = 22.0
    bg = QColor(pal.secondary_bg)
    bg.setAlpha(235)
    painter.fillRect(QRectF(0.0, 0.0, float(widget_rect.width()), ruler_h), bg)
    painter.fillRect(QRectF(0.0, ruler_h, ruler_w, float(widget_rect.height()) - ruler_h), bg)
    painter.setPen(QPen(QColor(pal.border), 0.9))
    painter.drawLine(QPointF(0.0, ruler_h), QPointF(float(widget_rect.width()), ruler_h))
    painter.drawLine(QPointF(ruler_w, 0.0), QPointF(ruler_w, float(widget_rect.height())))

    font = QFont("Segoe UI", 7)
    painter.setFont(font)
    painter.setPen(QColor(pal.secondary_text))
    step_mm = 10 if scale >= 2.2 else 20
    x_mm = 0
    while x_mm <= int(pw_mm) + 1:
        px = origin_x + x_mm * scale
        if px >= ruler_w:
            painter.drawLine(QPointF(px, ruler_h - 5.0), QPointF(px, ruler_h))
            painter.drawText(QPointF(px + 2.0, ruler_h - 5.0), str(x_mm))
        x_mm += step_mm

    y_mm = 0
    while y_mm <= int(ph_mm) + 1:
        py = origin_y + y_mm * scale
        if py >= ruler_h:
            painter.drawLine(QPointF(ruler_w - 5.0, py), QPointF(ruler_w, py))
            painter.drawText(QPointF(2.0, py + 9.0), str(y_mm))
        y_mm += step_mm


def render_page_onto_painter(
    painter: QPainter,
    target_rect: QRectF,
    *,
    page: PageTrajectories,
    drawing_page: DrawingPage | None = None,
    theme_name: str = "light_green",
    stroke_thickness_pct: int = 100,
    show_pen_up: bool = False,
    show_margins: bool = True,
    show_layout_bounds: bool = True,
    pass_plans: list | None = None,
    active_pass_index: int | None = None,
    selected_kind: str = "",
    selected_id: str = "",
    selected_table_cell: tuple[str, int, int] | None = None,
    multi_selected: set[tuple[str, str]] | None = None,
    live_ghost_box: tuple[str, str, BBox] | None = None,
    active_guides: list[tuple[str, float]] | None = None,
    show_selection_handles: bool = True,
    compact_mode: bool = False,
    compiled_hw_path: QPainterPath | None = None,
    compiled_diag_path: QPainterPath | None = None,
    compiled_table_path: QPainterPath | None = None,
    compiled_pen_up_path: QPainterPath | None = None,
    exclude_element: tuple[str, str] | None = None,
    printable_rect_mm: tuple[float, float, float, float] | None = None,
    overflow_stroke_indices: set[int] | None = None,
    page_number_text: str = "",
    book_thickness_note: str = "",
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

    # Printable margin frame & optional multi-column guides
    mx = origin_x + page.margin_left_mm * scale
    my = origin_y + page.margin_top_mm * scale
    mw = max(0.0, (pw - page.margin_left_mm - page.margin_right_mm) * scale)
    mh = max(0.0, (ph - page.margin_top_mm - page.margin_bottom_mm) * scale)
    if show_margins:
        painter.setPen(QPen(QColor(pal.secondary_accent), 0.75 if compact_mode else 1.0, Qt.PenStyle.DashLine))
        painter.drawRect(QRectF(mx, my, mw, mh))

    # Printer reachable printable area overlay in page coordinates
    if printable_rect_mm is not None:
        pr_x0, pr_y0, pr_x1, pr_y1 = printable_rect_mm
        cx0 = max(0.0, min(pw, pr_x0))
        cy0 = max(0.0, min(ph, pr_y0))
        cx1 = max(cx0, min(pw, pr_x1))
        cy1 = max(cy0, min(ph, pr_y1))
        pr_rect = QRectF(
            origin_x + cx0 * scale,
            origin_y + cy0 * scale,
            max(0.0, (cx1 - cx0) * scale),
            max(0.0, (cy1 - cy0) * scale),
        )
        clips_sheet = pr_x0 > 0.05 or pr_y0 > 0.05 or pr_x1 < pw - 0.05 or pr_y1 < ph - 0.05
        pr_col = QColor(pal.warning if clips_sheet else pal.success)
        painter.setPen(QPen(pr_col, 1.0 if compact_mode else 1.5, Qt.PenStyle.DashDotLine))
        painter.drawRect(pr_rect)
        if not compact_mode and pr_rect.width() > 60:
            painter.save()
            painter.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            painter.setPen(pr_col)
            lbl = "Printer Printable Area (Clips Sheet)" if clips_sheet else "Printer Printable Area"
            painter.drawText(pr_rect.adjusted(4, 2, -4, -2), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft, lbl)
            painter.restore()
        cols = getattr(drawing_page, "columns", 1) if drawing_page is not None else 1
        if cols > 1 and not compact_mode:
            col_gap = 6.0 * scale
            col_w = max(4.0, (mw - col_gap * (cols - 1)) / cols)
            col_pen = QPen(QColor(pal.secondary_accent), 0.7, Qt.PenStyle.DotLine)
            painter.setPen(col_pen)
            for ci in range(1, cols):
                gx = mx + ci * col_w + (ci - 0.5) * col_gap
                painter.drawLine(QPointF(gx, my), QPointF(gx, my + mh))

    # Embedded raster image blocks rendered beneath handwritten & diagram paths
    _draw_image_blocks(
        painter,
        drawing_page,
        origin_x=origin_x,
        origin_y=origin_y,
        scale=scale,
        exclude_element=exclude_element,
    )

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

    if overflow_stroke_indices:
        oob_strokes = [
            page.strokes[i]
            for i in sorted(overflow_stroke_indices)
            if 0 <= i < len(page.strokes)
        ]
        if oob_strokes:
            oob_pen = QPen(
                QColor(pal.error),
                max(1.2, pen_width * 1.45),
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            _draw_mm_path(
                painter,
                build_strokes_painter_path(oob_strokes),
                origin_x=origin_x,
                origin_y=origin_y,
                scale=scale,
                pen=oob_pen,
            )

    # Preview-only semantic text-color highlight tint overlay (non-destructive)
    if drawing_page is not None and not compact_mode:
        for tb in drawing_page.text_blocks:
            if exclude_element == ("text", tb.id):
                continue
            tcol = getattr(getattr(tb, "formatting", None), "text_color", "")
            if tcol and tb.strokes:
                c_pen = QPen(QColor(tcol), pen_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                _draw_mm_path(painter, build_strokes_painter_path(tb.strokes), origin_x=origin_x, origin_y=origin_y, scale=scale, pen=c_pen)

    # Subtle element boundaries + Selection box / Handles / Live ghost / Guides
    if drawing_page is not None:
        if show_layout_bounds and not compact_mode:
            subtle_pen = QPen(QColor(79, 143, 98, 55), 0.9, Qt.PenStyle.DotLine)
            painter.setPen(subtle_pen)
            for tb in drawing_page.text_blocks:
                r = QRectF(
                    origin_x + tb.bbox_mm.x0 * scale,
                    origin_y + tb.bbox_mm.y0 * scale,
                    tb.bbox_mm.width * scale,
                    tb.bbox_mm.height * scale,
                )
                painter.drawRect(r)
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
            for im in getattr(drawing_page, "image_blocks", []):
                r = QRectF(
                    origin_x + im.bbox_mm.x0 * scale,
                    origin_y + im.bbox_mm.y0 * scale,
                    im.bbox_mm.width * scale,
                    im.bbox_mm.height * scale,
                )
                painter.drawRect(r)

        if selected_table_cell is not None and not compact_mode:
            t_id, sel_r, sel_c = selected_table_cell
            tbl = next((t for t in getattr(drawing_page, "table_blocks", []) if t.table_id == t_id), None)
            if tbl is not None:
                cell = next((c for c in tbl.cells if c.row == sel_r and c.col == sel_c), None)
                if cell is not None:
                    cr = QRectF(
                        origin_x + cell.bbox_mm.x0 * scale,
                        origin_y + cell.bbox_mm.y0 * scale,
                        cell.bbox_mm.width * scale,
                        cell.bbox_mm.height * scale,
                    )
                    painter.fillRect(cr, QColor(47, 111, 78, 34))
                    painter.setPen(QPen(QColor(pal.primary_accent), 1.6))
                    painter.drawRect(cr)

        if multi_selected and not compact_mode:
            painter.setPen(QPen(QColor(pal.secondary_accent), 1.3, Qt.PenStyle.DashLine))
            for mk, mid in multi_selected:
                if (mk, mid) == (selected_kind, selected_id):
                    continue
                mbox = _find_selected_bbox(drawing_page, mk, mid)
                if mbox is not None:
                    mr = QRectF(
                        origin_x + mbox.x0 * scale,
                        origin_y + mbox.y0 * scale,
                        mbox.width * scale,
                        mbox.height * scale,
                    ).adjusted(-2.0, -2.0, 2.0, 2.0)
                    painter.drawRect(mr)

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
                        QColor(pal.warning if selected_kind in {"diagram", "table", "image"} else pal.primary_accent)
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

    # Page number badge & book-thickness Z compensation summary footer
    if page_number_text or (book_thickness_note and not compact_mode):
        painter.save()
        footer_rect = paper_rect.adjusted(6.0, 4.0, -6.0, -3.0)
        painter.setFont(QFont("Segoe UI", 7 if compact_mode else 8, QFont.Weight.DemiBold))
        if page_number_text:
            painter.setPen(QColor(pal.secondary_text))
            painter.drawText(footer_rect, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight, page_number_text)
        if book_thickness_note and not compact_mode:
            painter.setPen(QColor(pal.primary_accent))
            painter.drawText(footer_rect, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft, book_thickness_note)
        painter.restore()

    return origin_x, origin_y, scale


class InlineTextEditOverlay(QPlainTextEdit):
    """Frameless in-place text editor overlay anchored directly over a paragraph or table cell."""

    commit_requested = Signal(str)
    cancel_requested = Signal()

    def __init__(self, initial_text: str, parent: QWidget | None = None) -> None:
        super().__init__(initial_text, parent)
        self._finished: bool = False
        self.setToolTip("Enter or Ctrl+Enter to apply • Shift+Enter for new line • Esc to cancel")
        self.setFrameShape(QPlainTextEdit.Shape.Box)
        self.setStyleSheet(
            "QPlainTextEdit {"
            "  background-color: rgba(255, 255, 252, 238);"
            "  color: #163022;"
            "  border: 2px solid #2F6F4E;"
            "  border-radius: 4px;"
            "  padding: 3px;"
            "  font-family: 'Segoe UI';"
            "  font-size: 11pt;"
            "}"
        )
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        cursor = self.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.setTextCursor(cursor)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            if not self._finished:
                self._finished = True
                self.cancel_requested.emit()
            return
        if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            mods = event.modifiers()
            if mods & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            if not self._finished:
                self._finished = True
                self.commit_requested.emit(self.toPlainText())
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        if self._finished or event.reason() == Qt.FocusReason.PopupFocusReason:
            return
        self._finished = True
        self.commit_requested.emit(self.toPlainText())


class StrokePreviewWidget(QWidget):
    """High-FPS interactive vector handwriting, table, diagram & image canvas with inline editing."""

    element_selected = Signal(str, str)  # (kind, element_id)
    multi_selection_changed = Signal(list)  # list[tuple[str, str]]
    table_cell_selected = Signal(str, int, int)  # (table_id, row, col)
    text_moved = Signal(str, float, float)  # (block_id, dx_mm, dy_mm)
    table_moved = Signal(str, float, float)  # (table_id, dx_mm, dy_mm)
    table_resized = Signal(str, float)  # (table_id, new_width_mm)
    diagram_moved = Signal(str, float, float)  # (diagram_id, dx_mm, dy_mm)
    diagram_resized = Signal(str, float)  # (diagram_id, new_width_mm)
    diagram_double_clicked = Signal(str)  # (diagram_id)
    image_moved = Signal(str, float, float)  # (image_id, dx_mm, dy_mm)
    image_resized = Signal(str, float)  # (image_id, new_width_mm)
    separator_moved = Signal(str, float, float)  # (sep_id, dx_mm, dy_mm)
    inline_text_committed = Signal(str, str)  # (block_id, new_text)
    inline_cell_committed = Signal(str, int, int, str)  # (table_id, row, col, new_text)
    library_diagram_dropped = Signal(str)  # (diagram_uid)
    zoom_changed = Signal(float)
    request_move_prev_page = Signal()
    request_move_next_page = Signal()
    request_move_to_page = Signal()
    request_duplicate_element = Signal()
    request_delete_element = Signal()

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
        self._selected_table_cell: tuple[str, int, int] | None = None
        self._multi_selected: set[tuple[str, str]] = set()
        self._snap_enabled: bool = True
        self._snap_grid_mm: float = 0.0
        self._show_rulers: bool = False
        self._show_margins: bool = True
        self._show_layout_bounds: bool = True
        self._printable_rect_mm: tuple[float, float, float, float] | None = None
        self._overflow_stroke_indices: set[int] = set()
        self._page_number_text: str = ""
        self._book_thickness_note: str = ""
        self._inline_editor: InlineTextEditOverlay | None = None
        self._inline_target: tuple[str, Any] | None = None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._drag_mode: str = ""  # "pan" | "move_text" | "move_table" | "resize_table" | "move_diagram" | "resize_diagram"
        self._drag_start_px = QPointF(0.0, 0.0)
        self._drag_last_px = QPointF(0.0, 0.0)
        self._drag_started_qdrag = False
        self._click_text_candidate: str | None = None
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
            for im in reversed(getattr(self._drawing_page, "image_blocks", [])):
                self._hit_index.append(("image", im.image_id, im.bbox_mm))
                self._element_paths[("image", im.image_id)] = (
                    QPainterPath(),
                    build_strokes_painter_path(im.traced_strokes) if im.trace_enabled else QPainterPath(),
                    im.bbox_mm,
                )
            for sp in reversed(getattr(self._drawing_page, "separator_blocks", [])):
                self._hit_index.append(("separator", sp.id, sp.bbox_mm))
                self._element_paths[("separator", sp.id)] = (
                    QPainterPath(),
                    build_strokes_painter_path([sp.stroke]),
                    sp.bbox_mm,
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

    def set_snap_grid_mm(self, grid_mm: float) -> None:
        self._snap_grid_mm = max(0.0, float(grid_mm))

    def set_show_rulers(self, show: bool) -> None:
        if show != self._show_rulers:
            self._show_rulers = bool(show)
            self._invalidate_pixmap_cache()
            self.update()

    def set_show_margins(self, show: bool) -> None:
        if show != self._show_margins:
            self._show_margins = bool(show)
            self._invalidate_pixmap_cache()
            self.update()

    def set_show_layout_bounds(self, show: bool) -> None:
        if show != self._show_layout_bounds:
            self._show_layout_bounds = bool(show)
            self._invalidate_pixmap_cache()
            self.update()

    def selected_items(self) -> list[tuple[str, str]]:
        return list(self._multi_selected)

    def selected_table_cell(self) -> tuple[str, int, int] | None:
        return self._selected_table_cell

    def set_selection(self, kind: str, element_id: str, *, preserve_multi: bool = False) -> None:
        pair = (kind, element_id) if (kind and element_id) else None
        if preserve_multi and pair is not None and pair in self._multi_selected:
            if kind != self._selected_kind or element_id != self._selected_id:
                self._selected_kind = kind
                self._selected_id = element_id
                self._invalidate_pixmap_cache()
                self.update()
            return
        if kind != self._selected_kind or element_id != self._selected_id or (not preserve_multi and len(self._multi_selected) > 1):
            self._selected_kind = kind
            self._selected_id = element_id
            self._multi_selected = {pair} if pair is not None else set()
            if kind != "table":
                self._selected_table_cell = None
            self._invalidate_pixmap_cache()
            self.update()

    def set_multi_selection(self, items: list[tuple[str, str]]) -> None:
        clean = [(str(k), str(e)) for k, e in items if k and e]
        self._multi_selected = set(clean)
        if clean:
            self._selected_kind, self._selected_id = clean[-1]
        else:
            self._selected_kind, self._selected_id = "", ""
        self._invalidate_pixmap_cache()
        self.update()

    def set_drawing_page(
        self,
        drawing_page: DrawingPage | None,
        page_traj: PageTrajectories | None = None,
        *,
        reset_zoom: bool = True,
    ) -> None:
        self._close_inline_editor()
        self._drawing_page = drawing_page
        if drawing_page is not None:
            self._page_index = drawing_page.page_index
            if page_traj is None or len(page_traj.strokes) != len(drawing_page.all_strokes()):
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

    def set_plotter_overlay(
        self,
        *,
        printable_rect_mm: tuple[float, float, float, float] | None = None,
        overflow_stroke_indices: set[int] | list[int] | None = None,
        page_number_text: str = "",
        book_thickness_note: str = "",
    ) -> None:
        self._printable_rect_mm = printable_rect_mm
        self._overflow_stroke_indices = set(overflow_stroke_indices or ())
        self._page_number_text = str(page_number_text or "")
        self._book_thickness_note = str(book_thickness_note or "")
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

    def fit_to_width(self) -> None:
        """Zoom so the physical page width fits cleanly inside the current viewport width."""
        if self._page is None:
            return
        vw = float(self.parentWidget().width() if self.parentWidget() else self.width())
        vh = float(self.parentWidget().height() if self.parentWidget() else self.height())
        fit_w = max(0.1, (vw - 48.0) / max(1.0, self._page.width_mm))
        fit_scale = min(
            max(0.1, (vw - 48.0) / max(1.0, self._page.width_mm)),
            max(0.1, (vh - 48.0) / max(1.0, self._page.height_mm)),
        )
        new_zoom = max(0.25, min(8.0, fit_w / max(0.1, fit_scale)))
        self._zoom_mode = "fit_width"
        self._zoom = new_zoom
        self._pan_offset = QPointF(0.0, 0.0)
        self._invalidate_pixmap_cache()
        self._update_scroll_geometry()
        self.update()
        self.zoom_changed.emit(self._zoom)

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
            elif self._snap_grid_mm >= 1.0:
                tx = round(tx / self._snap_grid_mm) * self._snap_grid_mm

            if abs((ty + bh * 0.5) - center_y) < tol:
                ty = center_y - bh * 0.5
                self._active_guides.append(("h", center_y))
            elif abs(ty - y_min) < tol:
                ty = y_min
                self._active_guides.append(("h", y_min))
            elif self._snap_grid_mm >= 1.0:
                ty = round(ty / self._snap_grid_mm) * self._snap_grid_mm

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
        if event.button() == Qt.MouseButton.MiddleButton:
            self._drag_mode = "pan"
            self._drag_last_px = pos
            return

        if event.button() == Qt.MouseButton.RightButton:
            if self._drawing_page is not None:
                mx, my = self._px_to_mm(pos)
                for kind, eid, bbox in self._hit_index:
                    if bbox.contains_point(mx, my, margin=2.0):
                        if self._selected_kind != kind or self._selected_id != eid:
                            self._selected_kind = kind
                            self._selected_id = eid
                            self._invalidate_pixmap_cache()
                            self.element_selected.emit(kind, eid)
                            self.update()
                        break
            self._drag_mode = ""
            return

        if event.button() != Qt.MouseButton.LeftButton or self._page is None:
            return

        self._drag_started_qdrag = False
        self._click_text_candidate = None
        self._last_dirty_rect = None
        if self._drawing_page is not None:
            ox, oy, scale = self._paper_transform()
            mx, my = self._px_to_mm(pos)

            # Check resize handle of currently selected diagram, table, or image first
            if self._selected_kind in {"diagram", "table", "image"} and self._selected_id:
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
                    mods = event.modifiers()
                    multi_mod = bool(
                        mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
                    )
                    if multi_mod:
                        pair = (kind, eid)
                        if pair in self._multi_selected:
                            self._multi_selected.remove(pair)
                            if self._selected_kind == kind and self._selected_id == eid:
                                if self._multi_selected:
                                    self._selected_kind, self._selected_id = next(iter(self._multi_selected))
                                else:
                                    self._selected_kind, self._selected_id = "", ""
                        else:
                            self._multi_selected.add(pair)
                            self._selected_kind = kind
                            self._selected_id = eid
                        self.multi_selection_changed.emit(list(self._multi_selected))
                    else:
                        # Preserve multi-selection when dragging/clicking an item already inside the cluster
                        if (kind, eid) not in self._multi_selected or len(self._multi_selected) <= 1:
                            self._multi_selected = {(kind, eid)}
                        self._selected_kind = kind
                        self._selected_id = eid
                        self.multi_selection_changed.emit(list(self._multi_selected))
                    self._selected_table_cell = None
                    if kind == "table":
                        tbl = next((t for t in self._drawing_page.table_blocks if t.table_id == eid), None)
                        if tbl is not None:
                            for cell in tbl.cells:
                                if cell.bbox_mm.contains_point(mx, my, margin=0.2):
                                    self._selected_table_cell = (eid, cell.row, cell.col)
                                    self.table_cell_selected.emit(eid, cell.row, cell.col)
                                    break
                    self._drag_start_px = pos
                    self._drag_last_px = pos
                    if kind == "reserved" or multi_mod:
                        self._drag_mode = "" if multi_mod else "pan"
                        self._invalidate_pixmap_cache()
                    else:
                        if kind == "text":
                            self._click_text_candidate = eid
                        self._drag_mode = f"move_{kind}"
                        self._drag_exclude_key = (kind, eid)
                        self._invalidate_pixmap_cache()
                    self.element_selected.emit(self._selected_kind, self._selected_id)
                    self.update()
                    return

            if self._selected_kind or self._selected_id or self._multi_selected:
                self._selected_kind = ""
                self._selected_id = ""
                self._selected_table_cell = None
                self._multi_selected.clear()
                self._invalidate_pixmap_cache()
                self.multi_selection_changed.emit([])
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

        elif self._drag_mode in {"move_text", "move_table", "move_image", "move_separator"}:
            kind = self._drag_mode.replace("move_", "")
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

        elif self._drag_mode in {"resize_diagram", "resize_table", "resize_image"}:
            kind = self._drag_mode.replace("resize_", "")
            entry = self._element_paths.get((kind, self._selected_id))
            if entry is None:
                return
            orig_box = entry[2]
            ox, oy, _ = self._paper_transform()
            cur_x_mm = (pos.x() - ox) / max(1e-3, scale)
            cur_y_mm = (pos.y() - oy) / max(1e-3, scale)
            aspect = max(0.1, orig_box.height / max(1e-3, orig_box.width))
            min_w = 25.0 if kind == "table" else (12.0 if kind == "image" else 15.0)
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
        click_text_eid = self._click_text_candidate
        moved_px = (event.position() - self._drag_start_px).manhattanLength()
        self._drag_mode = ""
        self._live_ghost_box = None
        self._drag_exclude_key = None
        self._click_text_candidate = None
        self._active_guides.clear()
        self._invalidate_pixmap_cache()

        if self._drawing_page is None or ghost is None:
            self.update()
            if (
                event.button() == Qt.MouseButton.LeftButton
                and self._drawing_page is not None
                and click_text_eid is not None
                and moved_px < 4.0
                and self._selected_kind == "text"
                and self._selected_id == click_text_eid
            ):
                self.begin_inline_edit_selected()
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
            elif mode == "move_image" and kind == "image":
                dx, dy = gb.x0 - orig_box.x0, gb.y0 - orig_box.y0
                if abs(dx) >= 0.4 or abs(dy) >= 0.4:
                    self.image_moved.emit(eid, dx, dy)
            elif mode == "resize_image" and kind == "image":
                if abs(gb.width - orig_box.width) >= 0.5:
                    self.image_resized.emit(eid, gb.width)
            elif mode == "move_separator" and kind == "separator":
                dx, dy = gb.x0 - orig_box.x0, gb.y0 - orig_box.y0
                if abs(dx) >= 0.4 or abs(dy) >= 0.4:
                    self.separator_moved.emit(eid, dx, dy)

        self.update()

    def _close_inline_editor(self) -> None:
        if self._inline_editor is not None:
            ed = self._inline_editor
            self._inline_editor = None
            self._inline_target = None
            ed.blockSignals(True)
            ed._finished = True
            ed.hide()
            ed.deleteLater()

    def _on_inline_commit(self, text: str) -> None:
        target = self._inline_target
        self._close_inline_editor()
        if target is None:
            return
        mode, payload = target
        if mode == "text":
            self.inline_text_committed.emit(str(payload), text)
        elif mode == "cell":
            tbl_id, row_i, col_i = payload
            self.inline_cell_committed.emit(str(tbl_id), int(row_i), int(col_i), text)

    def begin_inline_edit_selected(self) -> bool:
        """Open live inline text cursor overlay directly on selected text block or table cell."""
        if self._drawing_page is None:
            return False
        ox, oy, scale = self._paper_transform()

        if self._selected_kind == "text" and self._selected_id:
            if self._inline_editor is not None and self._inline_target == ("text", self._selected_id):
                self._inline_editor.setFocus()
                return True
            self._close_inline_editor()
            tb = next((t for t in self._drawing_page.text_blocks if t.id == self._selected_id), None)
            if tb is None:
                return False
            rect = QRect(
                int(ox + tb.bbox_mm.x0 * scale) - 2,
                int(oy + tb.bbox_mm.y0 * scale) - 2,
                max(140, int(tb.bbox_mm.width * scale) + 12),
                max(36, int(tb.bbox_mm.height * scale) + 12),
            )
            ed = InlineTextEditOverlay(tb.text, self)
            ed.setGeometry(rect)
            ed.commit_requested.connect(self._on_inline_commit)
            ed.cancel_requested.connect(self._close_inline_editor)
            self._inline_editor = ed
            self._inline_target = ("text", tb.id)
            ed.show()
            ed.setFocus()
            return True

        if self._selected_kind == "table" and self._selected_id:
            tbl = next((t for t in self._drawing_page.table_blocks if t.table_id == self._selected_id), None)
            if tbl is None or not tbl.cells:
                return False
            sel = self._selected_table_cell
            cell = (
                next((c for c in tbl.cells if (tbl.table_id, c.row, c.col) == sel), tbl.cells[0])
                if sel is not None
                else tbl.cells[0]
            )
            target = ("cell", (tbl.table_id, cell.row, cell.col))
            if self._inline_editor is not None and self._inline_target == target:
                self._inline_editor.setFocus()
                return True
            self._close_inline_editor()
            rect = QRect(
                int(ox + cell.bbox_mm.x0 * scale),
                int(oy + cell.bbox_mm.y0 * scale),
                max(90, int(cell.bbox_mm.width * scale)),
                max(28, int(cell.bbox_mm.height * scale)),
            )
            ed = InlineTextEditOverlay(cell.text, self)
            ed.setGeometry(rect)
            ed.commit_requested.connect(self._on_inline_commit)
            ed.cancel_requested.connect(self._close_inline_editor)
            self._inline_editor = ed
            self._inline_target = target
            ed.show()
            ed.setFocus()
            return True
        self._close_inline_editor()
        return False

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._drawing_page is None:
            return
        mx, my = self._px_to_mm(event.position())
        for kind, eid, bbox in self._hit_index:
            if bbox.contains_point(mx, my, margin=2.0):
                self._selected_kind = kind
                self._selected_id = eid
                if kind == "text":
                    self.element_selected.emit(kind, eid)
                    self.begin_inline_edit_selected()
                    return
                if kind == "table":
                    tbl = next((t for t in self._drawing_page.table_blocks if t.table_id == eid), None)
                    if tbl is not None:
                        for cell in tbl.cells:
                            if cell.bbox_mm.contains_point(mx, my, margin=0.2):
                                self._selected_table_cell = (eid, cell.row, cell.col)
                                self.table_cell_selected.emit(eid, cell.row, cell.col)
                                break
                    self.element_selected.emit(kind, eid)
                    self.begin_inline_edit_selected()
                    return
                if kind == "diagram":
                    self.element_selected.emit(kind, eid)
                    self.diagram_double_clicked.emit(eid)
                    return
                break

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._inline_editor is not None:
            super().keyPressEvent(event)
            return
        if self._selected_kind and self._selected_id and event.key() in {
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
        }:
            step = 0.25 if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1.5
            dx = -step if event.key() == Qt.Key.Key_Left else (step if event.key() == Qt.Key.Key_Right else 0.0)
            dy = -step if event.key() == Qt.Key.Key_Up else (step if event.key() == Qt.Key.Key_Down else 0.0)
            if self._selected_kind == "text":
                self.text_moved.emit(self._selected_id, dx, dy)
            elif self._selected_kind == "table":
                self.table_moved.emit(self._selected_id, dx, dy)
            elif self._selected_kind == "diagram":
                self.diagram_moved.emit(self._selected_id, dx, dy)
            elif self._selected_kind == "image":
                self.image_moved.emit(self._selected_id, dx, dy)
            elif self._selected_kind == "separator":
                self.separator_moved.emit(self._selected_id, dx, dy)
            event.accept()
            return
        super().keyPressEvent(event)

    def build_element_context_menu(self) -> QMenu:
        """Create right-click context menu for moving, duplicating, or deleting the selected element."""
        menu = QMenu(self)
        has_sel = bool(self._selected_kind and self._selected_id)

        act_prev = menu.addAction("Move to Previous Page")
        act_prev.setEnabled(has_sel and self._page_index > 0)
        act_prev.triggered.connect(self.request_move_prev_page.emit)

        act_next = menu.addAction("Move to Next Page")
        act_next.setEnabled(has_sel)
        act_next.triggered.connect(self.request_move_next_page.emit)

        act_page = menu.addAction("Move to Page...")
        act_page.setEnabled(has_sel)
        act_page.triggered.connect(self.request_move_to_page.emit)

        menu.addSeparator()

        act_dup = menu.addAction("Duplicate")
        act_dup.setEnabled(has_sel)
        act_dup.triggered.connect(self.request_duplicate_element.emit)

        act_del = menu.addAction("Delete")
        act_del.setEnabled(has_sel)
        act_del.triggered.connect(self.request_delete_element.emit)

        return menu

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if self._page is None:
            return
        if self._drawing_page is not None:
            mx, my = self._px_to_mm(QPointF(event.pos()))
            for kind, eid, bbox in self._hit_index:
                if bbox.contains_point(mx, my, margin=2.0):
                    if self._selected_kind != kind or self._selected_id != eid:
                        self._selected_kind = kind
                        self._selected_id = eid
                        self._invalidate_pixmap_cache()
                        self.element_selected.emit(kind, eid)
                        self.update()
                    break
        menu = self.build_element_context_menu()
        menu.exec(event.globalPos())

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
            self._show_margins,
            self._show_layout_bounds,
            self._show_rulers,
            self._printable_rect_mm,
            tuple(sorted(self._overflow_stroke_indices)),
            self._page_number_text,
            self._book_thickness_note,
            self._active_pass_index,
            len(self._pass_plans),
            self._selected_kind,
            self._selected_id,
            self._selected_table_cell,
            len(self._multi_selected),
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
                show_margins=self._show_margins,
                show_layout_bounds=self._show_layout_bounds,
                pass_plans=self._pass_plans,
                active_pass_index=self._active_pass_index,
                selected_kind="" if self._drag_exclude_key is not None else self._selected_kind,
                selected_id="" if self._drag_exclude_key is not None else self._selected_id,
                selected_table_cell=self._selected_table_cell,
                multi_selected=self._multi_selected,
                live_ghost_box=None,
                active_guides=None,
                show_selection_handles=(self._drag_exclude_key is None),
                compact_mode=False,
                compiled_hw_path=self._compiled_hw_path if self._drag_exclude_key is None else None,
                compiled_diag_path=self._compiled_diag_path if self._drag_exclude_key is None else None,
                compiled_pen_up_path=self._compiled_pen_up_path,
                exclude_element=self._drag_exclude_key,
                printable_rect_mm=self._printable_rect_mm,
                overflow_stroke_indices=self._overflow_stroke_indices,
                page_number_text=self._page_number_text,
                book_thickness_note=self._book_thickness_note,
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

        if self._show_rulers:
            _draw_rulers_overlay(
                painter,
                widget_rect=self.rect(),
                origin_x=ox,
                origin_y=oy,
                scale=scale,
                pw_mm=pw,
                ph_mm=ph,
                pal=pal,
            )

        self._last_paint_ms = (time.perf_counter() - t0) * 1000.0
