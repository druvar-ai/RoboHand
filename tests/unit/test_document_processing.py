"""Unit tests for document extraction, paragraph/page breaks, and Unicode validation."""

from __future__ import annotations

from pathlib import Path

import docx
import pymupdf
import pytest

from core.document.extractor import DocumentExtractor
from core.document.text_validator import validate_text_characters
from core.exceptions import OCRUnavailableError


@pytest.mark.unit
def test_extract_txt_preserves_paragraphs_and_page_breaks(tmp_path: Path) -> None:
    p = tmp_path / "notes.txt"
    p.write_text("First paragraph.\n\nSecond paragraph!\fPage two line.", encoding="utf-8")

    extractor = DocumentExtractor()
    doc = extractor.extract(p)
    assert doc.source_type == "txt"
    assert len(doc.pages) == 2
    assert len(doc.paragraphs) == 3
    assert "Second paragraph!" in doc.full_text


@pytest.mark.unit
def test_extract_docx_with_page_break(tmp_path: Path) -> None:
    d = docx.Document()
    d.add_paragraph("Alpha paragraph, with punctuation; ok!")
    p2 = d.add_paragraph()
    p2.add_run("Before break").add_break(docx.enum.text.WD_BREAK.PAGE)
    d.add_paragraph("After break paragraph.")
    out = tmp_path / "sample.docx"
    d.save(str(out))

    doc = DocumentExtractor().extract(out)
    assert doc.source_type == "docx"
    assert len(doc.pages) == 2
    assert "Alpha paragraph" in doc.pages[0].text
    assert "After break" in doc.pages[1].text


@pytest.mark.unit
def test_extract_pdf_multipage(tmp_path: Path) -> None:
    pdf_path = tmp_path / "test.pdf"
    pdf = pymupdf.open()
    pg1 = pdf.new_page()
    pg1.insert_text((72, 72), "Page One PDF Text.")
    pg2 = pdf.new_page()
    pg2.insert_text((72, 72), "Page Two PDF Text.")
    pdf.save(str(pdf_path))
    pdf.close()

    doc = DocumentExtractor().extract(pdf_path)
    assert doc.source_type == "pdf"
    assert len(doc.pages) == 2
    assert "Page One PDF Text." in doc.pages[0].text
    assert "Page Two PDF Text." in doc.pages[1].text


@pytest.mark.unit
def test_unicode_unsupported_character_flagged_never_silently_dropped() -> None:
    text = "Hello 😀 World — test"
    issues = validate_text_characters(text)
    chars = {i.character for i in issues}
    assert "😀" in chars


@pytest.mark.unit
def test_image_ocr_reports_unavailable_cleanly_when_ocr_unavailable(tmp_path: Path, monkeypatch) -> None:
    from core.document.handwriting_ocr import HandwritingOCRStatus

    img_path = tmp_path / "scan.png"
    img_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    monkeypatch.setattr("core.document.extractor.is_tesseract_available", lambda _cmd=None: False)
    monkeypatch.setattr(
        "core.document.extractor.check_handwriting_ocr_status",
        lambda *_a, **_kw: HandwritingOCRStatus(
            dependencies_installed=False,
            missing_dependencies=["transformers"],
            model_id="microsoft/trocr-base-handwritten",
            model_cached_locally=False,
            cache_dir=None,
            device="cpu",
            device_name="CPU",
            ready_offline=False,
            message="Handwriting OCR unavailable in test.",
        ),
    )

    with pytest.raises(OCRUnavailableError):
        DocumentExtractor().extract(img_path)
