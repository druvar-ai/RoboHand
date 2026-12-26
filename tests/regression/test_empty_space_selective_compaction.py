"""Regression tests for selective Remove Empty Space compaction, preview parity, and cache invalidation."""

from __future__ import annotations

from PySide6.QtCore import Qt

from core.diagram.diagram_models import DrawingDocument, DrawingPage, DrawingTextBlock, compute_strokes_bbox
from core.document.editor_session import redo_edit, undo_edit
from core.document.layout_compactor import (
    compact_current_page_empty_space,
    compact_document_empty_space,
    detect_empty_space_regions,
)
from core.geometry.strokes import Point2D, VectorStroke
from ui.dialogs.empty_space_dialog import EmptySpaceRemovalDialog
from ui.widgets.page_thumbnail_panel import CompactPageThumbnailWidget


def _tb(bid: str, text: str, y0: float, y1: float) -> DrawingTextBlock:
    s = VectorStroke(points=[Point2D(x=15.0, y=y0), Point2D(x=65.0, y=y1)], is_pen_down=True)
    return DrawingTextBlock(id=bid, text=text, bbox_mm=compute_strokes_bbox([s]), strokes=[s])


def _page(idx: int, blocks: list[DrawingTextBlock]) -> DrawingPage:
    pg = DrawingPage(
        page_index=idx,
        width_mm=148.0,
        height_mm=210.0,
        margin_left_mm=12.0,
        margin_top_mm=14.0,
        margin_right_mm=12.0,
        margin_bottom_mm=14.0,
        text_blocks=blocks,
    )
    pg.sync_flat_strokes()
    return pg


def test_current_page_selective_gap_collapses_only_checked_gap(container) -> None:
    """Checking gap_1 and unchecking gap_2 compacts ONLY gap_1 and preserves gap_2 exactly."""
    p0 = _page(
        0,
        [
            _tb("b1", "Block 1", 14.0, 22.0),
            _tb("b2", "Block 2", 62.0, 70.0),   # gap_1 = 40.0 mm
            _tb("b3", "Block 3", 110.0, 118.0),  # gap_2 = 40.0 mm
        ],
    )
    p1 = _page(1, [_tb("p1_b1", "Other Page Block", 50.0, 58.0)])
    doc = DrawingDocument(pages=[p0, p1])
    regs = detect_empty_space_regions(doc)
    p0_gaps = [r for r in regs if r.page_index == 0 and r.kind == "internal_gap"]
    assert len(p0_gaps) == 2

    st = container.active_state
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    st.selected_page_index = 0
    st.editor_undo_stack.clear()

    orig_p1_y = st.drawing_document.pages[1].text_blocks[0].bbox_mm.y0
    orig_gap2 = 110.0 - 70.0

    # Collapse ONLY gap_1
    res = compact_current_page_empty_space(st, page_index=0, selected_region_ids={p0_gaps[0].region_id})
    assert res.ok and "Empty space removed" in res.message

    b1, b2, b3 = st.drawing_document.pages[0].text_blocks
    new_gap1 = b2.bbox_mm.y0 - b1.bbox_mm.y1
    new_gap2 = b3.bbox_mm.y0 - b2.bbox_mm.y1
    assert new_gap1 < 5.0, f"gap_1 should be collapsed, got {new_gap1}"
    assert abs(new_gap2 - orig_gap2) < 0.2, f"gap_2 should be preserved at {orig_gap2}, got {new_gap2}"
    # Page 2 completely untouched
    assert abs(st.drawing_document.pages[1].text_blocks[0].bbox_mm.y0 - orig_p1_y) < 1e-4

    # Exact undo / redo stability
    assert undo_edit(st).ok
    assert abs(st.drawing_document.pages[0].text_blocks[1].bbox_mm.y0 - 62.0) < 1e-4
    assert abs(st.drawing_document.pages[0].text_blocks[2].bbox_mm.y0 - 110.0) < 1e-4
    assert redo_edit(st).ok
    assert st.drawing_document.pages[0].text_blocks[1].bbox_mm.y0 < 30.0


def test_document_selective_internal_gap_does_not_reflow_other_pages(container) -> None:
    """Selecting only an internal gap in Entire Document scope compacts only that page."""
    p0 = _page(0, [_tb("p0_a", "A", 14.0, 22.0), _tb("p0_b", "B", 62.0, 70.0)])
    p1 = _page(1, [_tb("p1_a", "C", 50.0, 58.0)])
    doc = DrawingDocument(pages=[p0, p1])
    regs = detect_empty_space_regions(doc)
    g0 = next(r for r in regs if r.page_index == 0 and r.kind == "internal_gap")

    st = container.active_state
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    st.selected_page_index = 0
    st.editor_undo_stack.clear()

    res = compact_document_empty_space(st, selected_region_ids={g0.region_id})
    assert res.ok and "Empty space removed" in res.message
    assert len(st.drawing_document.pages) == 2  # NO cross-page reflow
    assert st.drawing_document.pages[0].text_blocks[1].bbox_mm.y0 < 30.0
    assert abs(st.drawing_document.pages[1].text_blocks[0].bbox_mm.y0 - 50.0) < 1e-4


def test_current_page_trailing_space_only_is_honest_in_dialog(qtbot) -> None:
    """A page with only trailing blank space must NOT show a checked box with disabled Apply."""
    p0 = _page(0, [_tb("b1", "Only top line", 14.0, 22.0)])
    doc = DrawingDocument(pages=[p0])
    dlg = EmptySpaceRemovalDialog(doc, scope="current_page", target_page_index=0)
    qtbot.addWidget(dlg)

    assert dlg.region_list.count() == 1
    it = dlg.region_list.item(0)
    assert it.checkState() == Qt.CheckState.Unchecked
    assert not (it.flags() & Qt.ItemFlag.ItemIsEnabled)
    assert not dlg.btn_apply.isEnabled()
    dlg.close()


def test_thumbnail_cache_invalidates_on_pure_vertical_translation(qtbot) -> None:
    """Pure vertical shift with same stroke count must invalidate CompactPageThumbnailWidget cache."""
    w = CompactPageThumbnailWidget()
    qtbot.addWidget(w)

    p_before = _page(0, [_tb("b1", "Moved", 80.0, 88.0)])
    t_before = DrawingDocument(pages=[p_before]).to_document_trajectories().pages[0]
    w.set_page_data(drawing_page=p_before, page_traj=t_before, page_index=0, page_count=1)
    rev1 = w._rev

    p_after = _page(0, [_tb("b1", "Moved", 14.0, 22.0)])
    t_after = DrawingDocument(pages=[p_after]).to_document_trajectories().pages[0]
    w.set_page_data(drawing_page=p_after, page_traj=t_after, page_index=0, page_count=1)
    assert w._rev > rev1
