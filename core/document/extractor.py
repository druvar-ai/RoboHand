"""Document text extraction for TXT, PDF, DOCX, and scanned images (OCR)."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import cv2
import docx
import numpy as np
import pymupdf
import pytesseract

from core.diagram.diagram_detector import PDFDiagramDetector
from core.diagram.diagram_models import DocumentContentBlock
from core.document.models import DocumentPage, ExtractedDocument
from core.document.ocr_utils import configure_tesseract, is_tesseract_available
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


class DocumentExtractor:
    """Extracts and validates text from TXT, PDF, DOCX, and scanned image files."""

    def __init__(
        self,
        *,
        max_upload_bytes: int = 50 * 1024 * 1024,
        max_chars: int = 500_000,
        tesseract_cmd: str | None = None,
    ) -> None:
        self.max_upload_bytes = max_upload_bytes
        self.max_chars = max_chars
        self.tesseract_cmd = tesseract_cmd

    def extract(self, file_path: str | Path) -> ExtractedDocument:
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
            doc = self._extract_pdf(path)
        elif ext == ".docx":
            doc = self._extract_docx(path)
        elif ext in {".jpg", ".jpeg", ".png", ".tiff", ".tif"}:
            doc = self._extract_image_ocr(path)
        else:
            raise DocumentProcessingError(f"Unsupported file type: {ext}")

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
            DocumentPage(page_number=i + 1, text=pt, paragraphs=pp)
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

    def _extract_pdf(self, path: Path) -> ExtractedDocument:
        pages: list[DocumentPage] = []
        warnings: list[str] = []
        diagram_detector = PDFDiagramDetector(tesseract_cmd=self.tesseract_cmd)
        try:
            with pymupdf.open(str(path)) as pdf:
                if len(pdf) == 0:
                    raise DocumentProcessingError(f"PDF '{path.name}' contains 0 pages.")
                for idx, page in enumerate(pdf):
                    raw_text = normalize_unicode_preserve_text(page.get_text("text") or "")
                    used_ocr = False
                    if not raw_text.strip():
                        # Scanned PDF page: render and run OCR if Tesseract is installed
                        if is_tesseract_available(self.tesseract_cmd):
                            pix = page.get_pixmap(dpi=250)
                            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                                pix.height, pix.width, pix.n
                            )
                            if pix.n == 4:
                                img = cv2.cvtColor(img, cv2.COLOR_RGBA2BGR)
                            elif pix.n == 3:
                                img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
                            raw_text = normalize_unicode_preserve_text(self._ocr_bgr_image(img))
                            used_ocr = True
                        else:
                            warnings.append(
                                f"PDF page {idx + 1} has no embedded text and Tesseract OCR is not installed."
                            )

                    gfx = diagram_detector.pdf_extractor.extract_page(pdf, idx)
                    page_diagrams = diagram_detector.detect_on_page_graphics(gfx)
                    page_blocks = diagram_detector._build_ordered_content_blocks(gfx, page_diagrams)
                    for d in page_diagrams:
                        for dw in d.warnings:
                            if dw not in warnings:
                                warnings.append(f"[Diagram {d.id}] {dw}")

                    paras = [p.strip() for p in raw_text.split("\n\n") if p.strip()]
                    if not paras and raw_text.strip():
                        paras = [raw_text.strip()]
                    pages.append(
                        DocumentPage(
                            page_number=idx + 1,
                            text=raw_text.strip("\n"),
                            paragraphs=paras,
                            diagrams=page_diagrams,
                            tables=list(getattr(gfx, "extracted_tables", []) or []),
                            content_blocks=page_blocks,
                            used_ocr=used_ocr,
                        )
                    )
        except DocumentProcessingError:
            raise
        except Exception as exc:
            raise DocumentProcessingError(f"Failed reading PDF '{path.name}': {exc}") from exc

        full_text = "\f".join(p.text for p in pages)
        all_paras = [para for p in pages for para in p.paragraphs]
        return ExtractedDocument(
            title=path.stem,
            source_type="pdf",
            source_path=str(path),
            full_text=full_text,
            pages=pages,
            paragraphs=all_paras,
            warnings=warnings,
        )

    def _extract_docx(self, path: Path) -> ExtractedDocument:
        try:
            document = docx.Document(str(path))
        except Exception as exc:
            raise DocumentProcessingError(f"Failed reading DOCX '{path.name}': {exc}") from exc

        pages_blocks: list[list[str]] = [[]]
        for para in document.paragraphs:
            # Check for explicit page break XML runs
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
        for idx, blocks in enumerate(pages_blocks):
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
                )
            )

        if not pages:
            pages = [DocumentPage(page_number=1, text="", paragraphs=[])]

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

    def _extract_image_ocr(self, path: Path) -> ExtractedDocument:
        if not is_tesseract_available(self.tesseract_cmd):
            raise OCRUnavailableError(
                "Tesseract OCR executable was not found on PATH or standard install directories. "
                "Install Tesseract-OCR or configure its path in Settings to OCR image documents."
            )
        raw = np.fromfile(str(path), dtype=np.uint8)
        img = cv2.imdecode(raw, cv2.IMREAD_COLOR)
        if img is None:
            raise DocumentProcessingError(f"Unable to decode image file '{path.name}'.")

        text = normalize_unicode_preserve_text(self._ocr_bgr_image(img))
        page_texts, page_paras = segment_pages_and_paragraphs(text)
        pages = [
            DocumentPage(page_number=i + 1, text=pt, paragraphs=pp, used_ocr=True)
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
        )

    def _ocr_bgr_image(self, img_bgr: np.ndarray) -> str:
        gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if img_bgr.ndim == 3 else img_bgr
        denoised = cv2.fastNlMeansDenoising(gray, None, h=10, templateWindowSize=7, searchWindowSize=21)
        return pytesseract.image_to_string(denoised, config="--psm 6")
