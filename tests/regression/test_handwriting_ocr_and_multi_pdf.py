"""Regression tests for TrOCR handwriting PDF OCR, multi-PDF queue, reordering, review UI, and downstream compatibility."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pymupdf
import pytest

from app.container import ServiceContainer
from core.document.extractor import DocumentExtractor, inspect_pdf_page_count
from core.document.handwriting_ocr import (
    HandwritingOCRModelUnavailableError,
    OCRCancelledError,
    PageOCRResult,
    RecognizedLineResult,
    TrOCRHandwritingRecognizer,
    check_handwriting_ocr_status,
)
from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.printer.machine_profile import MachineProfile
from core.simulation.simulator import GCodeSimulator
from ui.generation_helper import generate_trajectories_sync
from ui.pages.document_import_page import DocumentImportPage


def _make_digital_pdf(path: Path, page_texts: list[str]) -> Path:
    pdf = pymupdf.open()
    for txt in page_texts:
        pg = pdf.new_page(width=595, height=842)
        pg.insert_text((64, 84), txt, fontsize=12)
    pdf.save(str(path))
    pdf.close()
    return path


def _make_scanned_handwritten_pdf(
    path: Path,
    lines: list[str],
    *,
    skew_deg: float = 0.0,
    with_shadow: bool = False,
    with_ruled_lines: bool = False,
    watermark_text: str | None = None,
    use_synthesizer: bool = False,
) -> Path:
    w, h = 1900, max(900, 320 + 220 * len(lines))
    canvas = np.full((h, w, 3), 246, dtype=np.uint8)
    if with_shadow:
        yy, xx = np.mgrid[0:h, 0:w]
        shade = 1.0 - 0.18 * (xx / float(w)) - 0.12 * (yy / float(h))
        canvas = np.clip(canvas * shade[:, :, None], 145, 255).astype(np.uint8)
    if with_ruled_lines:
        for ry in range(180, h - 80, 140):
            cv2.line(canvas, (70, ry), (w - 70, ry), (196, 196, 214), 2)

    if use_synthesizer:
        synth = HandwritingSynthesizer()
        cfg = SynthesisConfig(
            page_width_mm=190.0,
            page_height_mm=max(100.0, h / 10.0),
            margin_left_mm=14.0,
            margin_top_mm=18.0,
            writing_size_mm=6.4,
            line_spacing_mm=14.0,
            seed=7,
        )
        traj = synth.synthesize("\n".join(lines), config=cfg)
        for st in traj.pages[0].strokes:
            pts = np.array([[int(p.x * 10), int(p.y * 10)] for p in st.points], dtype=np.int32)
            if len(pts) >= 2:
                cv2.polylines(canvas, [pts], False, (88, 66, 54), 5, cv2.LINE_AA)
    else:
        for idx, txt in enumerate(lines):
            cv2.putText(
                canvas,
                txt,
                (90, 220 + idx * 220),
                cv2.FONT_HERSHEY_SCRIPT_COMPLEX,
                2.0,
                (38, 36, 62),
                4,
                cv2.LINE_AA,
            )

    if with_shadow:
        rng = np.random.default_rng(12)
        canvas = np.clip(canvas + rng.normal(0, 3.5, canvas.shape), 0, 255).astype(np.uint8)
    if abs(skew_deg) > 1e-3:
        m_rot = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), skew_deg, 1.0)
        canvas = cv2.warpAffine(canvas, m_rot, (w, h), borderValue=(220, 220, 220))

    ok, buf = cv2.imencode(".png", canvas)
    assert ok
    pdf = pymupdf.open()
    pg = pdf.new_page(width=595, height=round(595 * h / w, 1))
    pg.insert_image(pg.rect, stream=buf.tobytes())
    if watermark_text:
        pg.insert_text((24, 24), watermark_text, fontsize=8)
    pdf.save(str(path))
    pdf.close()
    return path


class _StubRecognizer:
    """Fast deterministic recognizer stub for unit/edge-case tests (non-OCR-accuracy tests)."""

    def __init__(self, *, text_by_call: list[str] | None = None, fail_on_call: int | None = None, low_conf: bool = False):
        self.calls = 0
        self.text_by_call = text_by_call or ["Stub handwritten line"]
        self.fail_on_call = fail_on_call
        self.low_conf = low_conf

    def recognize_page(self, _img_bgr: np.ndarray, *, progress_callback=None, cancel_event=None) -> PageOCRResult:
        if cancel_event is not None and cancel_event.is_set():
            raise OCRCancelledError("Handwriting OCR cancelled by user.")
        self.calls += 1
        if self.fail_on_call == self.calls:
            raise RuntimeError("Simulated TrOCR inference failure")
        txt = self.text_by_call[(self.calls - 1) % len(self.text_by_call)]
        conf = 0.42 if self.low_conf else 0.91
        lr = RecognizedLineResult(
            line_index=0,
            text=txt,
            confidence=conf,
            bbox_px=(10, 10, 300, 50),
            needs_review=self.low_conf,
            review_reason="Low confidence" if self.low_conf else None,
        )
        return PageOCRResult(
            text=txt,
            paragraphs=[txt],
            lines=[lr],
            average_confidence=conf,
            requires_manual_review=self.low_conf,
            warnings=["Low confidence test warning."] if self.low_conf else [],
        )


@pytest.mark.regression
def test_digital_pdf_uses_embedded_text_without_invoking_ocr(tmp_path: Path) -> None:
    pdf_path = _make_digital_pdf(
        tmp_path / "digital.pdf",
        [
            "Digital page one contains embedded text describing relational database normalization in detail.",
            "Digital page two contains embedded text describing B-tree indexing and query optimization.",
        ],
    )
    stub = _StubRecognizer()
    doc = DocumentExtractor(handwriting_recognizer=stub).extract(pdf_path)
    assert stub.calls == 0
    assert len(doc.pages) == 2
    assert all(pg.extraction_method == "digital" for pg in doc.pages)
    assert all(not pg.used_ocr for pg in doc.pages)
    assert all(pg.ocr_status == "not_needed" for pg in doc.pages)
    assert "relational database normalization" in doc.pages[0].text
    assert "B-tree indexing" in doc.pages[1].text


@pytest.mark.regression
def test_real_trocr_offline_recognizes_scanned_handwritten_pdf(tmp_path: Path) -> None:
    status = check_handwriting_ocr_status()
    if not status.ready_offline:
        pytest.skip(f"Offline TrOCR model not cached locally: {status.message}")

    # 1. Skewed, shadowed, noisy, ruled handwritten cursive PDF (HandwritingSynthesizer)
    cursive_pdf = _make_scanned_handwritten_pdf(
        tmp_path / "cursive_scan.pdf",
        [
            "Database normalization reduces redundancy.",
            "Computer networks transfer packets.",
        ],
        skew_deg=2.2,
        with_shadow=True,
        with_ruled_lines=True,
        use_synthesizer=True,
    )
    # 2. Clean script handwriting + simple inline arithmetic
    script_pdf = _make_scanned_handwritten_pdf(
        tmp_path / "script_scan.pdf",
        [
            "Energy equals mass times speed squared.",
            "Calculate 12 + 34 = 46.",
        ],
    )

    ext = DocumentExtractor(allow_model_download=False)
    doc = ext.extract_multiple_pdfs([cursive_pdf, script_pdf])
    assert len(doc.pages) == 2
    assert all(pg.used_ocr for pg in doc.pages)
    assert all(pg.extraction_method == "handwriting_ocr" for pg in doc.pages)
    assert all(pg.ocr_status in {"ok", "needs_review"} for pg in doc.pages)

    p1_low = doc.pages[0].text.lower()
    p2_low = doc.pages[1].text.lower()
    assert "database" in p1_low and "normalization" in p1_low and "redundancy" in p1_low, doc.pages[0].text
    assert "networks" in p1_low, doc.pages[0].text
    assert "0 0" not in doc.pages[0].text, f"Unexpected border artifact in: {doc.pages[0].text}"
    assert "energy" in p2_low and "mass" in p2_low and "speed" in p2_low, doc.pages[1].text
    assert "12" in p2_low and "34" in p2_low and "46" in p2_low, doc.pages[1].text
    # Real token-probability confidence must be meaningful (not collapsed to 0.0)
    assert doc.pages[0].ocr_confidence is not None and doc.pages[0].ocr_confidence > 0.50
    assert doc.pages[1].ocr_confidence is not None and doc.pages[1].ocr_confidence > 0.50


@pytest.mark.regression
def test_mixed_digital_and_handwritten_pdf_detection(tmp_path: Path) -> None:
    # Page 1: embedded digital text, Page 2: pure scanned handwriting, Page 3: full-page scan + tiny watermark
    pdf = pymupdf.open()
    p1 = pdf.new_page(width=595, height=842)
    p1.insert_text(
        (60, 80),
        "Digital cover page with enough embedded text to stay purely digital without OCR.",
        fontsize=12,
    )

    scan_tmp = _make_scanned_handwritten_pdf(tmp_path / "p2.pdf", ["Handwritten note page two."])
    with pymupdf.open(str(scan_tmp)) as sp:
        pdf.insert_pdf(sp)

    mix_tmp = _make_scanned_handwritten_pdf(
        tmp_path / "p3.pdf",
        ["Handwritten scanned note."],
        watermark_text="CamScanner",
    )
    with pymupdf.open(str(mix_tmp)) as mp:
        pdf.insert_pdf(mp)

    out_pdf = tmp_path / "mixed.pdf"
    pdf.save(str(out_pdf))
    pdf.close()

    stub = _StubRecognizer(text_by_call=["Recognized handwritten page 2.", "Recognized mixed page 3."])
    doc = DocumentExtractor(handwriting_recognizer=stub).extract(out_pdf)
    assert stub.calls == 2
    assert len(doc.pages) == 3
    assert doc.pages[0].extraction_method == "digital"
    assert doc.pages[0].used_ocr is False
    assert doc.pages[1].extraction_method == "handwriting_ocr"
    assert doc.pages[1].used_ocr is True
    assert "Recognized handwritten page 2." in doc.pages[1].text
    assert doc.pages[2].extraction_method == "mixed"
    assert doc.pages[2].requires_manual_review is True
    assert "CamScanner" in doc.pages[2].text
    assert "Recognized mixed page 3." in doc.pages[2].text


@pytest.mark.regression
def test_multiple_pdfs_order_reorder_remove_and_page_boundaries_ui(
    qtbot, container: ServiceContainer, tmp_path: Path
) -> None:
    dbms = _make_digital_pdf(
        tmp_path / "DBMS_Assignment.pdf",
        [f"DBMS page {i} content with sufficient embedded text for digital extraction." for i in range(1, 6)],
    )
    daa = _make_digital_pdf(
        tmp_path / "DAA_Assignment.pdf",
        [f"DAA page {i} content with sufficient embedded text for digital extraction." for i in range(1, 5)],
    )
    os_pdf = _make_digital_pdf(
        tmp_path / "OS_Assignment.pdf",
        [f"OS page {i} content with sufficient embedded text for digital extraction." for i in range(1, 4)],
    )

    assert inspect_pdf_page_count(dbms) == 5
    assert inspect_pdf_page_count(daa) == 4
    assert inspect_pdf_page_count(os_pdf) == 3

    page = DocumentImportPage(container)
    qtbot.addWidget(page)
    assert page.add_pdf_files([dbms, daa, os_pdf]) == 3
    assert "3 PDF files — 12 total pages" in page.queue_summary_label.text()

    # Exact initial order: DBMS (1..5), DAA (6..9), OS (10..12)
    doc_12 = container.document_extractor.extract_multiple_pdfs([dbms, daa, os_pdf])
    assert len(doc_12.pages) == 12
    assert len(doc_12.source_files) == 3
    assert [(sf.filename, sf.start_page_number, sf.end_page_number) for sf in doc_12.source_files] == [
        ("DBMS_Assignment.pdf", 1, 5),
        ("DAA_Assignment.pdf", 6, 9),
        ("OS_Assignment.pdf", 10, 12),
    ]
    assert [p.page_number for p in doc_12.pages] == list(range(1, 13))
    assert doc_12.pages[0].source_filename == "DBMS_Assignment.pdf"
    assert doc_12.pages[4].source_page_number == 5
    assert doc_12.pages[5].source_filename == "DAA_Assignment.pdf"
    assert doc_12.pages[5].source_page_number == 1
    assert doc_12.pages[9].source_filename == "OS_Assignment.pdf"
    assert doc_12.pages[11].source_page_number == 3
    assert len(doc_12.full_text.split("\f")) == 12

    # Move Up / Move Down reordering: move OS (row 2) up to row 1 -> DBMS, OS, DAA
    page.pdf_queue_list.setCurrentRow(2)
    page._move_pdf_up()
    assert [q.path.name for q in page._pdf_queue] == [
        "DBMS_Assignment.pdf",
        "OS_Assignment.pdf",
        "DAA_Assignment.pdf",
    ]
    reordered_doc = container.document_extractor.extract_multiple_pdfs([q.path for q in page._pdf_queue])
    assert [sf.filename for sf in reordered_doc.source_files] == [
        "DBMS_Assignment.pdf",
        "OS_Assignment.pdf",
        "DAA_Assignment.pdf",
    ]
    assert reordered_doc.pages[5].source_filename == "OS_Assignment.pdf"
    assert reordered_doc.pages[8].source_filename == "DAA_Assignment.pdf"

    # Remove individual PDF (middle: OS) -> DBMS (5) + DAA (4) = 9 total pages
    page.pdf_queue_list.setCurrentRow(1)
    page._remove_selected_pdf()
    assert [q.path.name for q in page._pdf_queue] == ["DBMS_Assignment.pdf", "DAA_Assignment.pdf"]
    assert "2 PDF files — 9 total pages" in page.queue_summary_label.text()

    # Clear All
    page._clear_pdf_queue()
    assert len(page._pdf_queue) == 0
    assert "No PDFs queued" in page.queue_summary_label.text()


@pytest.mark.regression
def test_browse_document_uses_get_open_file_names_end_to_end(
    qtbot, container: ServiceContainer, tmp_path: Path, monkeypatch
) -> None:
    """Verify Browse button invokes QFileDialog.getOpenFileNames and supports full multi-PDF workflow."""
    from PySide6.QtWidgets import QFileDialog

    p1 = _make_digital_pdf(tmp_path / "One.pdf", ["One page 1 content text for digital extraction."])
    p2 = _make_digital_pdf(
        tmp_path / "Two.pdf",
        [
            "Two page 1 content text for digital extraction.",
            "Two page 2 content text for digital extraction.",
        ],
    )
    p3 = _make_digital_pdf(tmp_path / "Three.pdf", ["Three page 1 content text for digital extraction."])
    p4 = _make_digital_pdf(
        tmp_path / "Four.pdf",
        [
            "Four page 1 content text for digital extraction.",
            "Four page 2 content text for digital extraction.",
        ],
    )

    # Guard: singular getOpenFileName must NEVER be called by DocumentImportPage
    def _forbid_singular(*_args, **_kwargs):
        raise AssertionError("DocumentImportPage must use getOpenFileNames (plural), not getOpenFileName")

    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(_forbid_singular))

    calls: list[list[str]] = []
    next_selection: list[str] = [str(p1), str(p2), str(p3)]

    def _fake_get_open_file_names(*_args, **_kwargs):
        calls.append(list(next_selection))
        return list(next_selection), "PDF Files (*.pdf)"

    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(_fake_get_open_file_names))

    page = DocumentImportPage(container)
    qtbot.addWidget(page)

    # 1. Click Browse button -> selects 3 PDFs simultaneously in ONE dialog operation
    page.browse_btn.click()
    assert len(calls) == 1
    assert [q.path.name for q in page._pdf_queue] == ["One.pdf", "Two.pdf", "Three.pdf"]
    assert page.pdf_queue_list.count() == 3
    assert "3 PDF files — 4 total pages" in page.queue_summary_label.text()

    # 2. Reorder via Move Up / Move Down: move Three.pdf (row 2) up -> One, Three, Two
    page.pdf_queue_list.setCurrentRow(2)
    page.btn_pdf_up.click()
    assert [q.path.name for q in page._pdf_queue] == ["One.pdf", "Three.pdf", "Two.pdf"]

    # 3. Remove middle item (Three.pdf) -> One, Two (3 total pages)
    page.pdf_queue_list.setCurrentRow(1)
    page.btn_pdf_remove.click()
    assert [q.path.name for q in page._pdf_queue] == ["One.pdf", "Two.pdf"]
    assert "2 PDF files — 3 total pages" in page.queue_summary_label.text()

    # 4. Browse again -> append Four.pdf while ignoring duplicate One.pdf
    next_selection[:] = [str(p1), str(p4)]
    page.browse_btn.click()
    assert len(calls) == 2
    assert [q.path.name for q in page._pdf_queue] == ["One.pdf", "Two.pdf", "Four.pdf"]
    assert "3 PDF files — 5 total pages" in page.queue_summary_label.text()

    # 5. Process queue synchronously through extractor and verify exact file & page order
    doc = container.document_extractor.extract_multiple_pdfs([q.path for q in page._pdf_queue])
    page._apply_extracted_document(doc)
    assert len(doc.pages) == 5
    assert [(sf.filename, sf.start_page_number, sf.end_page_number) for sf in doc.source_files] == [
        ("One.pdf", 1, 1),
        ("Two.pdf", 2, 3),
        ("Four.pdf", 4, 5),
    ]
    assert "One page 1" in doc.pages[0].text
    assert "Two page 1" in doc.pages[1].text
    assert "Two page 2" in doc.pages[2].text
    assert "Four page 1" in doc.pages[3].text
    assert "Four page 2" in doc.pages[4].text

    # 6. Clear and select only ONE PDF -> still works cleanly
    page.btn_pdf_clear.click()
    next_selection[:] = [str(p3)]
    page.browse_btn.click()
    assert [q.path.name for q in page._pdf_queue] == ["Three.pdf"]
    assert "1 PDF file — 1 total page" in page.queue_summary_label.text()


@pytest.mark.regression
def test_ocr_failure_review_badges_and_cancellation(
    qtbot, container: ServiceContainer, tmp_path: Path
) -> None:
    pdf = pymupdf.open()
    for i in range(1, 4):
        s_tmp = _make_scanned_handwritten_pdf(tmp_path / f"fail_p{i}.pdf", [f"Scan line {i}."])
        with pymupdf.open(str(s_tmp)) as sp:
            pdf.insert_pdf(sp)
    multi_scan = tmp_path / "three_scans.pdf"
    pdf.save(str(multi_scan))
    pdf.close()

    # 1. Failure on page 2 MUST NOT silently become empty; page 1 low-conf needs review; page 3 succeeds
    stub_fail = _StubRecognizer(
        text_by_call=["Low conf text p1", "Skipped", "Recovered page 3"],
        fail_on_call=2,
        low_conf=False,
    )
    doc_fail = DocumentExtractor(handwriting_recognizer=stub_fail).extract(multi_scan)
    assert len(doc_fail.pages) == 3
    assert doc_fail.pages[0].extraction_method == "handwriting_ocr"
    assert doc_fail.pages[1].extraction_method == "ocr_failed"
    assert doc_fail.pages[1].ocr_status == "failed"
    assert doc_fail.pages[1].requires_manual_review is True
    assert "Simulated TrOCR inference failure" in (doc_fail.pages[1].ocr_error or "")
    assert doc_fail.pages[2].extraction_method == "handwriting_ocr"
    assert "Recovered page 3" in doc_fail.pages[2].text
    assert len(doc_fail.failed_ocr_pages()) == 1
    assert any("FAILED" in w for w in doc_fail.warnings)

    # Review UI distinguishes badges clearly and preserves edited OCR text on send
    page = DocumentImportPage(container)
    qtbot.addWidget(page)
    page._apply_extracted_document(doc_fail)
    labels = [page.page_status_list.item(i).text() for i in range(page.page_status_list.count())]
    assert "[HANDWRITING OCR]" in labels[0]
    assert "[OCR FAILED]" in labels[1]
    assert "[HANDWRITING OCR]" in labels[2]

    # Edit page 2 manually in the review area and send to editor
    edited_pages = page.preview_edit.toPlainText().split("\f")
    edited_pages[1] = "Manually entered text for page 2."
    page.preview_edit.setPlainText("\f".join(edited_pages))
    page._finalize_send_to_editor()
    assert container.active_state.extracted_document is not None
    assert container.active_state.extracted_document.pages[1].text == "Manually entered text for page 2."
    assert "Manually entered text for page 2." in container.active_state.document_text

    # 2. Cooperative cancellation stops OCR cleanly
    cancel_ev = threading.Event()
    cancel_ev.set()
    with pytest.raises(OCRCancelledError):
        DocumentExtractor(handwriting_recognizer=_StubRecognizer()).extract(
            multi_scan,
            cancel_event=cancel_ev,
        )

    # 3. Missing uncached offline model raises actionable HandwritingOCRModelUnavailableError
    bad_rec = TrOCRHandwritingRecognizer(
        "nonexistent-org/missing-trocr-model-xyz",
        allow_download=False,
    )
    with pytest.raises(HandwritingOCRModelUnavailableError, match="not cached locally"):
        bad_rec.ensure_loaded()


@pytest.mark.regression
def test_multi_pdf_preserves_diagrams_and_feeds_downstream_pipeline(
    container: ServiceContainer, tmp_path: Path
) -> None:
    expt1 = Path("tests/fixtures/Expt1.pdf")
    assert expt1.exists()
    second_pdf = _make_digital_pdf(
        tmp_path / "Appendix.pdf",
        ["Appendix notes page with embedded digital text continuing after the diagram experiment."],
    )

    # Combine Expt1.pdf (with diagram) + Appendix.pdf -> unique IDs, diagram preserved
    doc = DocumentExtractor().extract_multiple_pdfs([expt1, second_pdf])
    assert len(doc.pages) == 2
    assert len(doc.all_diagrams()) == 1
    diag = doc.all_diagrams()[0]
    assert diag.page_number == 1
    diag.inclusion_choice = "include"

    # Combining two copies of Expt1.pdf must NOT collide on diagram IDs or page numbers
    doc_dup = DocumentExtractor().extract_multiple_pdfs([expt1, expt1])
    dup_diags = doc_dup.all_diagrams()
    assert len(dup_diags) == 2
    assert len({d.id for d in dup_diags}) == 2
    assert [d.page_number for d in dup_diags] == [1, 2]

    # Pass combined document into existing unchanged downstream pipeline -> valid G-code & simulation
    st = container.active_state
    st.extracted_document = doc
    st.document_text = doc.full_text
    st.detected_diagrams = doc.all_diagrams()
    st.active_machine = MachineProfile(name="Downstream Verify", paper_width_mm=148.0, paper_height_mm=200.0)

    drawing_doc, traj = generate_trajectories_sync(container)
    assert drawing_doc is not None
    assert traj.total_pages >= 1
    assert any(len(pg.diagram_strokes) > 10 for pg in drawing_doc.pages)
    assert any(len(pg.handwriting_strokes) > 20 for pg in drawing_doc.pages)

    gen = GCodeGenerator().generate(traj, st.active_machine, GCodeGenerationConfig())
    assert gen.validation_report.is_valid, gen.validation_report.errors
    sim = GCodeSimulator().simulate(gen.combined_gcode, st.active_machine)
    assert sim.out_of_bounds_count == 0
