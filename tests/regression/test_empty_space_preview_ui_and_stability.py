"""Regression & stress tests for visible page controls, empty-space detection/preview, and stability."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt

from core.diagram.diagram_models import DrawingDocument, DrawingPage
from core.document.editor_session import _snapshot_state, delete_page, move_text_blocks, undo_edit
from core.document.layout_compactor import compute_compacted_document, detect_empty_space_regions
from core.geometry.strokes import DocumentTrajectories
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from ui.dialogs.empty_space_dialog import EmptySpaceRemovalDialog
from ui.windows.full_page_preview_window import FullPagePreviewWindow
from ui.windows.main_window import MainWindow
from ui.workers import BackgroundWorker, safe_emit


def _make_doc(container, num_pages: int = 3, blank_middle: bool = True) -> DrawingDocument:
    pc = PageConfig(preset="A5", is_confirmed=True)
    cfg = SynthesisConfig.from_page_config(pc)
    pages: list[DrawingPage] = []
    for i in range(num_pages):
        if blank_middle and i == 1:
            pages.append(
                DrawingPage(
                    page_index=i,
                    width_mm=148.0,
                    height_mm=210.0,
                    margin_left_mm=12.0,
                    margin_top_mm=14.0,
                    margin_right_mm=12.0,
                    margin_bottom_mm=14.0,
                )
            )
            continue
        t = container.synthesizer.synthesize(f"Page {i+1} Q1\nPage {i+1} A1", config=cfg)
        tpg = t.pages[0].model_copy(deep=True, update={"page_index": i})
        tmp = DrawingDocument.from_document_trajectories(
            DocumentTrajectories(pages=[tpg], seed=3 + i, profile_name="es")
        )
        pg = tmp.pages[0]
        for bi, tb in enumerate(pg.text_blocks):
            tb.id = f"p{i+1}_b{bi+1}"
        pg.sync_flat_strokes()
        pages.append(pg)
    return DrawingDocument(pages=pages)


def test_delete_current_page_and_remove_empty_space_always_visible(qtbot, container) -> None:
    st = container.active_state
    doc = _make_doc(container, num_pages=3, blank_middle=True)
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()

    win = MainWindow(container)
    qtbot.addWidget(win)
    win.resize(1100, 720)
    win.show()
    win.navigate_to("handwriting_preview")
    page = win._pages["handwriting_preview"]
    # Collapse Doc Info section to prove buttons remain visible outside collapsible sections
    page.doc_info_section.set_expanded(False)
    qtbot.wait(20)

    assert page.btn_delete_page.text() == "Delete Current Page"
    assert page.btn_remove_empty_page.text() == "Remove Empty Space – Current Page"
    assert page.btn_remove_empty_space.text() == "Remove Empty Space – Entire Document"
    assert page.btn_delete_page.isVisible()
    assert page.btn_remove_empty_page.isVisible()
    assert page.btn_remove_empty_space.isVisible()

    # Verify buttons are also visible on FullPagePreviewWindow toolbar
    fw = FullPagePreviewWindow(container)
    qtbot.addWidget(fw)
    fw.show()
    qtbot.wait(20)
    assert fw.btn_delete_current_page.isVisible()
    assert fw.btn_remove_empty_page.isVisible()
    assert fw.btn_remove_empty_space.isVisible()
    fw.close()
    win.close()


def test_empty_space_detection_preview_dialog_and_selective_cleanup(qtbot, container) -> None:
    doc = _make_doc(container, num_pages=3, blank_middle=True)
    # Add an artificial large internal gap on page 3 by shifting block 2 downward by 30mm
    p3 = doc.pages[2]
    p3.text_blocks[1] = p3.text_blocks[1].translated(0.0, 30.0)
    p3.sync_flat_strokes()

    regs = detect_empty_space_regions(doc)
    kinds = {r.kind for r in regs}
    assert "empty_page" in kinds
    assert "internal_gap" in kinds
    assert "trailing_space" in kinds

    # Non-destructive dialog preview
    dlg = EmptySpaceRemovalDialog(doc)
    qtbot.addWidget(dlg)
    assert len(dlg.selected_region_ids()) == len(regs)
    assert dlg.btn_apply.isEnabled()

    # Select None disables Apply safely
    dlg._set_all_checks(False)
    assert dlg.selected_region_ids() == set()
    assert not dlg.btn_apply.isEnabled()

    # Selective empty-page-only removal leaves populated pages unreflowed
    empty_only = {r.region_id for r in regs if r.kind == "empty_page"}
    ok, changed, msg, new_doc, moved, removed = compute_compacted_document(
        doc,
        selected_region_ids=empty_only,
    )
    assert ok and changed and new_doc is not None
    assert removed == 1 and moved == 0
    assert len(new_doc.pages) == 2
    assert len(doc.pages) == 3  # Original untouched
    dlg.close()


def test_background_worker_safe_emit_ignores_deleted_signal() -> None:
    class _DeadSignal:
        def emit(self, *args):
            raise RuntimeError("Signal source has been deleted")

    assert safe_emit(_DeadSignal(), 123) is False
    w = BackgroundWorker(lambda: 42)
    w.cancel()
    assert w.is_cancelled
    w.run()  # Should return immediately without emitting or raising


def test_undo_snapshot_excludes_duplicate_flat_strokes_and_20_page_stress(container) -> None:
    st = container.active_state
    doc = _make_doc(container, num_pages=20, blank_middle=False)
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    st.selected_page_index = 0
    st.editor_undo_stack.clear()

    snap = _snapshot_state(st)
    assert snap is not None
    for pg_dump in snap["drawing_document"]["pages"]:
        assert "handwriting_strokes" not in pg_dump
        assert "diagram_strokes" not in pg_dump

    t0 = time.perf_counter()
    # Repeated empty-space detection, cluster move, page delete, undo on 20-page doc
    regs = detect_empty_space_regions(st.drawing_document)
    assert len(regs) >= 1
    assert move_text_blocks(st, 0, ["p1_b1", "p1_b2"], 1.5, 1.5).ok
    assert delete_page(st, 10).ok
    assert len(st.drawing_document.pages) == 19
    assert undo_edit(st).ok
    assert len(st.drawing_document.pages) == 20
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 15000.0
