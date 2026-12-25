"""Document text extraction for TXT, single/multiple PDFs, DOCX, and scanned handwritten images."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Callable, Sequence

import cv2
import docx
import numpy as np
import pymupdf

from core.diagram.diagram_detector import PDFDiagramDetector
from core.diagram.diagram_models import DocumentContentBlock
from core.document.handwriting_ocr import (
    DEFAULT_HANDWRITING_OCR_MODEL,
    HandwritingOCRModelUnavailableError,
    OCRCancelledError,
    ProgressCallback,
    TrOCRHandwritingRecognizer,
    check_handwriting_ocr_status,
)
from core.document.models import DocumentPage, ExtractedDocument, SourceFileInfo
from core.document.ocr_utils import is_tesseract_available
from core.document.table_extractor import StructuredTableExtractor, classify_text_block_kind
from core.document.text_validator import (
    normalize_unicode_preserve_text,
    segment_pages_and_paragraphs,
    validate_text_characters,
)
from core.exceptions import DocumentProcessingError, OCRUnavailableError
from core.security import validate_existing_file

logger = logging.getLogger(__name__)

SUPPORTED_DOCUMENT_EXTENSIONS = {".txt", ".pdf", ".docx", ".jpg", ".jpeg", ".png", ".tiff", ".tif"}
_MIN_DIGITAL_TEXT_NONSPACE_CHARS = 40
_FULLPAGE_IMAGE_COVERAGE_RATIO = 0.60


def inspect_pdf_page_count(
    file_path: str | Path,
    *,
    max_upload_bytes: int = 50 * 1024 * 1024,
) -> int:
    """Validate a PDF file and return its page count without running OCR."""
    path = validate_existing_file(
        file_path,
        allowed_extensions={".pdf"},
        max_bytes=max_upload_bytes,
    )
    try:
        with pymupdf.open(str(path)) as pdf:
            count = len(pdf)
    except Exception as exc:
        raise DocumentProcessingError(f"Failed reading PDF '{path.name}': {exc}") from exc
    if count <= 0:
        raise DocumentProcessingError(f"PDF '{path.name}' contains 0 pages.")
    return count


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise OCRCancelledError("Document import / OCR cancelled by user.")


def _has_dominant_page_image(page: pymupdf.Page) -> bool:
    """Return True if a raster image covers most of the PDF page (scanned page heuristic)."""
    rect = page.rect
    page_area = max(1.0, float(rect.width * rect.height))
    try:
        infos = page.get_image_info(xrefs=False)
    except Exception:
        return False
    for info in infos:
        bbox = info.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        x0, y0, x1, y1 = (float(v) for v in bbox)
        ix0, iy0 = max(float(rect.x0), x0), max(float(rect.y0), y0)
        ix1, iy1 = min(float(rect.x1), x1), min(float(rect.y1), y1)
        if ix1 <= ix0 or iy1 <= iy0:
            continue
        coverage = ((ix1 - ix0) * (iy1 - iy0)) / page_area
        if coverage >= _FULLPAGE_IMAGE_COVERAGE_RATIO:
            return True
    return False


def _page_needs_handwriting_ocr(page: pymupdf.Page, embedded_text: str) -> tuple[bool, bool]:
    """Return (needs_ocr, is_mixed_with_digital_text) for a PDF page."""
    compact = "".join(embedded_text.split())
    if not compact:
        return True, False
    if len(compact) < _MIN_DIGITAL_TEXT_NONSPACE_CHARS and _has_dominant_page_image(page):
        return True, True
    return False, False


def _render_pdf_page_bgr(page: pymupdf.Page, *, dpi: int = 300) -> np.ndarray:
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 3:
        return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    if pix.n == 1:
        return cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    return cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)


class DocumentExtractor:
    """Extracts and validates text from TXT, single/multiple PDFs, DOCX, and scanned handwritten images."""

    def __init__(
        self,
        *,
        max_upload_bytes: int = 50 * 1024 * 1024,
        max_chars: int = 500_000,
        tesseract_cmd: str | None = None,
        ocr_model_id: str = DEFAULT_HANDWRITING_OCR_MODEL,
        ocr_cache_dir: str | Path | None = None,
        handwriting_recognizer: Any | None = None,
        allow_model_download: bool = True,
        ocr_render_dpi: int = 300,
    ) -> None:
        self.max_upload_bytes = max_upload_bytes
        self.max_chars = max_chars
        self.tesseract_cmd = tesseract_cmd
        self.ocr_model_id = ocr_model_id
        self.ocr_cache_dir = ocr_cache_dir
        self.allow_model_download = allow_model_download
        self.ocr_render_dpi = ocr_render_dpi
        self._handwriting_recognizer = handwriting_recognizer

    def _get_handwriting_recognizer(self) -> Any:
        if self._handwriting_recognizer is None:
            self._handwriting_recognizer = TrOCRHandwritingRecognizer(
                self.ocr_model_id,
                cache_dir=self.ocr_cache_dir,
                allow_download=self.allow_model_download,
            )
        return self._handwriting_recognizer

    def _finalize_document(self, doc: ExtractedDocument) -> ExtractedDocument:
        if len(doc.full_text) > self.max_chars:
            raise DocumentProcessingError(
                f"Extracted text ({len(doc.full_text)} chars) exceeds maximum allowed limit ({self.max_chars} chars)."
            )
        issues = validate_text_characters(doc.full_text)
        unsupported = sorted({issue.character for issue in issues})
        doc.issues = issues
        doc.unsupported_chars = unsupported
        doc.char_count = len(doc.full_text)
        if unsupported:
            doc.warnings.append(
                f"Detected {len(unsupported)} unsupported or special character(s): {', '.join(unsupported[:12])}"
            )
        return doc

    def extract(
        self,
        file_path: str | Path,
        *,
        progress_callback: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ExtractedDocument:
        path = validate_existing_file(
            file_path,
            allowed_extensions=SUPPORTED_DOCUMENT_EXTENSIONS,
            max_bytes=self.max_upload_bytes,
        )
        ext = path.suffix.lower()
        logger.info("Extracting document '%s' (type=%s)", path.name, ext)

        if ext == ".txt":
            doc = self._extract_txt(path)
        elif ext == ".pdf":
            doc = self.extract_multiple_pdfs(
                [path],
                progress_callback=progress_callback,
                cancel_event=cancel_event,
            )
        elif ext == ".docx":
            doc = self._extract_docx(path)
        elif ext in {".jpg", ".jpeg", ".png", ".tiff", ".tif"}:
            doc = self._extract_image_ocr(
                path,
                progress_callback=progress_callback,
                cancel_event=cancel_event,
            )
        else:
            raise DocumentProcessingError(f"Unsupported file type: {ext}")

        return self._finalize_document(doc)

    def extract_multiple_pdfs(
        self,
        pdf_paths: Sequence[str | Path],
        *,
        progress_callback: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ExtractedDocument:
        """Process one or more PDFs in the exact given order into ONE unified ExtractedDocument."""
        if not pdf_paths:
            raise DocumentProcessingError("No PDF files provided for import.")

        validated_paths = [
            validate_existing_file(
                p,
                allowed_extensions={".pdf"},
                max_bytes=self.max_upload_bytes,
            )
            for p in pdf_paths
        ]
        page_counts = [
            inspect_pdf_page_count(p, max_upload_bytes=self.max_upload_bytes)
            for p in validated_paths
        ]
        total_pages = sum(page_counts)
        multi_file = len(validated_paths) > 1

        all_pages: list[DocumentPage] = []
        warnings: list[str] = []
        source_files: list[SourceFileInfo] = []
        diagram_detector = PDFDiagramDetector(tesseract_cmd=self.tesseract_cmd)
        global_page_idx = 0

        for file_idx, (path, expected_pages) in enumerate(zip(validated_paths, page_counts)):
            _check_cancel(cancel_event)
            start_page_num = global_page_idx + 1
            file_prefix = f"[{path.name}] " if multi_file else ""
            id_prefix = f"f{file_idx + 1}_" if multi_file else ""

            try:
                with pymupdf.open(str(path)) as pdf:
                    if len(pdf) == 0:
                        raise DocumentProcessingError(f"PDF '{path.name}' contains 0 pages.")
                    for local_idx, page in enumerate(pdf):
                        _check_cancel(cancel_event)
                        global_page_idx += 1
                        local_page_num = local_idx + 1
                        base_pct = int(round(((global_page_idx - 1) / max(1, total_pages)) * 100.0))
                        next_pct = int(round((global_page_idx / max(1, total_pages)) * 100.0))

                        def _sub_progress(
                            sub_pct: int,
                            msg: str,
                            _b: int = base_pct,
                            _n: int = next_pct,
                            _fn: str = path.name,
                            _lp: int = local_page_num,
                        ) -> None:
                            if progress_callback:
                                mapped = _b + int(round(((_n - _b) * max(0, min(100, sub_pct))) / 100.0))
                                progress_callback(mapped, f"{_fn} p.{_lp}: {msg}")

                        if progress_callback:
                            progress_callback(
                                base_pct,
                                f"Processing {path.name} — page {local_page_num}/{len(pdf)} "
                                f"(combined {global_page_idx}/{total_pages})...",
                            )

                        embedded_text = normalize_unicode_preserve_text(page.get_text("text") or "")
                        needs_ocr, is_mixed = _page_needs_handwriting_ocr(page, embedded_text)

                        raw_text = embedded_text
                        used_ocr = False
                        extraction_method = "digital"
                        ocr_status = "not_needed"
                        ocr_confidence: float | None = None
                        ocr_error: str | None = None
                        requires_review = False
                        ocr_lines_meta: list[dict[str, Any]] = []

                        if needs_ocr:
                            used_ocr = True
                            try:
                                img_bgr = _render_pdf_page_bgr(page, dpi=self.ocr_render_dpi)
                                _check_cancel(cancel_event)
                                recognizer = self._get_handwriting_recognizer()
                                ocr_res = recognizer.recognize_page(
                                    img_bgr,
                                    progress_callback=_sub_progress,
                                    cancel_event=cancel_event,
                                )
                                ocr_text = normalize_unicode_preserve_text(ocr_res.text)
                                ocr_confidence = ocr_res.average_confidence
                                ocr_lines_meta = [lr.to_metadata_dict() for lr in ocr_res.lines]

                                if ocr_res.is_blank and not is_mixed:
                                    raw_text = ""
                                    extraction_method = "empty"
                                    ocr_status = "ok"
                                    requires_review = False
                                elif is_mixed:
                                    if ocr_text.strip():
                                        if ocr_text.strip() not in embedded_text:
                                            raw_text = f"{embedded_text.strip()}\n\n{ocr_text.strip()}"
                                        else:
                                            raw_text = embedded_text
                                    else:
                                        raw_text = embedded_text
                                    extraction_method = "mixed"
                                    requires_review = True
                                    ocr_status = "needs_review"
                                    warnings.append(
                                        f"{file_prefix}Page {local_page_num} mixes embedded text and scanned image content; please review."
                                    )
                                else:
                                    raw_text = ocr_text
                                    extraction_method = "handwriting_ocr"
                                    requires_review = bool(ocr_res.requires_manual_review or not ocr_text.strip())
                                    ocr_status = "needs_review" if requires_review else "ok"
                                    if not ocr_text.strip():
                                        warnings.append(
                                            f"{file_prefix}Page {local_page_num} had handwritten ink, but OCR produced empty text; manual review required."
                                        )

                                for ow in ocr_res.warnings:
                                    warnings.append(f"{file_prefix}Page {local_page_num}: {ow}")
                            except OCRCancelledError:
                                raise
                            except Exception as exc:
                                # Never silently treat failed OCR as an empty page
                                err_msg = str(exc)
                                logger.warning(
                                    "Handwriting OCR failed on %s page %d: %s",
                                    path.name,
                                    local_page_num,
                                    err_msg,
                                )
                                extraction_method = "ocr_failed" if not (is_mixed and embedded_text.strip()) else "mixed"
                                ocr_status = "failed"
                                ocr_error = err_msg
                                requires_review = True
                                raw_text = embedded_text if (is_mixed and embedded_text.strip()) else ""
                                warnings.append(
                                    f"{file_prefix}Page {local_page_num} handwriting OCR FAILED: {err_msg}"
                                )

                        # Preserve existing diagram and table detection on every page
                        gfx = diagram_detector.pdf_extractor.extract_page(pdf, local_idx)
                        page_diagrams = diagram_detector.detect_on_page_graphics(gfx)
                        page_blocks = diagram_detector._build_ordered_content_blocks(gfx, page_diagrams)
                        page_tables = list(getattr(gfx, "extracted_tables", []) or [])

                        # Remap page numbers & IDs cleanly so multi-PDF imports never collide downstream
                        diag_id_map: dict[str, str] = {}
                        for d in page_diagrams:
                            new_did = f"{id_prefix}{d.id}" if id_prefix else d.id
                            diag_id_map[d.id] = new_did
                            d.id = new_did
                            d.page_number = global_page_idx
                            for dw in d.warnings:
                                formatted_dw = f"{file_prefix}[Diagram {d.id}] {dw}"
                                if formatted_dw not in warnings:
                                    warnings.append(formatted_dw)

                        tbl_id_map: dict[str, str] = {}
                        for t in page_tables:
                            new_tid = f"{id_prefix}{t.id}" if id_prefix else t.id
                            tbl_id_map[t.id] = new_tid
                            t.id = new_tid
                            t.page_number = global_page_idx

                        for blk in page_blocks:
                            blk.page_number = global_page_idx
                            if blk.diagram_id and blk.diagram_id in diag_id_map:
                                blk.diagram_id = diag_id_map[blk.diagram_id]
                            if blk.table_id and blk.table_id in tbl_id_map:
                                blk.table_id = tbl_id_map[blk.table_id]

                        paras = [p.strip() for p in raw_text.split("\n\n") if p.strip()]
                        if not paras and raw_text.strip():
                            paras = [raw_text.strip()]

                        all_pages.append(
                            DocumentPage(
                                page_number=global_page_idx,
                                text=raw_text.strip("\n"),
                                paragraphs=paras,
                                diagrams=page_diagrams,
                                tables=page_tables,
                                content_blocks=page_blocks,
                                used_ocr=used_ocr,
                                source_filename=path.name,
                                source_path=str(path),
                                source_page_number=local_page_num,
                                extraction_method=extraction_method,  # type: ignore[arg-type]
                                ocr_status=ocr_status,  # type: ignore[arg-type]
                                ocr_confidence=ocr_confidence,
                                ocr_error=ocr_error,
                                requires_manual_review=requires_review,
                                ocr_line_count=len(ocr_lines_meta),
                                ocr_lines=ocr_lines_meta,
                            )
                        )
            except (DocumentProcessingError, OCRCancelledError):
                raise
            except Exception as exc:
                raise DocumentProcessingError(f"Failed reading PDF '{path.name}': {exc}") from exc

            source_files.append(
                SourceFileInfo(
                    source_index=file_idx + 1,
                    filename=path.name,
                    source_path=str(path),
                    page_count=expected_pages,
                    start_page_number=start_page_num,
                    end_page_number=global_page_idx,
                )
            )

        if progress_callback:
            progress_callback(100, f"Completed processing {len(validated_paths)} PDF(s), {len(all_pages)} page(s).")

        full_text = "\f".join(p.text for p in all_pages)
        all_paras = [para for p in all_pages for para in p.paragraphs]
        title = (
            validated_paths[0].stem
            if not multi_file
            else f"{validated_paths[0].stem}_plus_{len(validated_paths) - 1}_more"
        )
        doc = ExtractedDocument(
            title=title,
            source_type="pdf",
            source_path=str(validated_paths[0]),
            source_files=source_files,
            full_text=full_text,
            pages=all_pages,
            paragraphs=all_paras,
            warnings=warnings,
        )
        return self._finalize_document(doc)

    def _extract_txt(self, path: Path) -> ExtractedDocument:
        raw_bytes = path.read_bytes()
        text: str | None = None
        for encoding in ("utf-8-sig", "utf-8", "utf-16", "cp1252"):
            try:
                text = raw_bytes.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise DocumentProcessingError(f"Could not decode text file '{path.name}' with standard encodings.")

        normalized = normalize_unicode_preserve_text(text)
        page_texts, page_paras = segment_pages_and_paragraphs(normalized)
        pages = [
            DocumentPage(
                page_number=i + 1,
                text=pt,
                paragraphs=pp,
                source_filename=path.name,
                source_path=str(path),
                source_page_number=i + 1,
                extraction_method="digital",
                ocr_status="not_needed",
            )
            for i, (pt, pp) in enumerate(zip(page_texts, page_paras))
        ]
        all_paras = [p for plist in page_paras for p in plist]
        return ExtractedDocument(
            title=path.stem,
            source_type="txt",
            source_path=str(path),
            full_text="\f".join(page_texts),
            pages=pages,
            paragraphs=all_paras,
        )

    def _extract_docx(self, path: Path) -> ExtractedDocument:
        try:
            document = docx.Document(str(path))
        except Exception as exc:
            raise DocumentProcessingError(f"Failed reading DOCX '{path.name}': {exc}") from exc

        pages_blocks: list[list[str]] = [[]]
        for para in document.paragraphs:
            has_page_break = False
            for run in para.runs:
                if "w:br" in run._element.xml and 'type="page"' in run._element.xml:
                    has_page_break = True
            text = normalize_unicode_preserve_text(para.text).strip()
            if text:
                pages_blocks[-1].append(text)
            if has_page_break:
                pages_blocks.append([])

        tbl_extractor = StructuredTableExtractor()
        docx_tables = []
        y_ord = float(len(pages_blocks[-1]) * 30)
        for idx_t, table in enumerate(document.tables, start=1):
            et = tbl_extractor.extract_docx_table(table, table_id=f"tbl_docx_{idx_t}", page_number=len(pages_blocks))
            if et is not None:
                docx_tables.append(et)
            for row in table.rows:
                row_text = " | ".join(
                    normalize_unicode_preserve_text(cell.text).strip()
                    for cell in row.cells
                    if cell.text.strip()
                )
                if row_text:
                    pages_blocks[-1].append(row_text)

        pages: list[DocumentPage] = []
        for blocks in pages_blocks:
            if not blocks and len(pages_blocks) > 1:
                continue
            page_text = "\n\n".join(blocks)
            pg_tables = [t for t in docx_tables if t.page_number == len(pages) + 1]
            cblocks = [
                DocumentContentBlock(
                    block_type="text",
                    block_kind=classify_text_block_kind(b),  # type: ignore[arg-type]
                    page_number=len(pages) + 1,
                    y_order=float(bi * 20),
                    text=b,
                )
                for bi, b in enumerate(blocks)
            ]
            for et in pg_tables:
                cblocks.append(
                    DocumentContentBlock(
                        block_type="table",
                        block_kind="table",
                        page_number=len(pages) + 1,
                        y_order=y_ord + float(len(cblocks) * 20),
                        table_id=et.id,
                        text="",
                    )
                )
            pages.append(
                DocumentPage(
                    page_number=len(pages) + 1,
                    text=page_text,
                    paragraphs=blocks,
                    tables=pg_tables,
                    content_blocks=cblocks,
                    source_filename=path.name,
                    source_path=str(path),
                    source_page_number=len(pages) + 1,
                    extraction_method="digital",
                    ocr_status="not_needed",
                )
            )

        if not pages:
            pages = [
                DocumentPage(
                    page_number=1,
                    text="",
                    paragraphs=[],
                    source_filename=path.name,
                    source_path=str(path),
                    source_page_number=1,
                    extraction_method="empty",
                    ocr_status="not_needed",
                )
            ]

        full_text = "\f".join(p.text for p in pages)
        all_paras = [para for p in pages for para in p.paragraphs]
        return ExtractedDocument(
            title=path.stem,
            source_type="docx",
            source_path=str(path),
            full_text=full_text,
            pages=pages,
            paragraphs=all_paras,
        )

    def _extract_image_ocr(
        self,
        path: Path,
        *,
        progress_callback: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ExtractedDocument:
        raw = np.fromfile(str(path), dtype=np.uint8)
        img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        if img is None:
            ocr_st = check_handwriting_ocr_status(self.ocr_model_id, cache_dir=self.ocr_cache_dir)
            if not is_tesseract_available(self.tesseract_cmd) and not ocr_st.ready_offline:
                raise OCRUnavailableError(
                    f"Unable to decode '{path.name}' and no offline handwriting OCR model is ready. "
                    f"{ocr_st.message}"
                )
            raise DocumentProcessingError(f"Unable to decode image file '{path.name}'.")

        recognizer = self._get_handwriting_recognizer()
        ocr_res = recognizer.recognize_page(
            img,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
        )
        text = normalize_unicode_preserve_text(ocr_res.text)
        page_texts, page_paras = segment_pages_and_paragraphs(text)
        if not page_texts:
            page_texts, page_paras = [""], [[]]
        ocr_lines_meta = [lr.to_metadata_dict() for lr in ocr_res.lines]
        requires_review = bool(ocr_res.requires_manual_review or (not ocr_res.is_blank and not text.strip()))
        pages = [
            DocumentPage(
                page_number=i + 1,
                text=pt,
                paragraphs=pp,
                used_ocr=True,
                source_filename=path.name,
                source_path=str(path),
                source_page_number=i + 1,
                extraction_method="empty" if (ocr_res.is_blank and not pt.strip()) else "handwriting_ocr",
                ocr_status="needs_review" if requires_review else "ok",
                ocr_confidence=ocr_res.average_confidence,
                requires_manual_review=requires_review,
                ocr_line_count=len(ocr_lines_meta) if i == 0 else 0,
                ocr_lines=ocr_lines_meta if i == 0 else [],
            )
            for i, (pt, pp) in enumerate(zip(page_texts, page_paras))
        ]
        all_paras = [p for plist in page_paras for p in plist]
        return ExtractedDocument(
            title=path.stem,
            source_type="image",
            source_path=str(path),
            full_text="\f".join(page_texts),
            pages=pages,
            paragraphs=all_paras,
            warnings=list(ocr_res.warnings),
        )
