"""Orchestrates PDF and image diagram detection using PyMuPDF vector/image extraction and OpenCV CV."""

from __future__ import annotations

import logging
import math
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from core.diagram.diagram_classifier import DiagramClassifier
from core.diagram.diagram_models import (
    BBox,
    DetectedDiagram,
    DiagramConnector,
    DiagramShape,
    DocumentContentBlock,
)
from core.diagram.diagram_text_extractor import DiagramTextExtractor
from core.diagram.diagram_validator import DiagramValidator
from core.diagram.pdf_graphics_extractor import PDFGraphicsExtractor, PDFPageGraphics, PDFVectorPrimitive
from core.diagram.raster_diagram_detector import RasterDiagramDetector
from core.geometry.strokes import Point2D

logger = logging.getLogger(__name__)


def _encode_png_pair(bgr: np.ndarray, thumb_max_w: int = 280) -> tuple[bytes, bytes, int, int]:
    h, w = bgr.shape[:2]
    ok_full, buf_full = cv2.imencode(".png", bgr)
    full_bytes = buf_full.tobytes() if ok_full else b""

    scale = min(1.0, thumb_max_w / max(1, w))
    tw = max(1, int(w * scale))
    th = max(1, int(h * scale))
    thumb = cv2.resize(bgr, (tw, th), interpolation=cv2.INTER_AREA) if scale < 1.0 else bgr
    ok_th, buf_th = cv2.imencode(".png", thumb)
    thumb_bytes = buf_th.tobytes() if ok_th else full_bytes
    return full_bytes, thumb_bytes, w, h


class PDFDiagramDetector:
    """Detects diagrams across PDF pages (embedded images, vector clusters, raster fallback, and manual regions)."""

    def __init__(self, tesseract_cmd: str | None = None) -> None:
        self.tesseract_cmd = tesseract_cmd
        self.pdf_extractor = PDFGraphicsExtractor()
        self.raster_detector = RasterDiagramDetector()
        self.text_extractor = DiagramTextExtractor()
        self.classifier = DiagramClassifier()
        self.validator = DiagramValidator()

    def detect_in_pdf(
        self,
        pdf_path: str | Path,
        *,
        render_dpi: int = 200,
    ) -> tuple[list[list[DetectedDiagram]], list[list[DocumentContentBlock]]]:
        """Inspect every PDF page and return per-page DetectedDiagrams and ordered DocumentContentBlocks."""
        per_page_diagrams: list[list[DetectedDiagram]] = []
        per_page_blocks: list[list[DocumentContentBlock]] = []

        with pymupdf.open(str(pdf_path)) as doc:
            for page_idx in range(len(doc)):
                gfx = self.pdf_extractor.extract_page(doc, page_idx, render_dpi=render_dpi)
                diagrams = self.detect_on_page_graphics(gfx)
                blocks = self._build_ordered_content_blocks(gfx, diagrams)
                per_page_diagrams.append(diagrams)
                per_page_blocks.append(blocks)

        return per_page_diagrams, per_page_blocks

    def detect_on_page_graphics(self, gfx: PDFPageGraphics) -> list[DetectedDiagram]:
        diagrams: list[DetectedDiagram] = []
        diag_counter = 0

        # 1. Inspect embedded raster images first (excluding tiny icons/logos if inside tables)
        for img_item in gfx.embedded_images:
            if any(tb.contains_bbox(img_item.bbox, tol=8.0) for tb in gfx.table_bboxes):
                continue
            diag_counter += 1
            diag_id = f"p{gfx.page_number}_d{diag_counter}"
            det = self.raster_detector.detect(img_item.bgr)

            labels, caption, ocr_ok = self.text_extractor.extract_labels(
                diagram_bgr=img_item.bgr,
                diagram_bbox_pt=img_item.bbox,
                shapes=det.shapes,
                connectors=det.connectors,
                text_boxes_px=det.text_boxes_px,
                pdf_spans=None,
                tesseract_cmd=self.tesseract_cmd,
            )

            warnings: list[str] = []
            if not det.is_valid_diagram:
                warnings.append(
                    "Ambiguous embedded graphic detected; inspect or edit components manually in Diagram Editor."
                )

            diag = DetectedDiagram(
                id=diag_id,
                page_number=gfx.page_number,
                page_bbox_pt=img_item.bbox,
                page_width_pt=gfx.width_pt,
                page_height_pt=gfx.height_pt,
                source_kind="embedded_image",
                shapes=det.shapes,
                connectors=det.connectors,
                labels=labels,
                caption=caption,
                confidence=det.confidence if det.is_valid_diagram else 0.3,
                ocr_available=ocr_ok,
                warnings=warnings,
            )
            diag.diagram_type = self.classifier.classify(diag) if det.is_valid_diagram else "ambiguous"
            issues, final_conf = self.validator.validate(diag)
            diag.issues = issues
            diag.confidence = final_conf
            diag.warnings.extend(iss.message for iss in issues if iss.severity in {"WARNING", "ERROR"})

            full_png, thumb_png, w_px, h_px = _encode_png_pair(img_item.bgr)
            diag.set_crop_png_bytes(full_png, thumb_png, w_px, h_px)
            diagrams.append(diag)

        # 2. Inspect non-table PDF vector drawing clusters
        vector_clusters = self._cluster_non_table_vectors(gfx)
        for cluster_bbox, prims in vector_clusters:
            # Skip if cluster sits directly on top of an already-detected embedded image
            if any(d.page_bbox_pt.intersects(cluster_bbox) for d in diagrams):
                continue
            diag_counter += 1
            diag_id = f"p{gfx.page_number}_d{diag_counter}"
            diag = self._build_vector_diagram(diag_id, gfx, cluster_bbox, prims)
            diagrams.append(diag)

        # Sort diagrams top-to-bottom on page
        diagrams.sort(key=lambda d: (d.page_bbox_pt.y0, d.page_bbox_pt.x0))
        return diagrams

    def detect_manual_region(
        self,
        pdf_path: str | Path,
        page_number: int,
        bbox_pt: BBox,
        *,
        render_dpi: int = 200,
    ) -> DetectedDiagram:
        """Run diagram detection explicitly on a user-selected PDF page region."""
        with pymupdf.open(str(pdf_path)) as doc:
            gfx = self.pdf_extractor.extract_page(doc, page_number - 1, render_dpi=render_dpi)

        if gfx.rendered_bgr is None:
            raise ValueError("Failed rendering PDF page for manual region selection.")

        rh, rw = gfx.rendered_bgr.shape[:2]
        sx = rw / max(1.0, gfx.width_pt)
        sy = rh / max(1.0, gfx.height_pt)
        px0 = max(0, int(bbox_pt.x0 * sx))
        py0 = max(0, int(bbox_pt.y0 * sy))
        px1 = min(rw, int(bbox_pt.x1 * sx))
        py1 = min(rh, int(bbox_pt.y1 * sy))
        crop = gfx.rendered_bgr[py0:py1, px0:px1]

        det = self.raster_detector.detect(crop)
        labels, caption, ocr_ok = self.text_extractor.extract_labels(
            diagram_bgr=crop,
            diagram_bbox_pt=bbox_pt,
            shapes=det.shapes,
            connectors=det.connectors,
            text_boxes_px=det.text_boxes_px,
            pdf_spans=gfx.text_spans,
            tesseract_cmd=self.tesseract_cmd,
        )
        diag = DetectedDiagram(
            id=f"p{page_number}_manual",
            page_number=page_number,
            page_bbox_pt=bbox_pt,
            page_width_pt=gfx.width_pt,
            page_height_pt=gfx.height_pt,
            source_kind="manual_region",
            shapes=det.shapes,
            connectors=det.connectors,
            labels=labels,
            caption=caption,
            confidence=det.confidence,
            ocr_available=ocr_ok,
        )
        diag.diagram_type = self.classifier.classify(diag)
        issues, final_conf = self.validator.validate(diag)
        diag.issues = issues
        diag.confidence = final_conf
        diag.warnings = [iss.message for iss in issues if iss.severity in {"WARNING", "ERROR"}]
        if crop.size > 0:
            full_png, thumb_png, w_px, h_px = _encode_png_pair(crop)
            diag.set_crop_png_bytes(full_png, thumb_png, w_px, h_px)
        return diag

    def _cluster_non_table_vectors(
        self,
        gfx: PDFPageGraphics,
    ) -> list[tuple[BBox, list[PDFVectorPrimitive]]]:
        non_table: list[PDFVectorPrimitive] = []
        for prim in gfx.vector_primitives:
            if any(tb.intersects(prim.bbox) for tb in gfx.table_bboxes):
                continue
            # Ignore tiny checkbox/underline rules (< 16 pt wide or isolated horizontal page rules)
            if prim.bbox.width < 12.0 and prim.bbox.height < 12.0:
                continue
            if prim.kind == "line" and prim.bbox.height < 2.0 and prim.bbox.width > gfx.width_pt * 0.65:
                continue
            # Skip tiny inline highlights/boxes that directly frame normal prose lines
            if prim.bbox.height < 16.0 and prim.bbox.width < 22.0:
                continue
            non_table.append(prim)

        if len(non_table) < 2:
            return []

        # Transitive spatial clustering within 22pt proximity (bridges touching lines & shapes)
        clusters: list[tuple[BBox, list[PDFVectorPrimitive]]] = [
            (prim.bbox, [prim]) for prim in non_table
        ]
        merged = True
        while merged:
            merged = False
            next_clusters: list[tuple[BBox, list[PDFVectorPrimitive]]] = []
            while clusters:
                cb, plist = clusters.pop(0)
                expanded = BBox(x0=cb.x0 - 22, y0=cb.y0 - 22, x1=cb.x1 + 22, y1=cb.y1 + 22)
                remaining: list[tuple[BBox, list[PDFVectorPrimitive]]] = []
                for ob, oplist in clusters:
                    if expanded.intersects(ob):
                        plist.extend(oplist)
                        cb = BBox(
                            x0=min(cb.x0, ob.x0),
                            y0=min(cb.y0, ob.y0),
                            x1=max(cb.x1, ob.x1),
                            y1=max(cb.y1, ob.y1),
                        )
                        expanded = BBox(x0=cb.x0 - 22, y0=cb.y0 - 22, x1=cb.x1 + 22, y1=cb.y1 + 22)
                        merged = True
                    else:
                        remaining.append((ob, oplist))
                next_clusters.append((cb, plist))
                clusters = remaining
            clusters = next_clusters

        return [
            (cb, plist)
            for cb, plist in clusters
            if len(plist) >= 2 and cb.width >= 60.0 and cb.height >= 40.0
        ]

    def _build_vector_diagram(
        self,
        diag_id: str,
        gfx: PDFPageGraphics,
        cluster_bbox: BBox,
        prims: list[PDFVectorPrimitive],
    ) -> DetectedDiagram:
        # Pad cluster slightly for visual crop and nearby external labels
        pad = 10.0
        bbox = BBox(
            x0=max(0.0, cluster_bbox.x0 - pad),
            y0=max(0.0, cluster_bbox.y0 - pad),
            x1=min(gfx.width_pt, cluster_bbox.x1 + pad),
            y1=min(gfx.height_pt, cluster_bbox.y1 + pad),
        )
        dw = max(1.0, bbox.width)
        dh = max(1.0, bbox.height)

        shapes: list[DiagramShape] = []
        connectors: list[DiagramConnector] = []
        for p in prims:
            if p.kind in {"rect", "path"} and p.bbox.width >= 20.0 and p.bbox.height >= 14.0:
                nb = BBox(
                    x0=round((p.bbox.x0 - bbox.x0) / dw, 5),
                    y0=round((p.bbox.y0 - bbox.y0) / dh, 5),
                    x1=round((p.bbox.x1 - bbox.x0) / dw, 5),
                    y1=round((p.bbox.y1 - bbox.y0) / dh, 5),
                )
                shapes.append(
                    DiagramShape(
                        id=f"shape_{len(shapes) + 1}",
                        kind="rectangle",
                        bbox=nb,
                        confidence=0.9,
                    )
                )
            elif len(p.points) >= 2:
                pts = [
                    Point2D(
                        x=round(max(0.0, min(1.0, (px - bbox.x0) / dw)), 5),
                        y=round(max(0.0, min(1.0, (py - bbox.y0) / dh)), 5),
                    )
                    for px, py in p.points
                ]
                connectors.append(
                    DiagramConnector(
                        id=f"conn_{len(connectors) + 1}",
                        kind="line",
                        points=pts,
                        confidence=0.85,
                    )
                )

        # Link connectors to nearest shapes
        for conn in connectors:
            if len(conn.points) >= 2:
                conn.source_shape_id = self.raster_detector._nearest_shape_id(
                    conn.points[0].x, conn.points[0].y, shapes
                )
                conn.target_shape_id = self.raster_detector._nearest_shape_id(
                    conn.points[-1].x, conn.points[-1].y, shapes
                )

        crop_bgr = self._crop_rendered(gfx, bbox)
        labels, caption, ocr_ok = self.text_extractor.extract_labels(
            diagram_bgr=crop_bgr,
            diagram_bbox_pt=bbox,
            shapes=shapes,
            connectors=connectors,
            text_boxes_px=[],
            pdf_spans=gfx.text_spans,
            tesseract_cmd=self.tesseract_cmd,
        )

        diag = DetectedDiagram(
            id=diag_id,
            page_number=gfx.page_number,
            page_bbox_pt=bbox,
            page_width_pt=gfx.width_pt,
            page_height_pt=gfx.height_pt,
            source_kind="vector",
            shapes=shapes,
            connectors=connectors,
            labels=labels,
            caption=caption,
            confidence=0.88 if shapes else 0.65,
            ocr_available=ocr_ok,
        )
        diag.diagram_type = self.classifier.classify(diag)
        issues, final_conf = self.validator.validate(diag)
        diag.issues = issues
        diag.confidence = final_conf
        diag.warnings = [iss.message for iss in issues if iss.severity in {"WARNING", "ERROR"}]
        if crop_bgr is not None and crop_bgr.size > 0:
            full_png, thumb_png, w_px, h_px = _encode_png_pair(crop_bgr)
            diag.set_crop_png_bytes(full_png, thumb_png, w_px, h_px)
        return diag

    def _crop_rendered(self, gfx: PDFPageGraphics, bbox: BBox) -> np.ndarray | None:
        if gfx.rendered_bgr is None:
            return None
        rh, rw = gfx.rendered_bgr.shape[:2]
        sx = rw / max(1.0, gfx.width_pt)
        sy = rh / max(1.0, gfx.height_pt)
        x0 = max(0, int(bbox.x0 * sx))
        y0 = max(0, int(bbox.y0 * sy))
        x1 = min(rw, int(bbox.x1 * sx))
        y1 = min(rh, int(bbox.y1 * sy))
        if x1 <= x0 or y1 <= y0:
            return None
        return gfx.rendered_bgr[y0:y1, x0:x1].copy()

    def _build_ordered_content_blocks(
        self,
        gfx: PDFPageGraphics,
        diagrams: list[DetectedDiagram],
    ) -> list[DocumentContentBlock]:
        """Build ordered sequence of text (paragraph/numbered_list/heading), structured table, and diagram blocks."""
        from core.document.table_extractor import classify_text_block_kind

        blocks: list[DocumentContentBlock] = []
        structured_tables = list(getattr(gfx, "extracted_tables", []) or [])

        for blk_bbox, blk_text in gfx.text_blocks:
            # Exclude text spans that live strictly inside a detected vector/hybrid diagram
            if any(d.source_kind in {"vector", "hybrid"} and d.page_bbox_pt.contains_bbox(blk_bbox, tol=2.0) for d in diagrams):
                continue
            # If this text block belongs to a structured ExtractedTable, skip duplicating it as flattened text
            if any(et.bbox_pt.contains_point(*blk_bbox.center, margin=4.0) for et in structured_tables):
                continue
            is_table = any(tb.intersects(blk_bbox) for tb in gfx.table_bboxes)
            kind = "table" if is_table else classify_text_block_kind(blk_text)
            blocks.append(
                DocumentContentBlock(
                    block_type="table" if is_table else "text",
                    block_kind=kind,  # type: ignore[arg-type]
                    page_number=gfx.page_number,
                    y_order=blk_bbox.y0,
                    text=blk_text,
                )
            )
        for et in structured_tables:
            row_summary = "\n".join(
                " | ".join(c.text for c in et.cells if c.row == r)
                for r in range(et.rows_count)
            )
            blocks.append(
                DocumentContentBlock(
                    block_type="table",
                    block_kind="table",
                    page_number=gfx.page_number,
                    y_order=et.bbox_pt.y0,
                    text=row_summary,
                    table_id=et.id,
                )
            )
        for diag in diagrams:
            blocks.append(
                DocumentContentBlock(
                    block_type="diagram",
                    block_kind="diagram",
                    page_number=gfx.page_number,
                    y_order=diag.page_bbox_pt.y0,
                    diagram_id=diag.id,
                )
            )
        blocks.sort(key=lambda b: b.y_order)
        return blocks
