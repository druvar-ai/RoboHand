"""PyMuPDF extraction of PDF text blocks, vector drawings, embedded images, and table regions."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import cv2
import numpy as np
import pymupdf

from core.diagram.diagram_models import BBox

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.diagram.diagram_models import ExtractedTable

logger = logging.getLogger(__name__)


@dataclass
class PDFTextSpan:
    """Single PDF text span with page coordinates."""

    text: str
    bbox: BBox
    font_size: float


@dataclass
class PDFVectorPrimitive:
    """Single PDF vector drawing item extracted via PyMuPDF."""

    kind: str  # "rect", "line", "curve", "path"
    bbox: BBox
    points: list[tuple[float, float]] = field(default_factory=list)
    stroke_width: float = 1.0
    is_filled: bool = False


@dataclass
class PDFEmbeddedImage:
    """Embedded raster image extracted from a PDF page with its page placement bbox."""

    xref: int
    bbox: BBox
    bgr: np.ndarray
    width_px: int
    height_px: int


@dataclass
class PDFPageGraphics:
    """Complete structural extraction for one PDF page."""

    page_number: int
    width_pt: float
    height_pt: float
    text_blocks: list[tuple[BBox, str]] = field(default_factory=list)
    text_spans: list[PDFTextSpan] = field(default_factory=list)
    vector_primitives: list[PDFVectorPrimitive] = field(default_factory=list)
    embedded_images: list[PDFEmbeddedImage] = field(default_factory=list)
    table_bboxes: list[BBox] = field(default_factory=list)
    extracted_tables: list["ExtractedTable"] = field(default_factory=list)
    rendered_bgr: np.ndarray | None = None


class PDFGraphicsExtractor:
    """Extracts vector drawings, embedded images, text spans, and table bounds from PDF pages."""

    def extract_page(
        self,
        doc: pymupdf.Document,
        page_index: int,
        *,
        render_dpi: int = 200,
    ) -> PDFPageGraphics:
        page = doc[page_index]
        page_rect = page.rect
        result = PDFPageGraphics(
            page_number=page_index + 1,
            width_pt=float(page_rect.width),
            height_pt=float(page_rect.height),
        )

        # 1. Extract text blocks and detailed spans
        raw_dict = page.get_text("dict")
        for blk in raw_dict.get("blocks", []):
            if blk.get("type") != 0:
                continue
            bx0, by0, bx1, by1 = blk["bbox"]
            blk_lines: list[str] = []
            for line in blk.get("lines", []):
                span_texts: list[str] = []
                for span in line.get("spans", []):
                    stxt = span.get("text", "")
                    if stxt.strip():
                        sx0, sy0, sx1, sy1 = span["bbox"]
                        result.text_spans.append(
                            PDFTextSpan(
                                text=stxt.strip(),
                                bbox=BBox(x0=float(sx0), y0=float(sy0), x1=float(sx1), y1=float(sy1)),
                                font_size=float(span.get("size", 10.0)),
                            )
                        )
                    span_texts.append(stxt)
                joined = "".join(span_texts).strip()
                if joined:
                    blk_lines.append(joined)
            full_blk = "\n".join(blk_lines).strip()
            if full_blk:
                result.text_blocks.append(
                    (BBox(x0=float(bx0), y0=float(by0), x1=float(bx1), y1=float(by1)), full_blk)
                )

        # 2. Extract table bounding boxes via PyMuPDF find_tables (if available)
        try:
            tables = page.find_tables()
            for tbl in getattr(tables, "tables", []):
                tx0, ty0, tx1, ty1 = tbl.bbox
                result.table_bboxes.append(
                    BBox(x0=float(tx0), y0=float(ty0), x1=float(tx1), y1=float(ty1))
                )
        except Exception as exc:
            logger.debug("find_tables skipped on page %d: %s", page_index + 1, exc)

        # 3. Extract PDF vector drawings (splitting compound paths with multiple 're'/'l' items)
        for d in page.get_drawings():
            rect = d.get("rect")
            if rect is None:
                continue
            overall_bbox = BBox(x0=float(rect.x0), y0=float(rect.y0), x1=float(rect.x1), y1=float(rect.y1))
            if overall_bbox.width < 1.0 and overall_bbox.height < 1.0:
                continue
            items = d.get("items", [])
            is_filled = d.get("fill") is not None
            width_pt = float(d.get("width") or 1.0)

            # Decompose individual rect and line primitives when present in compound path
            if items and all(it[0] in {"re", "l"} for it in items):
                for it in items:
                    if it[0] == "re":
                        r = it[1]
                        rb = BBox(x0=float(r.x0), y0=float(r.y0), x1=float(r.x1), y1=float(r.y1))
                        if rb.width >= 1.0 or rb.height >= 1.0:
                            result.vector_primitives.append(
                                PDFVectorPrimitive(
                                    kind="rect",
                                    bbox=rb,
                                    points=[
                                        (rb.x0, rb.y0),
                                        (rb.x1, rb.y0),
                                        (rb.x1, rb.y1),
                                        (rb.x0, rb.y1),
                                    ],
                                    stroke_width=width_pt,
                                    is_filled=is_filled,
                                )
                            )
                    elif it[0] == "l":
                        p0, p1 = it[1], it[2]
                        lb = BBox(
                            x0=float(min(p0.x, p1.x)),
                            y0=float(min(p0.y, p1.y)),
                            x1=float(max(p0.x, p1.x)),
                            y1=float(max(p0.y, p1.y)),
                        )
                        if lb.width >= 1.0 or lb.height >= 1.0:
                            result.vector_primitives.append(
                                PDFVectorPrimitive(
                                    kind="line",
                                    bbox=lb,
                                    points=[(float(p0.x), float(p0.y)), (float(p1.x), float(p1.y))],
                                    stroke_width=width_pt,
                                    is_filled=False,
                                )
                            )
                continue

            pts: list[tuple[float, float]] = []
            kinds = {it[0] for it in items}
            for it in items:
                if it[0] == "l":
                    pts.append((float(it[1].x), float(it[1].y)))
                    pts.append((float(it[2].x), float(it[2].y)))
                elif it[0] == "re":
                    r = it[1]
                    pts = [
                        (float(r.x0), float(r.y0)),
                        (float(r.x1), float(r.y0)),
                        (float(r.x1), float(r.y1)),
                        (float(r.x0), float(r.y1)),
                    ]
                elif it[0] == "c":
                    pts.append((float(it[1].x), float(it[1].y)))
                    pts.append((float(it[4].x), float(it[4].y)))

            kind = "curve" if "c" in kinds else "path"
            result.vector_primitives.append(
                PDFVectorPrimitive(
                    kind=kind,
                    bbox=overall_bbox,
                    points=pts,
                    stroke_width=width_pt,
                    is_filled=is_filled,
                )
            )

        # 4. Extract embedded raster images with exact page placement bounding boxes
        seen_xrefs: set[tuple[int, int, int]] = set()
        for info in page.get_image_info(xrefs=True):
            xref = int(info.get("xref", 0))
            if xref <= 0:
                continue
            bx0, by0, bx1, by1 = info["bbox"]
            key = (xref, int(bx0), int(by0))
            if key in seen_xrefs:
                continue
            seen_xrefs.add(key)

            try:
                img_dict = doc.extract_image(xref)
                raw_bytes = img_dict["image"]
                arr = np.frombuffer(raw_bytes, dtype=np.uint8)
                bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if bgr is None or bgr.size == 0:
                    continue
                h, w = bgr.shape[:2]
                # Skip tiny bullet icons or 1px decorative rules
                if w < 40 or h < 40:
                    continue
                result.embedded_images.append(
                    PDFEmbeddedImage(
                        xref=xref,
                        bbox=BBox(x0=float(bx0), y0=float(by0), x1=float(bx1), y1=float(by1)),
                        bgr=bgr,
                        width_px=w,
                        height_px=h,
                    )
                )
            except Exception as exc:
                logger.warning("Could not extract embedded image xref=%d on page %d: %s", xref, page_index + 1, exc)

        # 5. Render page at target DPI for raster fallback / verification
        pix = page.get_pixmap(dpi=render_dpi)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        if pix.n == 4:
            result.rendered_bgr = cv2.cvtColor(img, cv2.COLOR_RGBA2BGR)
        elif pix.n == 3:
            result.rendered_bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
        else:
            result.rendered_bgr = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)

        # 6. Structured table extraction (PDF vector grid/text spans, or raster OCR fallback)
        from core.document.table_extractor import StructuredTableExtractor

        tbl_extractor = StructuredTableExtractor()
        result.extracted_tables = tbl_extractor.extract_pdf_tables(
            page,
            page_index + 1,
            result.text_spans,
            result.vector_primitives,
            result.text_blocks,
        )
        if not result.extracted_tables and not result.text_spans and result.rendered_bgr is not None:
            result.extracted_tables = tbl_extractor.extract_tables_from_image(
                result.rendered_bgr,
                page_number=page_index + 1,
                page_width_pt=result.width_pt,
                page_height_pt=result.height_pt,
            )
        for et in result.extracted_tables:
            if not any(tb.intersects(et.bbox_pt) for tb in result.table_bboxes):
                result.table_bboxes.append(et.bbox_pt)

        return result
