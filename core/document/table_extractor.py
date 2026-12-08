"""Structured table extraction pipeline for PDF vector/text tables, raster/OCR tables, and DOCX tables."""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

import cv2
import numpy as np
import pymupdf
import pytesseract

from core.diagram.diagram_models import BBox, ExtractedTable, TableCell
from core.diagram.pdf_graphics_extractor import PDFTextSpan, PDFVectorPrimitive
from core.document.ocr_utils import (
    is_tesseract_available,
    is_windows_ocr_available,
    run_windows_ocr_with_boxes,
)

logger = logging.getLogger(__name__)


def _cluster_coords(values: list[float], tol: float = 2.5) -> list[float]:
    if not values:
        return []
    ordered = sorted(values)
    clusters: list[list[float]] = [[ordered[0]]]
    for v in ordered[1:]:
        if abs(v - clusters[-1][-1]) <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [round(sum(c) / len(c), 2) for c in clusters]


def _normalize_cell_text(spans: list[PDFTextSpan]) -> str:
    if not spans:
        return ""
    ordered = sorted(spans, key=lambda s: (round(s.bbox.y0 / 4.0), s.bbox.x0))
    lines: list[list[PDFTextSpan]] = [[ordered[0]]]
    for sp in ordered[1:]:
        prev = lines[-1][-1]
        if abs(sp.bbox.center[1] - prev.bbox.center[1]) <= max(5.0, min(sp.font_size, prev.font_size) * 0.65):
            lines[-1].append(sp)
        else:
            lines.append([sp])
    line_strs: list[str] = []
    for line in lines:
        line.sort(key=lambda s: s.bbox.x0)
        line_strs.append(" ".join(s.text.strip() for s in line if s.text.strip()))
    return "\n".join(s for s in line_strs if s).strip()


def classify_text_block_kind(text: str) -> str:
    """Classify a text block as heading, numbered_list, or paragraph cleanly."""
    clean = text.strip()
    if not clean:
        return "paragraph"
    lines = [ln.strip() for ln in clean.splitlines() if ln.strip()]
    numbered_lines = sum(1 for ln in lines if re.match(r"^\d+[\.\)]\s+\S", ln))
    if numbered_lines >= 2 or (len(lines) == 1 and re.match(r"^\d+[\.\)]\s+\S", lines[0])):
        return "numbered_list"
    if len(lines) == 1 and len(clean) <= 58 and not clean.endswith((".", "!", "?", ":")):
        if not re.match(r"^(Aim|Theory|Result|Note)\s*:", clean, re.IGNORECASE):
            return "heading"
    return "paragraph"


class StructuredTableExtractor:
    """Extracts structured row/column tables from PDF vector drawings/text, images (OCR), and DOCX."""

    def extract_pdf_tables(
        self,
        page: pymupdf.Page,
        page_number: int,
        text_spans: list[PDFTextSpan],
        vector_primitives: list[PDFVectorPrimitive],
        text_blocks: list[tuple[BBox, str]],
    ) -> list[ExtractedTable]:
        """Detect structured tables on a PyMuPDF page with accurate rows, columns, spans, and cell text."""
        extracted: list[ExtractedTable] = []
        raw_tables: list[Any] = []
        try:
            found = page.find_tables()
            raw_tables = list(getattr(found, "tables", []) or [])
        except Exception as exc:
            logger.debug("PyMuPDF find_tables failed on page %d: %s", page_number, exc)

        for idx, tbl in enumerate(raw_tables, start=1):
            tx0, ty0, tx1, ty1 = tbl.bbox
            tbbox = BBox(x0=float(tx0), y0=float(ty0), x1=float(tx1), y1=float(ty1))
            if tbbox.width < 40.0 or tbbox.height < 20.0:
                continue

            structured = self._build_pdf_table_from_region(
                table_id=f"tbl_p{page_number}_{idx}",
                page_number=page_number,
                tbbox=tbbox,
                pymupdf_table=tbl,
                text_spans=text_spans,
                vector_primitives=vector_primitives,
                text_blocks=text_blocks,
            )
            if structured is not None:
                extracted.append(structured)

        # Fallback: vector-grid table discovery if find_tables found none
        if not extracted:
            grid_candidates = self._detect_vector_grid_regions(vector_primitives, text_spans)
            for idx, (gb, vx, hy) in enumerate(grid_candidates, start=1):
                structured = self._build_table_from_grid(
                    table_id=f"tbl_p{page_number}_{idx}",
                    page_number=page_number,
                    tbbox=gb,
                    vx=vx,
                    hy=hy,
                    text_spans=text_spans,
                    vector_primitives=vector_primitives,
                    text_blocks=text_blocks,
                    source_kind="pdf_vector",
                )
                if structured is not None:
                    extracted.append(structured)

        return extracted

    def _build_pdf_table_from_region(
        self,
        *,
        table_id: str,
        page_number: int,
        tbbox: BBox,
        pymupdf_table: Any,
        text_spans: list[PDFTextSpan],
        vector_primitives: list[PDFVectorPrimitive],
        text_blocks: list[tuple[BBox, str]],
    ) -> ExtractedTable | None:
        # Collect candidate border X and Y positions from PDF drawings + PyMuPDF table cells
        cand_x: list[float] = [tbbox.x0, tbbox.x1]
        cand_y: list[float] = [tbbox.y0, tbbox.y1]

        for row in getattr(pymupdf_table, "rows", []) or []:
            for cell in getattr(row, "cells", []) or []:
                if cell is not None:
                    cand_x.extend([float(cell[0]), float(cell[2])])
                    cand_y.extend([float(cell[1]), float(cell[3])])

        # Also inspect thin vector line/border primitives (border edges are accurate outer dividers)
        inside_prims = [p for p in vector_primitives if tbbox.intersects(p.bbox)]
        for p in inside_prims:
            if p.kind == "line":
                if abs(p.bbox.x1 - p.bbox.x0) <= 2.0 and p.bbox.height >= 8.0:
                    cand_x.append(p.bbox.center[0])
                if abs(p.bbox.y1 - p.bbox.y0) <= 2.0 and p.bbox.width >= 15.0:
                    cand_y.append(p.bbox.center[1])
            elif p.kind == "rect":
                # Border-strip thin rects give exact grid dividers
                if p.bbox.width <= 2.0 and p.bbox.height >= 8.0:
                    cand_x.append(p.bbox.center[0])
                if p.bbox.height <= 2.0 and p.bbox.width >= 15.0:
                    cand_y.append(p.bbox.center[1])

        vx = _cluster_coords(cand_x, tol=2.2)
        hy = _cluster_coords(cand_y, tol=2.2)
        if len(vx) < 2 or len(hy) < 2:
            return None

        spans_in_tbl = [sp for sp in text_spans if tbbox.contains_point(*sp.bbox.center, margin=2.0)]

        # Collapse empty padding sub-columns (such as 5pt inner cell margins creating extra empty columns in Word PDFs)
        vx = self._collapse_empty_grid_columns(vx, hy, spans_in_tbl)
        hy = self._collapse_empty_grid_rows(vx, hy, spans_in_tbl)

        if len(vx) < 3 or len(hy) < 3:
            # Need at least 2 columns or 2 rows to qualify as a real structured table
            if len(vx) < 3 and len(hy) < 3:
                return None

        return self._build_table_from_grid(
            table_id=table_id,
            page_number=page_number,
            tbbox=tbbox,
            vx=vx,
            hy=hy,
            text_spans=spans_in_tbl,
            vector_primitives=inside_prims,
            text_blocks=text_blocks,
            source_kind="pdf_vector",
        )

    def _collapse_empty_grid_columns(
        self,
        vx: list[float],
        hy: list[float],
        spans: list[PDFTextSpan],
    ) -> list[float]:
        if len(vx) <= 2:
            return vx
        kept_cols: list[tuple[float, float]] = []
        for c in range(len(vx) - 1):
            x0, x1 = vx[c], vx[c + 1]
            col_w = x1 - x0
            col_spans = [
                sp for sp in spans
                if (x0 - 1.5 <= sp.bbox.center[0] <= x1 + 1.5) and sp.text.strip()
            ]
            # Keep column if it carries text OR is genuinely wide empty column (>18pt)
            has_content = len(col_spans) > 0
            if not has_content and col_w < 18.0:
                # Merge empty padding strip into left neighbor if one exists, else expand next
                if kept_cols:
                    px0, _ = kept_cols[-1]
                    kept_cols[-1] = (px0, x1)
                else:
                    # Will extend next kept col's left bound via vx cleanup
                    kept_cols.append((x0, x1))
            else:
                if kept_cols and not any(
                    (kept_cols[-1][0] - 1.5 <= sp.bbox.center[0] <= kept_cols[-1][1] + 1.5) and sp.text.strip()
                    for sp in spans
                ) and (kept_cols[-1][1] - kept_cols[-1][0]) < 18.0:
                    kept_cols[-1] = (kept_cols[-1][0], x1)
                else:
                    kept_cols.append((x0, x1))

        if not kept_cols:
            return vx
        out = [kept_cols[0][0]]
        for _, kx1 in kept_cols:
            if kx1 > out[-1] + 2.0:
                out.append(kx1)
        return out

    def _collapse_empty_grid_rows(
        self,
        vx: list[float],
        hy: list[float],
        spans: list[PDFTextSpan],
    ) -> list[float]:
        if len(hy) <= 2:
            return hy
        kept_rows: list[tuple[float, float]] = []
        for r in range(len(hy) - 1):
            y0, y1 = hy[r], hy[r + 1]
            row_h = y1 - y0
            row_spans = [
                sp for sp in spans
                if (y0 - 1.5 <= sp.bbox.center[1] <= y1 + 1.5) and sp.text.strip()
            ]
            if not row_spans and row_h < 10.0:
                if kept_rows:
                    py0, _ = kept_rows[-1]
                    kept_rows[-1] = (py0, y1)
                else:
                    kept_rows.append((y0, y1))
            else:
                if kept_rows and not any(
                    (kept_rows[-1][0] - 1.5 <= sp.bbox.center[1] <= kept_rows[-1][1] + 1.5) and sp.text.strip()
                    for sp in spans
                ) and (kept_rows[-1][1] - kept_rows[-1][0]) < 10.0:
                    kept_rows[-1] = (kept_rows[-1][0], y1)
                else:
                    kept_rows.append((y0, y1))

        if not kept_rows:
            return hy
        out = [kept_rows[0][0]]
        for _, ky1 in kept_rows:
            if ky1 > out[-1] + 2.0:
                out.append(ky1)
        return out

    def _detect_vector_grid_regions(
        self,
        prims: list[PDFVectorPrimitive],
        text_spans: list[PDFTextSpan],
    ) -> list[tuple[BBox, list[float], list[float]]]:
        """Fallback table discovery from horizontal/vertical grid lines."""
        h_lines = [p for p in prims if p.bbox.height <= 2.5 and p.bbox.width >= 60.0]
        v_lines = [p for p in prims if p.bbox.width <= 2.5 and p.bbox.height >= 24.0]
        if len(h_lines) < 3 or len(v_lines) < 3:
            return []
        xs = _cluster_coords([v.bbox.center[0] for v in v_lines], tol=3.0)
        ys = _cluster_coords([h.bbox.center[1] for h in h_lines], tol=3.0)
        if len(xs) < 3 or len(ys) < 3:
            return []
        gb = BBox(x0=xs[0], y0=ys[0], x1=xs[-1], y1=ys[-1])
        inside_spans = [s for s in text_spans if gb.contains_point(*s.bbox.center, margin=2.0)]
        if len(inside_spans) < 2:
            return []
        xs = self._collapse_empty_grid_columns(xs, ys, inside_spans)
        ys = self._collapse_empty_grid_rows(xs, ys, inside_spans)
        return [(gb, xs, ys)] if len(xs) >= 3 and len(ys) >= 3 else []

    def _build_table_from_grid(
        self,
        *,
        table_id: str,
        page_number: int,
        tbbox: BBox,
        vx: list[float],
        hy: list[float],
        text_spans: list[PDFTextSpan],
        vector_primitives: list[PDFVectorPrimitive],
        text_blocks: list[tuple[BBox, str]],
        source_kind: str,
    ) -> ExtractedTable | None:
        rows_cnt = len(hy) - 1
        cols_cnt = len(vx) - 1
        if rows_cnt < 1 or cols_cnt < 1:
            return None

        total_w = max(1.0, vx[-1] - vx[0])
        total_h = max(1.0, hy[-1] - hy[0])
        col_ratios = [round((vx[c + 1] - vx[c]) / total_w, 4) for c in range(cols_cnt)]
        row_ratios = [round((hy[r + 1] - hy[r]) / total_h, 4) for r in range(rows_cnt)]

        # Find optional short heading immediately above table
        title = ""
        for blk_box, blk_txt in text_blocks:
            gap_y = tbbox.y0 - blk_box.y1
            if -2.0 <= gap_y <= 24.0 and abs(blk_box.x0 - tbbox.x0) <= 35.0:
                clean_t = blk_txt.strip()
                if 2 <= len(clean_t) <= 64 and "\n" not in clean_t:
                    title = clean_t
                    break

        # Detect merged cells by checking internal divider strokes between neighbors
        v_segments = [
            p.bbox for p in vector_primitives
            if p.bbox.width <= 3.0 and p.bbox.height >= 6.0
        ]
        h_segments = [
            p.bbox for p in vector_primitives
            if p.bbox.height <= 3.0 and p.bbox.width >= 10.0
        ]

        def _has_v_divider(x_boundary: float, y0: float, y1: float) -> bool:
            if not v_segments:
                return True
            mid_y = (y0 + y1) * 0.5
            for sb in v_segments:
                if abs(sb.center[0] - x_boundary) <= 3.5 and sb.y0 - 3.0 <= mid_y <= sb.y1 + 3.0:
                    return True
            return False

        def _has_h_divider(y_boundary: float, x0: float, x1: float) -> bool:
            if not h_segments:
                return True
            mid_x = (x0 + x1) * 0.5
            for sb in h_segments:
                if abs(sb.center[1] - y_boundary) <= 3.5 and sb.x0 - 3.0 <= mid_x <= sb.x1 + 3.0:
                    return True
            return False

        visited: set[tuple[int, int]] = set()
        cells: list[TableCell] = []

        for r in range(rows_cnt):
            for c in range(cols_cnt):
                if (r, c) in visited:
                    continue
                c_end = c + 1
                while c_end < cols_cnt and not _has_v_divider(vx[c_end], hy[r], hy[r + 1]):
                    # Only merge horizontally if next cell has no conflicting text spans of its own
                    next_spans = [
                        sp for sp in text_spans
                        if vx[c_end] <= sp.bbox.center[0] <= vx[c_end + 1]
                        and hy[r] <= sp.bbox.center[1] <= hy[r + 1]
                    ]
                    if next_spans:
                        break
                    c_end += 1

                r_end = r + 1
                while r_end < rows_cnt and not _has_h_divider(hy[r_end], vx[c], vx[c_end]):
                    next_spans = [
                        sp for sp in text_spans
                        if vx[c] <= sp.bbox.center[0] <= vx[c_end]
                        and hy[r_end] <= sp.bbox.center[1] <= hy[r_end + 1]
                    ]
                    if next_spans:
                        break
                    r_end += 1

                for rr in range(r, r_end):
                    for cc in range(c, c_end):
                        visited.add((rr, cc))

                cell_box = BBox(x0=vx[c], y0=hy[r], x1=vx[c_end], y1=hy[r_end])
                cell_spans = [
                    sp for sp in text_spans
                    if (cell_box.x0 - 1.5 <= sp.bbox.center[0] <= cell_box.x1 + 1.5)
                    and (cell_box.y0 - 1.5 <= sp.bbox.center[1] <= cell_box.y1 + 1.5)
                ]
                cell_txt = _normalize_cell_text(cell_spans)
                # Replace explicit line break inside cell paragraph wrap with clean space so handwritten cell wraps naturally to target cell width
                cell_txt_clean = re.sub(r"\s*\n\s*", " ", cell_txt).strip()

                align = "left"
                if cell_spans:
                    min_left = min(sp.bbox.x0 for sp in cell_spans) - cell_box.x0
                    min_right = cell_box.x1 - max(sp.bbox.x1 for sp in cell_spans)
                    if abs(min_left - min_right) <= 4.0 and min_left > 8.0:
                        align = "center"
                    elif min_right < 8.0 and min_left > min_right * 2.5:
                        align = "right"

                cells.append(
                    TableCell(
                        row=r,
                        col=c,
                        row_span=r_end - r,
                        col_span=c_end - c,
                        bbox_pt=cell_box,
                        text=cell_txt_clean,
                        confidence=0.96 if cell_spans else 0.8,
                        alignment=align,  # type: ignore[arg-type]
                        is_header=(r == 0),
                    )
                )

        if not any(cell.text.strip() for cell in cells):
            return None

        return ExtractedTable(
            id=table_id,
            page_number=page_number,
            title=title,
            bbox_pt=BBox(x0=vx[0], y0=hy[0], x1=vx[-1], y1=hy[-1]),
            rows_count=rows_cnt,
            cols_count=cols_cnt,
            col_widths_ratio=col_ratios,
            row_heights_ratio=row_ratios,
            horizontal_borders_pt=hy,
            vertical_borders_pt=vx,
            cells=cells,
            source_kind=source_kind,  # type: ignore[arg-type]
            confidence=0.94,
        )

    def extract_tables_from_image(
        self,
        bgr: np.ndarray,
        *,
        page_number: int = 1,
        page_width_pt: float = 595.0,
        page_height_pt: float = 842.0,
        tesseract_cmd: str | None = None,
    ) -> list[ExtractedTable]:
        """Extract grid-structured tables from scanned/image documents using morphological H/V line detection + OCR."""
        if bgr is None or bgr.size == 0 or bgr.ndim != 3:
            return []
        h_px, w_px = bgr.shape[:2]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        inv = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 19, 10
        )

        h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(25, w_px // 14), 1))
        v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h_px // 18)))
        h_lines = cv2.dilate(cv2.erode(inv, h_kernel), h_kernel)
        v_lines = cv2.dilate(cv2.erode(inv, v_kernel), v_kernel)
        grid = cv2.bitwise_or(h_lines, v_lines)
        grid = cv2.dilate(grid, np.ones((3, 3), np.uint8))

        contours, _ = cv2.findContours(grid, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        tess_ok = is_tesseract_available(tesseract_cmd)
        win_ok = is_windows_ocr_available()
        tables: list[ExtractedTable] = []

        for idx, cnt in enumerate(contours, start=1):
            x, y, bw, bh = cv2.boundingRect(cnt)
            if bw < max(80, int(w_px * 0.25)) or bh < max(50, int(h_px * 0.08)):
                continue

            sub_h = h_lines[y : y + bh, x : x + bw]
            sub_v = v_lines[y : y + bh, x : x + bw]
            row_proj = np.where(np.sum(sub_h > 0, axis=1) > bw * 0.45)[0]
            col_proj = np.where(np.sum(sub_v > 0, axis=0) > bh * 0.45)[0]

            ry = _cluster_coords([float(v) for v in row_proj], tol=6.0)
            cx = _cluster_coords([float(v) for v in col_proj], tol=6.0)
            if len(cx) < 3 or len(ry) < 3:
                continue

            sx = page_width_pt / max(1.0, float(w_px))
            sy = page_height_pt / max(1.0, float(h_px))
            vx_pt = [round((x + v) * sx, 2) for v in cx]
            hy_pt = [round((y + v) * sy, 2) for v in ry]
            rows_cnt = len(hy_pt) - 1
            cols_cnt = len(vx_pt) - 1
            total_w = max(1.0, vx_pt[-1] - vx_pt[0])
            total_h = max(1.0, hy_pt[-1] - hy_pt[0])

            # Run OCR per cell or across cropped table image
            cells: list[TableCell] = []
            for r in range(rows_cnt):
                for c in range(cols_cnt):
                    px0 = max(0, x + int(cx[c]) + 2)
                    py0 = max(0, y + int(ry[r]) + 2)
                    px1 = min(w_px, x + int(cx[c + 1]) - 2)
                    py1 = min(h_px, y + int(ry[r + 1]) - 2)
                    cell_text, conf = "", 0.0
                    if px1 > px0 + 4 and py1 > py0 + 4:
                        crop = bgr[py0:py1, px0:px1]
                        if tess_ok:
                            try:
                                g_crop = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                                up = cv2.resize(g_crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
                                cell_text = " ".join(pytesseract.image_to_string(up, config="--psm 6").split())
                                conf = 0.82 if cell_text else 0.2
                            except Exception:
                                cell_text = ""
                        elif win_ok:
                            ocr_lines = run_windows_ocr_with_boxes(crop, upscale=2.2)
                            cell_text = " ".join(t for t, _, _ in ocr_lines).strip()
                            conf = 0.85 if cell_text else 0.2

                    cells.append(
                        TableCell(
                            row=r,
                            col=c,
                            bbox_pt=BBox(x0=vx_pt[c], y0=hy_pt[r], x1=vx_pt[c + 1], y1=hy_pt[r + 1]),
                            text=cell_text,
                            confidence=conf,
                            is_header=(r == 0),
                        )
                    )

            tables.append(
                ExtractedTable(
                    id=f"tbl_img_p{page_number}_{idx}",
                    page_number=page_number,
                    bbox_pt=BBox(x0=vx_pt[0], y0=hy_pt[0], x1=vx_pt[-1], y1=hy_pt[-1]),
                    rows_count=rows_cnt,
                    cols_count=cols_cnt,
                    col_widths_ratio=[round((vx_pt[c + 1] - vx_pt[c]) / total_w, 4) for c in range(cols_cnt)],
                    row_heights_ratio=[round((hy_pt[r + 1] - hy_pt[r]) / total_h, 4) for r in range(rows_cnt)],
                    horizontal_borders_pt=hy_pt,
                    vertical_borders_pt=vx_pt,
                    cells=cells,
                    source_kind="ocr_raster",
                    confidence=0.84 if (tess_ok or win_ok) else 0.45,
                )
            )
        return tables

    def extract_docx_table(self, doc_table: Any, *, table_id: str, page_number: int) -> ExtractedTable | None:
        """Convert a python-docx Table object into a structured ExtractedTable."""
        n_rows = len(doc_table.rows)
        n_cols = len(doc_table.columns) if doc_table.rows else 0
        if n_rows < 1 or n_cols < 1:
            return None

        col_w = 480.0 / n_cols
        row_h = 24.0
        vx = [round(col_w * c, 2) for c in range(n_cols + 1)]
        hy = [round(row_h * r, 2) for r in range(n_rows + 1)]
        cells: list[TableCell] = []
        seen_tcs: set[int] = set()
        for r, row in enumerate(doc_table.rows):
            for c, cell in enumerate(row.cells[:n_cols]):
                tc_id = id(cell._tc)
                if tc_id in seen_tcs:
                    continue
                seen_tcs.add(tc_id)
                clean = " ".join(cell.text.split())
                cells.append(
                    TableCell(
                        row=r,
                        col=c,
                        bbox_pt=BBox(x0=vx[c], y0=hy[r], x1=vx[c + 1], y1=hy[r + 1]),
                        text=clean,
                        confidence=0.98,
                        is_header=(r == 0),
                    )
                )

        return ExtractedTable(
            id=table_id or f"tbl_{uuid.uuid4().hex[:8]}",
            page_number=page_number,
            bbox_pt=BBox(x0=0.0, y0=0.0, x1=vx[-1], y1=hy[-1]),
            rows_count=n_rows,
            cols_count=n_cols,
            col_widths_ratio=[round(1.0 / n_cols, 4)] * n_cols,
            row_heights_ratio=[round(1.0 / n_rows, 4)] * n_rows,
            horizontal_borders_pt=hy,
            vertical_borders_pt=vx,
            cells=cells,
            source_kind="docx",
            confidence=0.98,
        )
