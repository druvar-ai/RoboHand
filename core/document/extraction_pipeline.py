"""Sequential 5-stage handwritten document extraction pipeline.

Stages (strictly separated and inspectable):
1. Import & prepare original pages (render PDF / load image, untouched copy, auto-rotate/deskew)
2. Ruled-line detection & removal (color-aware, crossing-stroke preserving, adjustable/reversible)
3. Handwriting analysis & recognition (TrOCR on CLEANED pages — never printed-text OCR)
4. Editable extracted document preview (original + cleaned + recognized text + confidence/review flags)
5. Export original recognized text document as TXT, DOCX, or PDF (never overwrites source files)
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

import cv2
import numpy as np
import pymupdf

from core.document.handwriting_ocr import (
    DEFAULT_HANDWRITING_OCR_MODEL,
    DecodingConfig,
    HandwrittenLineCrop,
    OCRCancelledError,
    PageOCRResult,
    PreprocessVariant,
    SegmentationConfig,
    TrOCRHandwritingRecognizer,
    preprocess_handwritten_page,
    segment_handwritten_lines,
)
from core.document.ocr_eval import (
    OCRDebugArtifacts,
    render_regions_overlay,
    save_page_debug_artifacts,
)
from core.document.ruled_line_removal import (
    RuledLineRemovalConfig,
    RuledLineRemovalResult,
    detect_and_remove_ruled_lines,
)
from core.exceptions import DocumentProcessingError
from core.handwriting.preprocessing import load_image_bgr
from core.security import atomic_write_bytes, atomic_write_text, validate_existing_file

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, str], None]
SUPPORTED_EXTRACT_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".tif"}


@dataclass
class ExtractedPageState:
    """Complete per-page state preserved across all stages of the sequential extraction pipeline."""

    page_number: int
    source_filename: str
    source_path: str
    source_page_number: int
    page_width_pt: float
    page_height_pt: float

    # Stage 1: Untouched original + prepared (deskewed/rotated) copy
    original_bgr: np.ndarray
    prepared_bgr: np.ndarray
    skew_angle_deg: float = 0.0
    rotation_applied_deg: int = 0

    # Stage 2: Ruled-line removal outputs (reversible)
    ruled_line_mask: np.ndarray | None = None
    cleaned_bgr: np.ndarray | None = None
    ruled_lines_detected: int = 0
    ruled_pixels_removed: int = 0
    stage2_warnings: list[str] = field(default_factory=list)
    _stage2_history: list[tuple[np.ndarray, np.ndarray, int, int]] = field(default_factory=list)

    # Stage 3 (Region Segmentation): Inspectable handwriting line crops & overlay
    detected_crops: list[HandwrittenLineCrop] = field(default_factory=list)
    regions_overlay_bgr: np.ndarray | None = None
    preprocess_variant: PreprocessVariant = "natural_color"
    has_ink_detected: bool | None = None

    # Stage 4: Handwriting OCR outputs
    ocr_result: PageOCRResult | None = None
    recognized_text: str = ""
    raw_model_text: str = ""
    ocr_status: Literal["pending", "ok", "needs_review", "failed", "blank"] = "pending"
    ocr_error: str | None = None
    debug_artifacts: OCRDebugArtifacts | None = None

    def effective_cleaned_bgr(self) -> np.ndarray:
        return self.cleaned_bgr if self.cleaned_bgr is not None else self.prepared_bgr

    def can_undo_stage2(self) -> bool:
        return len(self._stage2_history) > 0

    def undo_stage2(self) -> bool:
        if not self._stage2_history:
            return False
        prev_mask, prev_clean, prev_cnt, prev_px = self._stage2_history.pop()
        self.ruled_line_mask = prev_mask
        self.cleaned_bgr = prev_clean
        self.ruled_lines_detected = prev_cnt
        self.ruled_pixels_removed = prev_px
        return True

    def reset_stage2(self) -> None:
        if self.cleaned_bgr is not None and self.ruled_line_mask is not None:
            self._stage2_history.append(
                (
                    self.ruled_line_mask.copy(),
                    self.cleaned_bgr.copy(),
                    self.ruled_lines_detected,
                    self.ruled_pixels_removed,
                )
            )
        self.ruled_line_mask = np.zeros(self.prepared_bgr.shape[:2], dtype=np.uint8)
        self.cleaned_bgr = self.prepared_bgr.copy()
        self.ruled_lines_detected = 0
        self.ruled_pixels_removed = 0


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise OCRCancelledError("Extraction pipeline cancelled by user.")


def _rotate_bgr_90(img: np.ndarray, deg: int) -> np.ndarray:
    if deg == 90:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if deg == 180:
        return cv2.rotate(img, cv2.ROTATE_180)
    if deg == 270:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return img


def _rotate_bgr_small(img: np.ndarray, angle_deg: float) -> np.ndarray:
    h, w = img.shape[:2]
    center = (w * 0.5, h * 0.5)
    mat = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
    cos_a = abs(mat[0, 0])
    sin_a = abs(mat[0, 1])
    new_w = int(round(h * sin_a + w * cos_a))
    new_h = int(round(h * cos_a + w * sin_a))
    mat[0, 2] += (new_w * 0.5) - center[0]
    mat[1, 2] += (new_h * 0.5) - center[1]
    return cv2.warpAffine(
        img,
        mat,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )


def stage1_import_and_prepare(
    file_paths: Sequence[str | Path],
    *,
    dpi: int = 250,
    max_pages: int = 120,
    max_upload_bytes: int = 50 * 1024 * 1024,
    progress_callback: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> list[ExtractedPageState]:
    """Stage 1: Load PDF(s) or images, preserve untouched originals, and deskew/rotate prepared copies."""
    if not file_paths:
        raise DocumentProcessingError("No PDF or image files provided for Stage 1 import.")

    validated = [
        validate_existing_file(p, allowed_extensions=SUPPORTED_EXTRACT_EXTENSIONS, max_bytes=max_upload_bytes)
        for p in file_paths
    ]
    pages: list[ExtractedPageState] = []
    raw_items: list[tuple[str, str, int, np.ndarray, float, float]] = []

    for path in validated:
        _check_cancel(cancel_event)
        ext = path.suffix.lower()
        if ext == ".pdf":
            with pymupdf.open(str(path)) as pdf:
                if len(pdf) == 0:
                    raise DocumentProcessingError(f"PDF '{path.name}' contains 0 pages.")
                for i, pg in enumerate(pdf):
                    _check_cancel(cancel_event)
                    if len(raw_items) >= max_pages:
                        raise DocumentProcessingError(
                            f"Total page count exceeds safety limit ({max_pages} pages)."
                        )
                    rect = pg.rect
                    pix = pg.get_pixmap(dpi=dpi, alpha=False)
                    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                    if pix.n == 3:
                        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
                    elif pix.n == 1:
                        bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
                    else:
                        bgr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
                    raw_items.append((path.name, str(path), i + 1, bgr.copy(), float(rect.width), float(rect.height)))
        else:
            if len(raw_items) >= max_pages:
                raise DocumentProcessingError(f"Total page count exceeds safety limit ({max_pages} pages).")
            bgr = load_image_bgr(path, max_bytes=max_upload_bytes)
            h, w = bgr.shape[:2]
            raw_items.append((path.name, str(path), 1, bgr, float(w * 72.0 / max(96, dpi)), float(h * 72.0 / max(96, dpi))))

    total = len(raw_items)
    for idx, (fname, fpath, local_pno, orig_bgr, w_pt, h_pt) in enumerate(raw_items):
        _check_cancel(cancel_event)
        if progress_callback:
            pct = int(round((idx / max(1, total)) * 100.0))
            progress_callback(pct, f"Stage 1: Preparing {fname} page {local_pno} ({idx + 1}/{total})...")

        pre = preprocess_handwritten_page(orig_bgr, cancel_event=cancel_event)
        prepared = orig_bgr.copy()
        if pre.rotation_applied_deg:
            prepared = _rotate_bgr_90(prepared, pre.rotation_applied_deg)
        if abs(pre.skew_angle_deg) >= 0.4:
            prepared = _rotate_bgr_small(prepared, pre.skew_angle_deg)

        pages.append(
            ExtractedPageState(
                page_number=idx + 1,
                source_filename=fname,
                source_path=fpath,
                source_page_number=local_pno,
                page_width_pt=w_pt,
                page_height_pt=h_pt,
                original_bgr=orig_bgr,
                prepared_bgr=prepared,
                skew_angle_deg=pre.skew_angle_deg,
                rotation_applied_deg=pre.rotation_applied_deg,
            )
        )

    if progress_callback:
        progress_callback(100, f"Stage 1 complete: prepared {len(pages)} page(s).")
    return pages


def stage2_remove_ruled_lines(
    pages: Sequence[ExtractedPageState],
    config: RuledLineRemovalConfig | None = None,
    *,
    progress_callback: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> list[RuledLineRemovalResult]:
    """Stage 2: Detect and remove horizontal notebook ruling independently on every prepared page."""
    cfg = config or RuledLineRemovalConfig()
    results: list[RuledLineRemovalResult] = []
    total = len(pages)
    for idx, pg in enumerate(pages):
        _check_cancel(cancel_event)
        if progress_callback:
            pct = int(round((idx / max(1, total)) * 100.0))
            progress_callback(pct, f"Stage 2: Removing ruled lines on page {idx + 1}/{total}...")
        if pg.cleaned_bgr is not None and pg.ruled_line_mask is not None:
            pg._stage2_history.append(
                (
                    pg.ruled_line_mask.copy(),
                    pg.cleaned_bgr.copy(),
                    pg.ruled_lines_detected,
                    pg.ruled_pixels_removed,
                )
            )
        res = detect_and_remove_ruled_lines(pg.prepared_bgr, cfg)
        pg.ruled_line_mask = res.ruled_line_mask
        pg.cleaned_bgr = res.cleaned_bgr
        pg.ruled_lines_detected = res.detected_line_count
        pg.ruled_pixels_removed = res.removed_pixel_count
        pg.stage2_warnings = list(res.warnings)
        results.append(res)

    if progress_callback:
        progress_callback(100, f"Stage 2 complete: cleaned {total} page(s).")
    return results


def stage3_detect_handwriting_regions(
    pages: Sequence[ExtractedPageState],
    *,
    variant: PreprocessVariant = "natural_color",
    segmentation: SegmentationConfig | None = None,
    progress_callback: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Detect and crop handwritten text regions on Stage 2 cleaned pages (no double-deskew)."""
    seg_cfg = segmentation or SegmentationConfig()
    total = len(pages)
    for idx, pg in enumerate(pages):
        _check_cancel(cancel_event)
        if progress_callback:
            pct = int(round((idx / max(1, total)) * 100.0))
            progress_callback(pct, f"Detecting handwriting regions on page {idx + 1}/{total}...")
        cleaned_img = pg.effective_cleaned_bgr()
        pre = preprocess_handwritten_page(
            cleaned_img,
            variant=variant,
            skip_orientation_deskew=True,
            cancel_event=cancel_event,
        )
        pg.preprocess_variant = variant
        pg.has_ink_detected = pre.has_ink
        if not pre.has_ink:
            pg.detected_crops = []
            pg.regions_overlay_bgr = cleaned_img.copy()
            continue
        crops = segment_handwritten_lines(pre, config=seg_cfg)
        pg.detected_crops = crops
        pg.regions_overlay_bgr = render_regions_overlay(cleaned_img, [c.bbox_px for c in crops])

    if progress_callback:
        progress_callback(100, f"Detected handwriting regions on {total} page(s).")


def stage3_recognize_handwriting(
    pages: Sequence[ExtractedPageState],
    *,
    recognizer: Any | None = None,
    model_id: str = DEFAULT_HANDWRITING_OCR_MODEL,
    cache_dir: str | Path | None = None,
    allow_download: bool = True,
    variant: PreprocessVariant = "natural_color",
    segmentation: SegmentationConfig | None = None,
    decoding: DecodingConfig | None = None,
    debug_root: str | Path | None = None,
    progress_callback: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> None:
    """Run genuine handwriting OCR (TrOCR) exclusively on Stage 2 cleaned pages & crops."""
    rec = recognizer or TrOCRHandwritingRecognizer(
        model_id,
        cache_dir=cache_dir,
        allow_download=allow_download,
    )
    seg_cfg = segmentation or SegmentationConfig()
    dec_cfg = decoding or DecodingConfig()
    total = len(pages)
    for idx, pg in enumerate(pages):
        _check_cancel(cancel_event)
        base_pct = int(round((idx / max(1, total)) * 100.0))
        next_pct = int(round(((idx + 1) / max(1, total)) * 100.0))

        def _sub(sub_pct: int, msg: str, _b: int = base_pct, _n: int = next_pct, _p: int = idx + 1) -> None:
            if progress_callback:
                mapped = _b + int(round(((_n - _b) * max(0, min(100, sub_pct))) / 100.0))
                progress_callback(mapped, f"OCR (Page {_p}/{total}): {msg}")

        if progress_callback:
            progress_callback(base_pct, f"Recognizing handwriting on cleaned page {idx + 1}/{total}...")

        try:
            cleaned_img = pg.effective_cleaned_bgr()
            if pg.detected_crops and hasattr(rec, "recognize_lines"):
                recognized = rec.recognize_lines(
                    pg.detected_crops,
                    decoding=dec_cfg,
                    progress_callback=_sub,
                    cancel_event=cancel_event,
                )
                paragraphs: list[str] = []
                cur: list[str] = []
                for lr in recognized:
                    if lr.paragraph_break_before and cur:
                        paragraphs.append("\n".join(cur))
                        cur = []
                    if lr.text.strip():
                        cur.append(lr.text.strip())
                if cur:
                    paragraphs.append("\n".join(cur))
                full_text = "\n\n".join(paragraphs)
                raw_text = "\n".join(lr.raw_model_text or lr.text for lr in recognized)
                non_empty = [lr for lr in recognized if lr.text.strip()]
                avg_conf = sum(lr.confidence for lr in non_empty) / float(len(non_empty)) if non_empty else 0.0
                low_lines = [lr for lr in recognized if lr.needs_review]
                warns = (
                    [f"{len(low_lines)}/{len(recognized)} line(s) flagged for manual review."]
                    if low_lines
                    else []
                )
                ocr_res = PageOCRResult(
                    text=full_text,
                    paragraphs=paragraphs,
                    lines=recognized,
                    average_confidence=round(avg_conf, 4),
                    requires_manual_review=bool(low_lines) or not full_text.strip(),
                    warnings=warns,
                    skew_angle_deg=pg.skew_angle_deg,
                    rotation_applied_deg=pg.rotation_applied_deg,
                    is_blank=False,
                )
            else:
                pre = preprocess_handwritten_page(
                    cleaned_img,
                    variant=variant,
                    skip_orientation_deskew=True,
                    cancel_event=cancel_event,
                )
                if not pre.has_ink:
                    pg.ocr_result = PageOCRResult(text="", is_blank=True)
                    pg.recognized_text = ""
                    pg.raw_model_text = ""
                    pg.ocr_status = "blank"
                    pg.ocr_error = None
                    continue

                crops = segment_handwritten_lines(pre, config=seg_cfg)
                pg.detected_crops = crops
                pg.regions_overlay_bgr = render_regions_overlay(cleaned_img, [c.bbox_px for c in crops])
                if not crops:
                    pg.ocr_result = PageOCRResult(
                        text="",
                        average_confidence=0.0,
                        requires_manual_review=True,
                        warnings=["Ink detected on cleaned page, but no text lines could be segmented."],
                    )
                    pg.recognized_text = ""
                    pg.raw_model_text = ""
                    pg.ocr_status = "needs_review"
                    pg.ocr_error = None
                    continue

                ocr_res = rec.recognize_page(
                    cleaned_img,
                    progress_callback=_sub,
                    cancel_event=cancel_event,
                )
                raw_text = "\n".join((lr.raw_model_text or lr.text) for lr in ocr_res.lines)

            pg.ocr_result = ocr_res
            pg.recognized_text = ocr_res.text
            pg.raw_model_text = raw_text
            pg.ocr_error = None
            if ocr_res.is_blank:
                pg.ocr_status = "blank"
            elif ocr_res.requires_manual_review or not ocr_res.text.strip():
                pg.ocr_status = "needs_review"
            else:
                pg.ocr_status = "ok"

            if debug_root is not None:
                pg.debug_artifacts = save_page_debug_artifacts(
                    debug_root,
                    pg.page_number,
                    original_bgr=pg.original_bgr,
                    prepared_bgr=pg.prepared_bgr,
                    ruled_line_mask=pg.ruled_line_mask,
                    cleaned_bgr=cleaned_img,
                    bboxes=[c.bbox_px for c in pg.detected_crops],
                    raw_crops=[c.raw_crop_rgb or c.image_rgb for c in pg.detected_crops],
                    model_inputs=[c.image_rgb for c in pg.detected_crops],
                    metadata={
                        "page_number": pg.page_number,
                        "source_filename": pg.source_filename,
                        "preprocess_variant": pg.preprocess_variant,
                        "model_id": model_id,
                        "num_beams": dec_cfg.num_beams,
                        "ruled_lines_detected": pg.ruled_lines_detected,
                        "line_count": len(pg.detected_crops),
                        "lines": [lr.to_metadata_dict() for lr in ocr_res.lines],
                        "raw_model_text": pg.raw_model_text,
                        "recognized_text": pg.recognized_text,
                    },
                )
        except OCRCancelledError:
            raise
        except Exception as exc:
            logger.warning("OCR failed on page %d: %s", pg.page_number, exc)
            pg.ocr_result = None
            pg.recognized_text = ""
            pg.raw_model_text = ""
            pg.ocr_status = "failed"
            pg.ocr_error = str(exc)

    if progress_callback:
        progress_callback(100, f"Recognized {total} page(s).")


stage4_recognize_handwriting = stage3_recognize_handwriting


def export_extracted_document(
    pages: Sequence[ExtractedPageState],
    output_path: str | Path,
    fmt: Literal["txt", "docx", "pdf"],
    *,
    source_paths_to_protect: Sequence[str | Path] = (),
) -> Path:
    """Stage 5: Export recognized editable original text as TXT, DOCX, or PDF without overwriting inputs."""
    if not pages:
        raise DocumentProcessingError("No extracted pages available to export.")

    target = Path(output_path)
    expected_ext = f".{fmt}"
    if target.suffix.lower() != expected_ext:
        target = target.with_suffix(expected_ext)

    protected = {str(Path(p).resolve()).lower() for p in source_paths_to_protect if p}
    protected.update(str(Path(pg.source_path).resolve()).lower() for pg in pages if pg.source_path)
    if str(target.resolve()).lower() in protected:
        raise DocumentProcessingError(
            "Refusing to overwrite the original source document. Choose a different output filename."
        )

    if fmt == "txt":
        combined = "\f".join(pg.recognized_text for pg in pages)
        return atomic_write_text(target, combined)

    if fmt == "docx":
        import docx

        doc = docx.Document()
        for idx, pg in enumerate(pages):
            if idx > 0:
                doc.add_page_break()
            text = pg.recognized_text.strip()
            if not text:
                doc.add_paragraph("")
                continue
            for block in text.split("\n\n"):
                lines = [ln for ln in block.splitlines() if ln.strip()]
                if lines:
                    doc.add_paragraph("\n".join(lines))
        import io

        buf = io.BytesIO()
        doc.save(buf)
        return atomic_write_bytes(target, buf.getvalue())

    if fmt == "pdf":
        pdf = pymupdf.open()
        try:
            for pg in pages:
                w = max(200.0, float(pg.page_width_pt))
                h = max(200.0, float(pg.page_height_pt))
                page = pdf.new_page(width=w, height=h)
                margin = 42.0
                rect = pymupdf.Rect(margin, margin, w - margin, h - margin)
                page.insert_textbox(
                    rect,
                    pg.recognized_text or "",
                    fontsize=11,
                    fontname="helv",
                    color=(0.08, 0.08, 0.1),
                )
            data = pdf.tobytes(deflate=True)
        finally:
            pdf.close()
        return atomic_write_bytes(target, data)

    raise DocumentProcessingError(f"Unsupported export format: {fmt}")
