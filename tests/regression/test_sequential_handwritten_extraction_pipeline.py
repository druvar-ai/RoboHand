"""Regression tests for the sequential 5-stage handwritten ruled-notebook extraction pipeline."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import cv2
import docx
import numpy as np
import pymupdf
import pytest

from core.document.extraction_pipeline import (
    ExtractedPageState,
    export_extracted_document,
    stage1_import_and_prepare,
    stage2_remove_ruled_lines,
    stage3_detect_handwriting_regions,
    stage3_recognize_handwriting,
)
from core.document.ocr_eval import (
    cleanup_debug_dir,
    compute_cer,
    compute_wer,
    create_controlled_debug_dir,
    evaluate_sample,
    summarize_evaluation,
)
from core.document.handwriting_ocr import (
    DEFAULT_HANDWRITING_OCR_MODEL,
    OCRCancelledError,
    PageOCRResult,
    RecognizedLineResult,
    TrOCRHandwritingRecognizer,
    check_handwriting_ocr_status,
)
from core.document.ruled_line_removal import (
    RuledLineRemovalConfig,
    detect_and_remove_ruled_lines,
)
from core.exceptions import DocumentProcessingError


def _make_ruled_notebook_page(
    *,
    width: int = 1000,
    height: int = 700,
    line_spacing: int = 70,
    line_color_bgr: tuple[int, int, int] = (210, 180, 140),
    line_thickness: int = 2,
    dotted: bool = False,
    curved: bool = False,
    with_lines: bool = True,
    with_text: bool = True,
    text_color_bgr: tuple[int, int, int] = (25, 25, 25),
    text_lines: tuple[str, ...] = ("Hello World", "Notebook Test"),
) -> np.ndarray:
    img = np.full((height, width, 3), 252, dtype=np.uint8)
    ys: list[int] = []
    if with_lines:
        for y in range(110, height - 60, line_spacing):
            ys.append(y)
            if curved:
                pts = []
                for x in range(40, width - 40, 20):
                    dy = int(round(5.0 * np.sin(np.pi * (x - 40) / max(1, width - 80))))
                    pts.append((x, y + dy))
                cv2.polylines(img, [np.array(pts, dtype=np.int32)], False, line_color_bgr, line_thickness)
            elif dotted:
                for x in range(40, width - 40, 16):
                    cv2.line(img, (x, y), (min(width - 40, x + 7), y), line_color_bgr, line_thickness)
            else:
                cv2.line(img, (40, y), (width - 40, y), line_color_bgr, line_thickness)

    if with_text:
        for i, txt in enumerate(text_lines):
            base_y = ys[i] if i < len(ys) else (120 + i * line_spacing)
            cv2.putText(
                img,
                txt,
                (110, base_y - 2),
                cv2.FONT_HERSHEY_SCRIPT_SIMPLEX,
                1.25,
                text_color_bgr,
                3,
                cv2.LINE_AA,
            )
    return img


def _save_images_as_pdf(images_bgr: list[np.ndarray], out_path: Path) -> Path:
    pdf = pymupdf.open()
    try:
        for bgr in images_bgr:
            h, w = bgr.shape[:2]
            ok, buf = cv2.imencode(".png", bgr)
            assert ok
            pg = pdf.new_page(width=float(w * 0.6), height=float(h * 0.6))
            pg.insert_image(pg.rect, stream=buf.tobytes())
        pdf.save(str(out_path))
    finally:
        pdf.close()
    return out_path


@pytest.mark.parametrize(
    "name,line_color,line_spacing,dotted,curved",
    [
        ("light_gray", (195, 195, 195), 70, False, False),
        ("blue", (215, 175, 120), 65, False, False),
        ("pink_red", (175, 165, 225), 75, False, False),
        ("dotted", (180, 180, 180), 70, True, False),
        ("curved", (200, 170, 130), 70, False, True),
    ],
)
def test_ruled_line_detection_and_removal_variants(name, line_color, line_spacing, dotted, curved):
    page = _make_ruled_notebook_page(
        line_color_bgr=line_color,
        line_spacing=line_spacing,
        dotted=dotted,
        curved=curved,
        with_text=True,
        text_color_bgr=(20, 20, 20),
    )
    cfg = RuledLineRemovalConfig(
        sensitivity=0.55,
        handle_dotted_lines=dotted,
        handle_curved_lines=curved,
    )
    res = detect_and_remove_ruled_lines(page, cfg)
    assert res.detected_line_count >= 5, f"Expected ruling detected for {name}, got {res.detected_line_count}"
    assert res.removed_pixel_count > 1000
    assert res.ruled_line_mask.shape == page.shape[:2]
    assert res.cleaned_bgr.shape == page.shape

    # Ensure dark handwriting pixels above the line are largely preserved
    orig_ink = np.mean(page, axis=2) < 100
    clean_ink = np.mean(res.cleaned_bgr, axis=2) < 110
    preserved_ratio = float(np.sum(orig_ink & clean_ink)) / max(1, int(np.sum(orig_ink)))
    assert preserved_ratio >= 0.85, f"Handwriting damaged for {name}: preserved={preserved_ratio:.2%}"


def test_preserves_colored_handwriting_crossing_ruled_lines():
    # Blue ruling with dark-green/black and strong blue handwriting crossing it
    page = _make_ruled_notebook_page(
        line_color_bgr=(210, 190, 160),
        with_text=True,
        text_color_bgr=(20, 110, 25),
        text_lines=("gyqp crossing", "Hello Green"),
    )
    res = detect_and_remove_ruled_lines(page, RuledLineRemovalConfig(preserve_colored_handwriting=True))
    assert res.detected_line_count >= 5

    # Green ink mask (G noticeably greater than R and B)
    g_orig = (page[:, :, 1].astype(int) - page[:, :, 2].astype(int)) > 40
    g_clean = (res.cleaned_bgr[:, :, 1].astype(int) - res.cleaned_bgr[:, :, 2].astype(int)) > 30
    assert int(np.sum(g_orig)) > 500
    ratio = float(np.sum(g_orig & g_clean)) / float(np.sum(g_orig))
    assert ratio >= 0.80, f"Colored handwriting damaged: ratio={ratio:.2%}"


def test_unruled_page_left_untouched():
    page = _make_ruled_notebook_page(with_lines=False, with_text=True)
    res = detect_and_remove_ruled_lines(page, RuledLineRemovalConfig())
    assert res.detected_line_count == 0
    assert res.removed_pixel_count == 0
    assert np.array_equal(res.cleaned_bgr, page)


def test_short_underline_and_math_minus_preserved():
    img = np.full((600, 900, 3), 252, dtype=np.uint8)
    # Single short handwritten underline + a math minus sign (not periodic ruling)
    cv2.line(img, (150, 260), (340, 260), (30, 30, 30), 3)
    cv2.line(img, (420, 240), (465, 240), (30, 30, 30), 3)
    res = detect_and_remove_ruled_lines(img, RuledLineRemovalConfig(periodicity_check=True))
    assert res.detected_line_count == 0
    assert int(np.sum(res.ruled_line_mask > 0)) == 0


def test_stage1_multipage_skewed_pdf_preserves_order_and_original(tmp_path: Path):
    p1 = _make_ruled_notebook_page(text_lines=("Page One",))
    # Slightly skew page 2 by 2.5 degrees
    raw_p2 = _make_ruled_notebook_page(text_lines=("Page Two",))
    h, w = raw_p2.shape[:2]
    mat = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), 2.5, 1.0)
    p2 = cv2.warpAffine(raw_p2, mat, (w, h), borderValue=(252, 252, 252))

    pdf_path = _save_images_as_pdf([p1, p2], tmp_path / "scan_2p.pdf")
    pages = stage1_import_and_prepare([pdf_path], dpi=150)
    assert len(pages) == 2
    assert [p.page_number for p in pages] == [1, 2]
    assert [p.source_page_number for p in pages] == [1, 2]
    assert pages[0].original_bgr is not pages[0].prepared_bgr


def test_stage2_undo_and_reset():
    page = _make_ruled_notebook_page()
    st = ExtractedPageState(
        page_number=1,
        source_filename="a.png",
        source_path="a.png",
        source_page_number=1,
        page_width_pt=600.0,
        page_height_pt=420.0,
        original_bgr=page.copy(),
        prepared_bgr=page.copy(),
    )
    stage2_remove_ruled_lines([st], RuledLineRemovalConfig(sensitivity=0.5))
    first_removed = st.ruled_pixels_removed
    assert first_removed > 0

    stage2_remove_ruled_lines([st], RuledLineRemovalConfig(sensitivity=0.85))
    assert st.can_undo_stage2()
    assert st.undo_stage2() is True
    assert st.ruled_pixels_removed == first_removed

    st.reset_stage2()
    assert st.ruled_lines_detected == 0
    assert np.array_equal(st.cleaned_bgr, st.prepared_bgr)


def test_stage3_uses_cleaned_page_and_handles_low_confidence_and_failure():
    page = _make_ruled_notebook_page(with_text=True)
    st_ok = ExtractedPageState(
        page_number=1,
        source_filename="p1.png",
        source_path="p1.png",
        source_page_number=1,
        page_width_pt=600.0,
        page_height_pt=420.0,
        original_bgr=page.copy(),
        prepared_bgr=page.copy(),
    )
    st_fail = ExtractedPageState(
        page_number=2,
        source_filename="p2.png",
        source_path="p2.png",
        source_page_number=2,
        page_width_pt=600.0,
        page_height_pt=420.0,
        original_bgr=page.copy(),
        prepared_bgr=page.copy(),
    )
    stage2_remove_ruled_lines([st_ok, st_fail])

    seen_imgs: list[np.ndarray] = []

    class FakeRec:
        def recognize_page(self, img_bgr, progress_callback=None, cancel_event=None):
            seen_imgs.append(img_bgr)
            if len(seen_imgs) == 2:
                raise RuntimeError("Simulated model inference crash")
            return PageOCRResult(
                text="Uncertain words",
                lines=[RecognizedLineResult(line_index=0, text="Uncertain words", confidence=0.35, bbox_px=(0, 0, 10, 10), needs_review=True)],
                average_confidence=0.35,
                requires_manual_review=True,
                warnings=["Low confidence"],
            )

    stage3_recognize_handwriting([st_ok, st_fail], recognizer=FakeRec())
    assert len(seen_imgs) == 2
    assert np.array_equal(seen_imgs[0], st_ok.cleaned_bgr)
    assert st_ok.ocr_status == "needs_review"
    assert st_ok.recognized_text == "Uncertain words"
    assert st_fail.ocr_status == "failed"
    assert "Simulated model inference crash" in (st_fail.ocr_error or "")


def test_stage1_cancellation():
    page = _make_ruled_notebook_page()
    st = ExtractedPageState(
        page_number=1,
        source_filename="a.png",
        source_path="a.png",
        source_page_number=1,
        page_width_pt=600.0,
        page_height_pt=420.0,
        original_bgr=page.copy(),
        prepared_bgr=page.copy(),
    )
    ev = threading.Event()
    ev.set()
    with pytest.raises(OCRCancelledError):
        stage2_remove_ruled_lines([st], cancel_event=ev)


def test_export_txt_docx_pdf_and_protect_source(tmp_path: Path):
    src = tmp_path / "source.pdf"
    src.write_bytes(b"%PDF-1.4 dummy")
    blank = np.full((200, 200, 3), 255, dtype=np.uint8)
    pages = [
        ExtractedPageState(
            page_number=1,
            source_filename=src.name,
            source_path=str(src),
            source_page_number=1,
            page_width_pt=600.0,
            page_height_pt=800.0,
            original_bgr=blank,
            prepared_bgr=blank,
            recognized_text="First page content",
            ocr_status="ok",
        ),
        ExtractedPageState(
            page_number=2,
            source_filename=src.name,
            source_path=str(src),
            source_page_number=2,
            page_width_pt=600.0,
            page_height_pt=800.0,
            original_bgr=blank,
            prepared_bgr=blank,
            recognized_text="Second page content",
            ocr_status="ok",
        ),
    ]

    with pytest.raises(DocumentProcessingError):
        export_extracted_document(pages, src, "pdf")

    txt_out = export_extracted_document(pages, tmp_path / "out.txt", "txt")
    assert txt_out.read_text(encoding="utf-8") == "First page content\fSecond page content"

    docx_out = export_extracted_document(pages, tmp_path / "out.docx", "docx")
    loaded = docx.Document(str(docx_out))
    joined = "\n".join(p.text for p in loaded.paragraphs)
    assert "First page content" in joined and "Second page content" in joined

    pdf_out = export_extracted_document(pages, tmp_path / "out.pdf", "pdf")
    with pymupdf.open(str(pdf_out)) as doc:
        assert len(doc) == 2
        assert "First page content" in doc[0].get_text()
        assert "Second page content" in doc[1].get_text()


def test_real_offline_trocr_on_cleaned_ruled_notebook_pdf(tmp_path: Path):
    status = check_handwriting_ocr_status(DEFAULT_HANDWRITING_OCR_MODEL)
    if not status.ready_offline:
        pytest.skip(f"Offline TrOCR model unavailable: {status.message}")

    scan = _make_ruled_notebook_page(
        line_color_bgr=(210, 180, 140),
        line_spacing=90,
        text_lines=("Hello world",),
        text_color_bgr=(20, 20, 20),
    )
    pdf_path = _save_images_as_pdf([scan], tmp_path / "ruled_sample.pdf")

    pages = stage1_import_and_prepare([pdf_path], dpi=180)
    stage2_remove_ruled_lines(pages, RuledLineRemovalConfig(sensitivity=0.55))
    assert pages[0].ruled_lines_detected >= 4

    rec = TrOCRHandwritingRecognizer(DEFAULT_HANDWRITING_OCR_MODEL, allow_download=False)
    stage3_recognize_handwriting(pages, recognizer=rec)
    assert pages[0].ocr_status in {"ok", "needs_review"}
    assert len(pages[0].recognized_text.strip()) > 0
    assert "hello" in pages[0].recognized_text.lower() or "world" in pages[0].recognized_text.lower()


def test_handwritten_extraction_page_ui_navigation(qtbot, tmp_path: Path):
    from ui.pages.handwritten_extraction_page import HandwrittenExtractionPage

    dummy_container = SimpleNamespace(config=SimpleNamespace())
    page = HandwrittenExtractionPage(dummy_container)
    qtbot.addWidget(page)
    page.show()

    assert page.step_stack.count() == 8
    assert page.s3_orig_panel is not None
    assert page.s3_mask_panel is not None
    assert page.s3_clean_panel is not None
    assert page.s5c_overlay_panel is not None
    assert page.s5c_raw_crop_panel is not None
    assert page.s5c_model_input_panel is not None

    scan = _make_ruled_notebook_page(text_lines=("Sample text",))
    st = ExtractedPageState(
        page_number=1,
        source_filename="sample.png",
        source_path=str(tmp_path / "sample.png"),
        source_page_number=1,
        page_width_pt=600.0,
        page_height_pt=420.0,
        original_bgr=scan,
        prepared_bgr=scan,
        recognized_text="Sample text",
        ocr_status="ok",
    )
    page._pages = [st]
    page.go_to_step(2)
    assert page.step_stack.currentIndex() == 2
    assert "Page 1 / 1" in page.s3_page_lbl.text()

    # Jump back to step 1 without losing loaded pages
    page.go_to_step(0)
    assert page.step_stack.currentIndex() == 0
    assert len(page._pages) == 1

    # Step 7 editing syncs back to page state
    page.go_to_step(6)
    page.s5_text_edit.setPlainText("Edited text")
    assert st.recognized_text == "Edited text"


def test_cer_wer_evaluation_and_visual_debug_artifacts(tmp_path: Path):
    assert compute_cer("abc", "abc") == 0.0
    assert compute_wer("hello world", "hello there") == 0.5

    scored = evaluate_sample(
        sample_id="s1",
        category="clean",
        source_path="s1.png",
        pipeline_name="new",
        ground_truth="Hello world",
        recognized_text="Hello world",
        raw_model_text="Hello world",
        processing_time_ms=120.0,
        line_count=1,
    )
    unscored = evaluate_sample(
        sample_id="s2",
        category="unlabeled",
        source_path="s2.png",
        pipeline_name="new",
        ground_truth=None,
        recognized_text="something",
        raw_model_text="something",
        processing_time_ms=80.0,
        line_count=1,
    )
    assert scored.scored is True and scored.cer == 0.0 and scored.wer == 0.0
    assert unscored.scored is False and unscored.cer is None and unscored.wer is None
    summ = summarize_evaluation([scored, unscored])
    assert summ["new"]["scored_samples"] == 1
    assert summ["new"]["unscored_samples"] == 1

    scan = _make_ruled_notebook_page(text_lines=("Debug test",))
    st = ExtractedPageState(
        page_number=1,
        source_filename="dbg.png",
        source_path=str(tmp_path / "dbg.png"),
        source_page_number=1,
        page_width_pt=600.0,
        page_height_pt=420.0,
        original_bgr=scan,
        prepared_bgr=scan,
    )
    stage2_remove_ruled_lines([st])
    stage3_detect_handwriting_regions([st], variant="natural_color")
    assert len(st.detected_crops) >= 1
    assert st.detected_crops[0].raw_crop_rgb is not None
    assert st.regions_overlay_bgr is not None

    dbg_dir = create_controlled_debug_dir()
    try:
        class FakeRec:
            def recognize_lines(self, crops, decoding=None, progress_callback=None, cancel_event=None):
                return [
                    RecognizedLineResult(
                        line_index=c.line_index,
                        text="Debug test",
                        raw_model_text="Debug test ",
                        confidence=0.91,
                        bbox_px=c.bbox_px,
                    )
                    for c in crops
                ]

        stage3_recognize_handwriting([st], recognizer=FakeRec(), debug_root=dbg_dir)
        assert st.debug_artifacts is not None
        assert Path(st.debug_artifacts.original_path).exists()
        assert Path(st.debug_artifacts.deskewed_path).exists()
        assert Path(st.debug_artifacts.ruled_mask_path).exists()
        assert Path(st.debug_artifacts.cleaned_path).exists()
        assert Path(st.debug_artifacts.regions_overlay_path).exists()
        assert Path(st.debug_artifacts.report_json_path).exists()
        assert len(st.debug_artifacts.raw_crop_paths) == len(st.detected_crops)
        assert len(st.debug_artifacts.model_input_paths) == len(st.detected_crops)
        assert st.raw_model_text.strip() == "Debug test"
    finally:
        cleanup_debug_dir(dbg_dir)
    assert not dbg_dir.exists()
