"""Regression tests for cluster movement (arrow keys & drag), Delete Page, and intelligent Remove Empty Space."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent

from core.diagram.diagram_models import DrawingDocument, DrawingPage, ReservedBlankRegion
from core.document.editor_session import move_text_blocks, redo_edit, undo_edit
from core.document.layout_compactor import compact_document_empty_space, compute_compacted_document
from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import DocumentTrajectories
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile
from ui.windows.main_window import MainWindow


def _build_page_with_lines(container, texts: list[str], page_index: int = 0) -> DrawingPage:
    pc = PageConfig(preset="A5", is_confirmed=True)
    cfg = SynthesisConfig.from_page_config(pc)
    t = container.synthesizer.synthesize("\n".join(texts), config=cfg)
    tpg = t.pages[0].model_copy(deep=True, update={"page_index": page_index})
    doc = DrawingDocument.from_document_trajectories(
        DocumentTrajectories(pages=[tpg], seed=7, profile_name="cluster_test")
    )
    pg = doc.pages[0]
    for i, tb in enumerate(pg.text_blocks):
        tb.id = f"p{page_index+1}_l{i+1}"
    pg.sync_flat_strokes()
    return pg


def test_cluster_arrow_key_movement_moves_all_selected_and_preserves_geometry(qtbot, container) -> None:
    st = container.active_state
    pg = _build_page_with_lines(container, [f"Line {i}" for i in range(1, 7)], page_index=0)
    doc = DrawingDocument(pages=[pg])
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    st.selected_page_index = 0
    st.editor_undo_stack.clear()
    st.editor_redo_stack.clear()

    win = MainWindow(container)
    qtbot.addWidget(win)
    win.navigate_to("handwriting_preview")
    page = win._pages["handwriting_preview"]
    canvas = page.preview_widget
    canvas.set_drawing_page(pg, st.trajectories.pages[0], reset_zoom=True)

    orig_pos = {tb.id: (tb.bbox_mm.x0, tb.bbox_mm.y0) for tb in pg.text_blocks}
    orig_shapes = {
        tb.id: [(p.x - tb.bbox_mm.x0, p.y - tb.bbox_mm.y0) for s in tb.strokes for p in s.points[:3]]
        for tb in pg.text_blocks
    }

    # Select 3 non-contiguous lines (1, 3, 5)
    sel = [("text", "p1_l1"), ("text", "p1_l3"), ("text", "p1_l5")]
    canvas.set_multi_selection(sel)
    page._multi_selected_items = list(sel)
    st.selected_element_kind, st.selected_element_id = "text", "p1_l5"

    # Repeated arrow key presses: Right (+1.5), Right (+1.5), Down (+1.5)
    for key in (Qt.Key.Key_Right, Qt.Key.Key_Right, Qt.Key.Key_Down):
        ev = QKeyEvent(QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)
        canvas.keyPressEvent(ev)

    # All 3 selected lines remain selected after repeated arrow presses
    assert set(page._multi_selected_items) == set(sel)
    assert set(canvas.selected_items()) == set(sel)

    # All 3 moved by the EXACT same delta (+3.0, +1.5), unselected stayed exact
    for tb in st.drawing_document.pages[0].text_blocks:
        ox, oy = orig_pos[tb.id]
        if tb.id in {"p1_l1", "p1_l3", "p1_l5"}:
            assert abs((tb.bbox_mm.x0 - ox) - 3.0) < 1e-2
            assert abs((tb.bbox_mm.y0 - oy) - 1.5) < 1e-2
            # Relative stroke geometry unchanged
            cur_rel = [(p.x - tb.bbox_mm.x0, p.y - tb.bbox_mm.y0) for s in tb.strokes for p in s.points[:3]]
            for (rx0, ry0), (rx1, ry1) in zip(orig_shapes[tb.id], cur_rel):
                assert abs(rx0 - rx1) < 1e-3 and abs(ry0 - ry1) < 1e-3
        else:
            assert abs(tb.bbox_mm.x0 - ox) < 1e-3
            assert abs(tb.bbox_mm.y0 - oy) < 1e-3

    # Test cluster of 5 non-contiguous lines
    sel5 = ["p1_l1", "p1_l2", "p1_l3", "p1_l5", "p1_l6"]
    before5 = {tb.id: (tb.bbox_mm.x0, tb.bbox_mm.y0) for tb in st.drawing_document.pages[0].text_blocks}
    assert move_text_blocks(st, 0, sel5, 2.0, 2.0).ok
    for tb in st.drawing_document.pages[0].text_blocks:
        bx, by = before5[tb.id]
        if tb.id in sel5:
            assert abs((tb.bbox_mm.x0 - bx) - 2.0) < 1e-2
            assert abs((tb.bbox_mm.y0 - by) - 2.0) < 1e-2
        else:
            assert abs(tb.bbox_mm.x0 - bx) < 1e-3 and abs(tb.bbox_mm.y0 - by) < 1e-3

    # Undo reverses entire 5-line cluster move in one step
    assert undo_edit(st).ok
    for tb in st.drawing_document.pages[0].text_blocks:
        bx, by = before5[tb.id]
        assert abs(tb.bbox_mm.x0 - bx) < 1e-3 and abs(tb.bbox_mm.y0 - by) < 1e-3
    assert redo_edit(st).ok
    win.close()


def test_cluster_boundary_clamp_keeps_group_intact(container) -> None:
    st = container.active_state
    pg = _build_page_with_lines(container, ["Alpha", "Beta", "Gamma"], page_index=0)
    doc = DrawingDocument(pages=[pg])
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    orig_gap = pg.text_blocks[2].bbox_mm.y0 - pg.text_blocks[0].bbox_mm.y0

    res = move_text_blocks(st, 0, ["p1_l1", "p1_l3"], -500.0, -500.0)
    # Either already at boundary or shifted by identical delta keeping relative gap exact
    if res.ok:
        new_gap = st.drawing_document.pages[0].text_blocks[2].bbox_mm.y0 - st.drawing_document.pages[0].text_blocks[0].bbox_mm.y0
        assert abs(new_gap - orig_gap) < 1e-2


def test_remove_empty_space_compacts_blank_and_sparse_pages_safely(qtbot, container) -> None:
    st = container.active_state
    p1 = _build_page_with_lines(container, ["Question 1", "Answer 1"], page_index=0)
    # Empty middle page
    p2_blank = DrawingPage(
        page_index=1,
        width_mm=p1.width_mm,
        height_mm=p1.height_mm,
        margin_left_mm=p1.margin_left_mm,
        margin_top_mm=p1.margin_top_mm,
        margin_right_mm=p1.margin_right_mm,
        margin_bottom_mm=p1.margin_bottom_mm,
    )
    p3 = _build_page_with_lines(container, ["Question 2", "Answer 2"], page_index=2)
    doc = DrawingDocument(pages=[p1, p2_blank, p3])
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    st.selected_page_index = 0
    st.editor_undo_stack.clear()

    orig_texts = ["Question 1", "Answer 1", "Question 2", "Answer 2"]
    orig_widths = {tb.id: tb.bbox_mm.width for pg in doc.pages for tb in pg.text_blocks}
    orig_heights = {tb.id: tb.bbox_mm.height for pg in doc.pages for tb in pg.text_blocks}

    win = MainWindow(container)
    qtbot.addWidget(win)
    win.navigate_to("handwriting_preview")
    page = win._pages["handwriting_preview"]
    assert hasattr(page, "btn_remove_empty_space")
    assert hasattr(page, "btn_delete_page")

    res = page.remove_empty_space()
    assert res.ok
    assert "Empty space removed successfully" in res.message
    assert len(st.drawing_document.pages) == 1

    # Strict reading order & exact dimensions preserved
    compacted_blocks = st.drawing_document.pages[0].text_blocks
    assert [tb.text for tb in compacted_blocks] == orig_texts
    for tb in compacted_blocks:
        assert abs(tb.bbox_mm.width - orig_widths[tb.id]) < 1e-3
        assert abs(tb.bbox_mm.height - orig_heights[tb.id]) < 1e-3

    # Running again finds no significant empty space
    res2 = compact_document_empty_space(st)
    assert res2.ok and res2.message == "No significant empty space found."

    # G-code generation still valid after compaction
    machine = MachineProfile.model_validate_json(
        Path("profiles/machines/anycubic_kobra_2_neo.json").read_text(encoding="utf-8")
    )
    gen = GCodeGenerator().generate(st.trajectories, machine, GCodeGenerationConfig())
    assert gen.validation_report.is_valid

    # Single undo restores original 3-page layout completely
    assert undo_edit(st).ok
    assert len(st.drawing_document.pages) == 3
    assert len(st.drawing_document.pages[1].text_blocks) == 0
    win.close()


def test_compaction_refuses_unsafe_reserved_region_document(container) -> None:
    from core.diagram.diagram_models import BBox

    pg = _build_page_with_lines(container, ["Locked layout"], page_index=0)
    pg.reserved_regions.append(
        ReservedBlankRegion(diagram_id="r1", page_index=0, bbox_mm=BBox(x0=20.0, y0=80.0, x1=80.0, y1=120.0))
    )
    doc = DrawingDocument(pages=[pg])
    ok, changed, msg, new_doc, _, _ = compute_compacted_document(doc)
    assert not ok and not changed and new_doc is None
    assert "Layout unchanged" in msg
