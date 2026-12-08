"""Diagram label extraction from PDF text spans, Tesseract OCR, and offline Windows WinRT OCR."""

from __future__ import annotations

import logging
import math

import cv2
import numpy as np
import pytesseract

from core.diagram.diagram_models import BBox, DiagramConnector, DiagramLabel, DiagramShape
from core.diagram.pdf_graphics_extractor import PDFTextSpan
from core.document.ocr_utils import (
    is_any_ocr_available,
    is_tesseract_available,
    is_windows_ocr_available,
    run_windows_ocr_with_boxes,
)

logger = logging.getLogger(__name__)


class DiagramTextExtractor:
    """Extracts and associates actual text labels with detected diagram shapes, connectors, and captions."""

    def extract_labels(
        self,
        *,
        diagram_bgr: np.ndarray | None,
        diagram_bbox_pt: BBox,
        shapes: list[DiagramShape],
        connectors: list[DiagramConnector],
        text_boxes_px: list[BBox],
        pdf_spans: list[PDFTextSpan] | None = None,
        tesseract_cmd: str | None = None,
    ) -> tuple[list[DiagramLabel], str, bool]:
        """Return (labels, caption, ocr_available)."""
        labels: list[DiagramLabel] = []
        caption = ""
        tess_ok = is_tesseract_available(tesseract_cmd)
        win_ocr_ok = is_windows_ocr_available()
        ocr_ok = tess_ok or win_ocr_ok

        # 1. Prefer exact PDF vector text spans when present inside diagram bounds
        if pdf_spans:
            dw = max(1.0, diagram_bbox_pt.width)
            dh = max(1.0, diagram_bbox_pt.height)
            inside_spans = [
                sp for sp in pdf_spans
                if diagram_bbox_pt.contains_point(*sp.bbox.center, margin=4.0)
            ]
            for idx, sp in enumerate(inside_spans, start=1):
                nb = BBox(
                    x0=max(0.0, min(1.0, (sp.bbox.x0 - diagram_bbox_pt.x0) / dw)),
                    y0=max(0.0, min(1.0, (sp.bbox.y0 - diagram_bbox_pt.y0) / dh)),
                    x1=max(0.0, min(1.0, (sp.bbox.x1 - diagram_bbox_pt.x0) / dw)),
                    y1=max(0.0, min(1.0, (sp.bbox.y1 - diagram_bbox_pt.y0) / dh)),
                )
                lbl = self._build_linked_label(
                    idx=idx,
                    text=sp.text,
                    norm_bbox=nb,
                    shapes=shapes,
                    connectors=connectors,
                    confidence=0.95,
                    source="pdf_text",
                )
                labels.append(lbl)

        # 2. If raster diagram crop is available and no PDF spans matched: run WinRT/Tesseract OCR
        if not labels and diagram_bgr is not None:
            h, w = diagram_bgr.shape[:2]

            # 2a. Full-image WinRT OCR returns exact line texts + coordinates (best for embedded figures)
            if win_ocr_ok and not tess_ok:
                win_lines = run_windows_ocr_with_boxes(diagram_bgr, upscale=2.0)
                for idx, (text, (bx0, by0, bx1, by1), conf) in enumerate(win_lines, start=1):
                    nb = BBox(
                        x0=round(max(0.0, min(1.0, bx0 / max(1, w))), 5),
                        y0=round(max(0.0, min(1.0, by0 / max(1, h))), 5),
                        x1=round(max(0.0, min(1.0, bx1 / max(1, w))), 5),
                        y1=round(max(0.0, min(1.0, by1 / max(1, h))), 5),
                    )
                    lbl = self._build_linked_label(
                        idx=idx,
                        text=text,
                        norm_bbox=nb,
                        shapes=shapes,
                        connectors=connectors,
                        confidence=conf,
                        source="ocr",
                    )
                    labels.append(lbl)

            # 2b. Tesseract crop OCR on detected text boxes (or fallback when WinRT OCR returned empty)
            if not labels and text_boxes_px:
                merged_boxes = self._merge_line_boxes(text_boxes_px, w)
                for idx, tb in enumerate(merged_boxes, start=1):
                    if tb.width < 10 or tb.height < 8:
                        continue
                    nb = BBox(
                        x0=round(tb.x0 / max(1, w), 5),
                        y0=round(tb.y0 / max(1, h), 5),
                        x1=round(tb.x1 / max(1, w), 5),
                        y1=round(tb.y1 / max(1, h), 5),
                    )
                    text, conf, src = "", 0.0, "manual_placeholder"
                    if tess_ok:
                        text, conf = self._ocr_crop(diagram_bgr, tb)
                        if text:
                            src = "ocr"
                    if not text and win_ocr_ok:
                        text, conf = self._win_ocr_crop(diagram_bgr, tb)
                        if text:
                            src = "ocr"
                    if not text:
                        # Explicitly flag for manual correction instead of silently inventing "Label 1"
                        text = f"[OCR Review Required #{idx}]"
                        conf = 0.15
                        src = "manual_placeholder"

                    lbl = self._build_linked_label(
                        idx=idx,
                        text=text,
                        norm_bbox=nb,
                        shapes=shapes,
                        connectors=connectors,
                        confidence=conf,
                        source=src,  # type: ignore[arg-type]
                    )
                    labels.append(lbl)

        # 3. Identify diagram caption if a top/bottom standalone label spans wide outside shapes
        for lbl in labels:
            if lbl.shape_id is None and lbl.connector_id is None and (lbl.bbox.y0 < 0.16 or lbl.bbox.y1 > 0.90):
                if lbl.bbox.width > 0.22 or len(lbl.text) > 14:
                    lbl.is_caption = True
                    if not caption and lbl.source != "manual_placeholder":
                        caption = lbl.text

        # 4. Link external non-caption labels to nearest connector if close
        for lbl in labels:
            if lbl.shape_id is None and not lbl.is_caption:
                nearest_conn = self._nearest_connector(lbl.bbox, connectors)
                if nearest_conn is not None:
                    lbl.connector_id = nearest_conn.id
                    if not nearest_conn.label and lbl.source != "manual_placeholder":
                        nearest_conn.label = lbl.text

        return labels, caption, ocr_ok

    def _merge_line_boxes(self, boxes: list[BBox], img_w: int) -> list[BBox]:
        if not boxes:
            return []
        ordered = sorted(boxes, key=lambda b: (round(b.y0 / 10.0), b.x0))
        merged: list[BBox] = [ordered[0]]
        max_dx = max(18.0, img_w * 0.022)
        for b in ordered[1:]:
            prev = merged[-1]
            same_row = abs(b.center[1] - prev.center[1]) <= max(8.0, min(b.height, prev.height) * 0.6)
            close_x = (b.x0 - prev.x1) <= max_dx and b.x0 >= prev.x0 - 4.0
            if same_row and close_x:
                merged[-1] = BBox(
                    x0=min(prev.x0, b.x0),
                    y0=min(prev.y0, b.y0),
                    x1=max(prev.x1, b.x1),
                    y1=max(prev.y1, b.y1),
                )
            else:
                merged.append(b)
        return merged

    def _ocr_crop(self, bgr: np.ndarray, tb: BBox) -> tuple[str, float]:
        h, w = bgr.shape[:2]
        pad = 6
        x0 = max(0, int(tb.x0) - pad)
        y0 = max(0, int(tb.y0) - pad)
        x1 = min(w, int(tb.x1) + pad)
        y1 = min(h, int(tb.y1) + pad)
        crop = bgr[y0:y1, x0:x1]
        if crop.size == 0:
            return "", 0.0
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        up = cv2.resize(gray, None, fx=2.2, fy=2.2, interpolation=cv2.INTER_CUBIC)
        try:
            txt = pytesseract.image_to_string(up, config="--psm 7").strip()
            txt = " ".join(txt.split())
            return (txt, 0.80 if txt else 0.0)
        except Exception as exc:
            logger.debug("Diagram crop OCR failed: %s", exc)
            return "", 0.0

    def _win_ocr_crop(self, bgr: np.ndarray, tb: BBox) -> tuple[str, float]:
        h, w = bgr.shape[:2]
        pad = 8
        x0 = max(0, int(tb.x0) - pad)
        y0 = max(0, int(tb.y0) - pad)
        x1 = min(w, int(tb.x1) + pad)
        y1 = min(h, int(tb.y1) + pad)
        crop = bgr[y0:y1, x0:x1]
        if crop.size == 0:
            return "", 0.0
        lines = run_windows_ocr_with_boxes(crop, upscale=2.5)
        if not lines:
            return "", 0.0
        joined = " ".join(t for t, _, _ in lines).strip()
        return (joined, 0.85 if joined else 0.0)

    def _build_linked_label(
        self,
        *,
        idx: int,
        text: str,
        norm_bbox: BBox,
        shapes: list[DiagramShape],
        connectors: list[DiagramConnector],
        confidence: float,
        source: str,
    ) -> DiagramLabel:
        cx, cy = norm_bbox.center
        enclosing = [sh for sh in shapes if sh.bbox.contains_point(cx, cy)]
        enclosing.sort(key=lambda s: s.bbox.area)
        shape_id = enclosing[0].id if enclosing else None
        return DiagramLabel(
            id=f"lbl_{idx}",
            text=text,
            bbox=norm_bbox,
            shape_id=shape_id,
            confidence=confidence,
            source=source,  # type: ignore[arg-type]
        )

    def _nearest_connector(
        self,
        lbl_bbox: BBox,
        connectors: list[DiagramConnector],
        max_dist: float = 0.09,
    ) -> DiagramConnector | None:
        lx, ly = lbl_bbox.center
        best: DiagramConnector | None = None
        best_d = max_dist
        for conn in connectors:
            for pt in conn.points:
                d = math.hypot(pt.x - lx, pt.y - ly)
                if d <= best_d:
                    best_d = d
                    best = conn
        return best
