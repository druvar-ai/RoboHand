"""Regression & stress tests for Text Editor -> Next sync and split empty-space compaction."""

from __future__ import annotations

import time
import pytest

from core.diagram.diagram_models import BBox, DrawingDocument, DrawingPage, DrawingTextBlock
from core.document.editor_session import undo_edit
from core.document.layout_compactor import (
    compact_current_page_empty_space,
    compute_compacted_document,
    detect_empty_space_regions,
)
from core.geometry.strokes import DocumentTrajectories, Point2D, VectorStroke
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from ui.dialogs.empty_space_dialog import EmptySpaceRemovalDialog
from ui.windows.main_window import MainWindow


def _make_light_doc(num_pages: int, lines_per_page: int) -> DrawingDocument:
    """Fast synthetic multi-page document for 20/50/100-page compaction stress tests."""
    pages: list[DrawingPage] = []
    for p in range(num_pages):
        tbs = []
        for ln in range(lines_per_page):
            y0 = 20.0 + ln * 24.0  # intentionally includes removable vertical gaps
            if y0 + 8.0 > 194.0:
                break
            s = VectorStroke(
                points=[Point2D(x=14.0, y=y0 + 4.0), Point2D(x=74.0, y=y0 + 4.0)],
                is_pen_down=True,
            )
            tbs.append(
                DrawingTextBlock(
                    id=f"p{p+1}_l{ln+1}",
                    text=f"P{p+1} L{ln+1}",
                    bbox_mm=BBox(x0=14.0, y0=y0, x1=74.0, y1=y0 + 8.0),
                    anchor_x_mm=14.0,
                    anchor_y_mm=y0,
                    strokes=[s],
                )
            )
        pg = DrawingPage(
            page_index=p,
            width_mm=148.0,
            height_mm=210.0,
            margin_left_mm=12.0,
            margin_top_mm=14.0,
            margin_right_mm=12.0,
            margin_bottom_mm=14.0,
            text_blocks=tbs,
        )
        pg.sync_flat_strokes()
        pages.append(pg)
    return DrawingDocument(pages=pages)


def test_delete_text_and_immediately_click_next_while_debounce_pending(qtbot, container) -> None:
    st = container.active_state
    pc = PageConfig(preset="A5", is_confirmed=True)
    cfg = SynthesisConfig.from_page_config(pc)
    traj = container.synthesizer.synthesize("Question 1\nQuestion 2\nQuestion 3", config=cfg)
    doc = DrawingDocument.from_document_trajectories(traj)
    st.page_config = pc
    st.synthesis_config = cfg
    st.document_text = "Question 1\nQuestion 2\nQuestion 3"
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()

    win = MainWindow(container)
    qtbot.addWidget(win)
    win.navigate_to("text_editor")
    te = win._pages["text_editor"]
    assert te.text_edit.toPlainText() == "Question 1\nQuestion 2\nQuestion 3"

    # Delete line 2 and IMMEDIATELY click Next before 220ms debounce timer fires
    te.text_edit.setPlainText("Question 1\nQuestion 3")
    assert te._pending_sync is True
    te._proceed_to_page_config()

    # Must have flushed synchronously before navigating!
    assert te._pending_sync is False
    assert [tb.text for tb in st.drawing_document.pages[0].text_blocks] == ["Question 1", "Question 3"]
    assert st.document_text == "Question 1\nQuestion 3"
    assert int(getattr(st, "_text_revision", 0)) >= 1
    win.close()


def test_current_page_compaction_only_affects_selected_page_and_undoes(qtbot, container) -> None:
    st = container.active_state
    doc = _make_light_doc(num_pages=3, lines_per_page=4)
    # Record exact Y positions of pages 0 and 2 (must stay untouched!)
    p0_y_before = [tb.bbox_mm.y0 for tb in doc.pages[0].text_blocks]
    p2_y_before = [tb.bbox_mm.y0 for tb in doc.pages[2].text_blocks]
    # Shift page 1 blocks downward so page 1 has removable top/internal empty space
    doc.pages[1].text_blocks = [tb.translated(0.0, 20.0) for tb in doc.pages[1].text_blocks]
    doc.pages[1].sync_flat_strokes()
    p1_y_before = [tb.bbox_mm.y0 for tb in doc.pages[1].text_blocks]

    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    st.selected_page_index = 1
    st.editor_undo_stack.clear()

    # Dialog preview works cleanly in current_page scope
    dlg = EmptySpaceRemovalDialog(doc, scope="current_page", target_page_index=1)
    qtbot.addWidget(dlg)
    assert dlg.btn_apply.isEnabled()
    dlg.close()

    res = compact_current_page_empty_space(st, page_index=1)
    assert res.ok
    assert [tb.bbox_mm.y0 for tb in st.drawing_document.pages[0].text_blocks] == p0_y_before
    assert [tb.bbox_mm.y0 for tb in st.drawing_document.pages[2].text_blocks] == p2_y_before
    assert [tb.bbox_mm.y0 for tb in st.drawing_document.pages[1].text_blocks][0] < p1_y_before[0]

    # Single undo restores page 1 exact original geometry
    assert undo_edit(st).ok
    assert [tb.bbox_mm.y0 for tb in st.drawing_document.pages[1].text_blocks] == p1_y_before


@pytest.mark.parametrize("num_pages,lines_per_page", [(20, 3), (50, 5), (100, 5)])
def test_compaction_stress_20_50_100_pages(num_pages: int, lines_per_page: int) -> None:
    doc = _make_light_doc(num_pages, lines_per_page)
    orig_count = sum(len(pg.text_blocks) for pg in doc.pages)

    t0 = time.perf_counter()
    regs = detect_empty_space_regions(doc)
    ok, changed, msg, new_doc, moved, removed = compute_compacted_document(doc, all_regions=regs)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert ok and changed and new_doc is not None
    assert sum(len(pg.text_blocks) for pg in new_doc.pages) == orig_count
    assert removed > 0
    assert len(new_doc.pages) < num_pages
    assert elapsed_ms < 5000.0, f"{num_pages}p took {elapsed_ms:.1f} ms"
