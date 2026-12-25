"""Regression tests for PDF input, multi-page red-ink removal, PDF/JPG export, and OCR independence."""

from __future__ import annotations

import threading
from pathlib import Path

import cv2
import numpy as np
import pymupdf
import pytest

from app.container import ServiceContainer
from core.exceptions import RedInkRemovalError
from core.handwriting.red_ink_removal import (
    RedInkConfig,
    RedInkEditorSession,
    RedInkRemover,
    export_pages_to_jpegs,
    export_pages_to_pdf,
    render_pdf_pages_for_red_ink,
)
from ui.pages.red_ink_removal_page import RedInkRemovalPage


def _make_page_with_black_blue_and_red(
    w: int = 800,
    h: int = 600,
    *,
    label: str = "Page",
    overlap_red: bool = False,
) -> np.ndarray:
    img = np.full((h, w, 3), 248, dtype=np.uint8)
    # Black handwriting text
    cv2.putText(img, f"{label} black", (60, 180), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.8, (25, 25, 28), 4, cv2.LINE_AA)
    # Blue handwriting text
    cv2.putText(img, "blue ink", (60, 320), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.8, (175, 70, 20), 4, cv2.LINE_AA)
    # Red tick mark (clear red annotation)
    cv2.line(img, (540, 140), (575, 195), (20, 20, 225), 5)
    cv2.line(img, (575, 195), (650, 95), (20, 20, 225), 5)
    # Red underline
    cv2.line(img, (60, 355), (340, 355), (25, 25, 220), 4)
    if overlap_red:
        cv2.line(img, (100, 120), (260, 210), (25, 25, 230), 5)
    return img


def _make_multipage_red_ink_pdf(path: Path) -> Path:
    pdf = pymupdf.open()
    specs = [
        (595.0, 842.0, "One", False),   # portrait A4
        (842.0, 595.0, "Two", True),    # landscape A4 with overlap
        (420.0, 595.0, "Three", False), # portrait A5
    ]
    for w_pt, h_pt, lbl, overlap in specs:
        img = _make_page_with_black_blue_and_red(
            int(round(w_pt * 1.5)),
            int(round(h_pt * 1.5)),
            label=lbl,
            overlap_red=overlap,
        )
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        assert ok
        pg = pdf.new_page(width=w_pt, height=h_pt)
        pg.insert_image(pg.rect, stream=buf.tobytes())
    pdf.save(str(path))
    pdf.close()
    return path


@pytest.mark.regression
def test_render_pdf_remove_red_ink_preserve_black_blue_and_export_pdf_and_jpegs(tmp_path: Path) -> None:
    src_pdf = _make_multipage_red_ink_pdf(tmp_path / "scanned_marked.pdf")

    rendered = render_pdf_pages_for_red_ink(src_pdf, dpi=150)
    assert len(rendered) == 3
    # Dimensions & orientation preserved
    assert rendered[0][1] == pytest.approx(595.0, abs=0.5) and rendered[0][2] == pytest.approx(842.0, abs=0.5)
    assert rendered[1][1] == pytest.approx(842.0, abs=0.5) and rendered[1][2] == pytest.approx(595.0, abs=0.5)
    assert rendered[2][1] == pytest.approx(420.0, abs=0.5) and rendered[2][2] == pytest.approx(595.0, abs=0.5)

    remover = RedInkRemover()
    cfg = RedInkConfig()
    cleaned_with_size: list[tuple[np.ndarray, float, float]] = []
    for bgr, w_pt, h_pt in rendered:
        res = remover.detect_and_remove(bgr, cfg)
        assert res.removed_pixel_count > 500
        # Black and blue handwriting pixels must remain strongly preserved
        assert np.count_nonzero(res.protected_ink_mask) > 500
        # Red pixels in cleaned image must drop dramatically
        hsv_orig = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        hsv_clean = cv2.cvtColor(res.cleaned_bgr, cv2.COLOR_BGR2HSV)
        red_orig = np.count_nonzero(((hsv_orig[:, :, 0] <= 14) | (hsv_orig[:, :, 0] >= 162)) & (hsv_orig[:, :, 1] >= 80))
        red_clean = np.count_nonzero(((hsv_clean[:, :, 0] <= 14) | (hsv_clean[:, :, 0] >= 162)) & (hsv_clean[:, :, 1] >= 80))
        assert red_clean < red_orig * 0.25
        cleaned_with_size.append((res.cleaned_bgr, w_pt, h_pt))

    # Export multi-page PDF and verify exact page count, order, dimensions & orientation
    out_pdf = export_pages_to_pdf(cleaned_with_size, tmp_path / "cleaned_out.pdf")
    assert out_pdf.exists()
    with pymupdf.open(str(out_pdf)) as check_pdf:
        assert len(check_pdf) == 3
        assert check_pdf[0].rect.width == pytest.approx(595.0, abs=0.5)
        assert check_pdf[0].rect.height == pytest.approx(842.0, abs=0.5)
        assert check_pdf[1].rect.width == pytest.approx(842.0, abs=0.5)
        assert check_pdf[1].rect.height == pytest.approx(595.0, abs=0.5)
        assert check_pdf[2].rect.width == pytest.approx(420.0, abs=0.5)
        assert check_pdf[2].rect.height == pytest.approx(595.0, abs=0.5)

    # Export individual JPGs in exact order
    jpg_dir = tmp_path / "jpgs"
    saved_jpgs = export_pages_to_jpegs([p[0] for p in cleaned_with_size], jpg_dir, stem="notes")
    assert [p.name for p in saved_jpgs] == [
        "notes_page_001.jpg",
        "notes_page_002.jpg",
        "notes_page_003.jpg",
    ]
    assert all(p.exists() and p.stat().st_size > 1000 for p in saved_jpgs)

    # Safeguards: max_pages and cooperative cancellation
    with pytest.raises(RedInkRemovalError, match="safety limit"):
        render_pdf_pages_for_red_ink(src_pdf, max_pages=2)
    cancel_ev = threading.Event()
    cancel_ev.set()
    with pytest.raises(RedInkRemovalError, match="cancelled"):
        render_pdf_pages_for_red_ink(src_pdf, cancel_event=cancel_ev)


@pytest.mark.regression
def test_red_ink_removal_page_pdf_workflow_independent_of_ocr(
    qtbot, container: ServiceContainer, tmp_path: Path, monkeypatch
) -> None:
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    src_pdf = _make_multipage_red_ink_pdf(tmp_path / "ui_marked.pdf")
    page = RedInkRemovalPage(container)
    qtbot.addWidget(page)
    page.show()

    rendered = render_pdf_pages_for_red_ink(src_pdf, dpi=120)
    page._source_path = src_pdf
    page._is_pdf_mode = True
    page._page_dims_pt = [(w, h) for _, w, h in rendered]
    page._page_sessions = [page._make_raw_session(bgr) for bgr, _, _ in rendered]
    page._page_reports = [f"Page {i + 1}" for i in range(len(rendered))]
    page._switch_page(0)
    assert page.page_spin.isVisible()
    assert page.save_jpgs_btn.isVisible()
    assert page.page_total_lbl.text() == "/ 3"

    # Process pages independently (reversible: original_bgr preserved)
    cfg = RedInkConfig()
    results = [container.red_ink_remover.detect_and_remove(s.original_bgr, cfg) for s in page._page_sessions]
    page._page_sessions = [RedInkEditorSession(r, inpaint_radius=cfg.inpaint_radius_px) for r in results]
    page._switch_page(1)
    assert not np.array_equal(page._session.original_bgr, page._session.current_bgr)
    page.cb_before.setChecked(True)
    assert page.canvas._show_before is True

    # Export multi-page PDF via UI handler
    out_pdf = tmp_path / "ui_cleaned.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **kw: (str(out_pdf), "PDF Files (*.pdf)")))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **kw: QMessageBox.StandardButton.Ok))
    page._save_cleaned_image()
    assert out_pdf.exists()
    with pymupdf.open(str(out_pdf)) as check_pdf:
        assert len(check_pdf) == 3

    # Export individual JPGs via UI handler
    out_dir = tmp_path / "ui_jpgs"
    out_dir.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **kw: str(out_dir)))
    page._export_pdf_pages_as_jpegs()
    assert len(list(out_dir.glob("*.jpg"))) == 3

    # Red-ink workflow never forces OCR or touches active_state.trajectories/generated_gcode
    assert container.active_state.trajectories is None
    assert container.active_state.generated_gcode is None
