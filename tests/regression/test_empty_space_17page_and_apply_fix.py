"""Regression tests for 17-page stroke-aware detection, Select All/None -> Apply state, and crash safety."""

from __future__ import annotations

from PySide6.QtCore import Qt

from core.diagram.diagram_models import BBox, DrawingDocument, DrawingPage, DrawingTextBlock, compute_strokes_bbox
from core.document.editor_session import redo_edit, undo_edit
from core.document.layout_compactor import (
    analyze_empty_space_diagnostics,
    compact_document_empty_space,
    detect_empty_space_regions,
)
from core.geometry.strokes import Point2D, VectorStroke
from ui.dialogs.empty_space_dialog import EmptySpaceRemovalDialog


def _line_stroke(y0: float, y1: float, x0: float = 15.0, x1: float = 65.0) -> VectorStroke:
    return VectorStroke(points=[Point2D(x=x0, y=y0), Point2D(x=x1, y=y1)], is_pen_down=True)


def _tb(bid: str, text: str, strokes: list[VectorStroke]) -> DrawingTextBlock:
    return DrawingTextBlock(id=bid, text=text, bbox_mm=compute_strokes_bbox(strokes), strokes=strokes)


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


def test_detects_internal_gap_inside_single_tall_multiline_text_block() -> None:
    """Block-only detection misses gaps inside tall multi-line DrawingTextBlocks; stroke-band detection catches them."""
    s1 = _line_stroke(14.0, 22.0)
    s2 = _line_stroke(24.0, 32.0)
    # 45 mm blank gap inside the SAME DrawingTextBlock!
    s3 = _line_stroke(77.0, 85.0)
    tall_block = _tb("tall_1", "Line 1\nLine 2\n\n\n\nLine 3", [s1, s2, s3])
    assert tall_block.bbox_mm.height == 71.0
    doc = DrawingDocument(pages=[_page(0, [tall_block])])

    regs = detect_empty_space_regions(doc)
    gaps = [r for r in regs if r.kind == "internal_gap"]
    assert len(gaps) == 1
    assert abs(gaps[0].height_mm - 45.0) < 0.2

    diags = analyze_empty_space_diagnostics(doc)
    assert len(diags) == 1
    assert diags[0].eligible is True
    assert diags[0].line_group_count == 3
    assert any(abs(g - 45.0) < 0.2 for g in diags[0].qualifying_gaps_mm)


def test_17_page_document_select_all_select_none_and_apply_state(qtbot, container) -> None:
    """17-page doc with varied whitespace evaluates all 17 pages, Select All enables Apply, Select None disables."""
    pages: list[DrawingPage] = []
    for i in range(17):
        if i in {3, 11}:
            # Completely empty pages
            pages.append(_page(i, []))
        elif i % 3 == 0:
            # Tall block spanning page with internal 40 mm gap
            pages.append(_page(i, [_tb(f"p{i}_tall", f"P{i} top\n\nP{i} bot", [_line_stroke(14.0, 22.0), _line_stroke(62.0, 70.0)])]))
        else:
            # Regular sparse content with trailing space
            pages.append(_page(i, [_tb(f"p{i}_a", f"P{i} line 1", [_line_stroke(14.0, 22.0)]), _tb(f"p{i}_b", f"P{i} line 2", [_line_stroke(50.0, 58.0)])]))
    doc = DrawingDocument(pages=pages)
    diags = analyze_empty_space_diagnostics(doc)
    assert len(diags) == 17
    assert sum(1 for d in diags if d.eligible) == 17

    dlg = EmptySpaceRemovalDialog(doc, scope="document")
    qtbot.addWidget(dlg)
    assert dlg.region_list.count() >= 17
    assert dlg.btn_apply.isEnabled() is True

    # Repeated Select None / Select All toggling
    for _ in range(3):
        dlg.btn_sel_none.click()
        assert len(dlg.selected_region_ids()) == 0
        assert dlg.btn_apply.isEnabled() is False
        assert "No regions selected" in dlg.summary_lbl.text()

        dlg.btn_sel_all.click()
        assert len(dlg.selected_region_ids()) == dlg.region_list.count()
        assert dlg.btn_apply.isEnabled() is True

    # Deselect all, then check just one eligible item -> Apply enables
    dlg.btn_sel_none.click()
    assert dlg.btn_apply.isEnabled() is False
    dlg.region_list.item(0).setCheckState(Qt.CheckState.Checked)
    assert dlg.btn_apply.isEnabled() is True
    dlg.region_list.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert dlg.btn_apply.isEnabled() is False

    # Select All and actually commit cleanup to container state
    dlg.btn_sel_all.click()
    selected = dlg.selected_region_ids()
    dlg.close()

    st = container.active_state
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    st.selected_page_index = 0
    st.editor_undo_stack.clear()
    orig_blocks = sum(len(pg.text_blocks) for pg in doc.pages)

    res = compact_document_empty_space(st, selected_region_ids=selected)
    assert res.ok and "Empty space removed" in res.message
    assert len(st.drawing_document.pages) < 17
    assert sum(len(pg.text_blocks) for pg in st.drawing_document.pages) == orig_blocks

    # Exact undo/redo
    assert undo_edit(st).ok
    assert len(st.drawing_document.pages) == 17
    assert redo_edit(st).ok
    assert len(st.drawing_document.pages) < 17


def test_diagnostics_handle_empty_and_single_line_and_empty_strokes_gracefully() -> None:
    """Empty pages, single-line pages, and empty-stroke blocks must never crash."""
    empty_pg = _page(0, [])
    single_pg = _page(1, [_tb("s1", "Only one line", [_line_stroke(14.0, 22.0)])])
    empty_tb = DrawingTextBlock(id="empty_s", text="no strokes", bbox_mm=BBox(x0=15.0, y0=14.0, x1=25.0, y1=32.0), strokes=[])
    empty_stroke_pg = _page(2, [empty_tb])

    doc = DrawingDocument(pages=[empty_pg, single_pg, empty_stroke_pg])
    diags = analyze_empty_space_diagnostics(doc)
    assert len(diags) == 3
    regs = detect_empty_space_regions(doc)
    assert len(regs) >= 2
