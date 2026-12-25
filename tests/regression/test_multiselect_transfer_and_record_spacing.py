"""Regression tests for Ctrl+Click multi-selection batch page transfer and Record Book 7.5 mm ruled spacing."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent

from app.container import ServiceContainer
from core.diagram.diagram_models import DrawingDocument
from core.document.editor_session import (
    move_text_blocks_between_pages,
    redo_edit,
    undo_edit,
)
from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import DocumentTrajectories
from core.handwriting.page_config import RULE_SPACING_PRESETS_MM, PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile
from core.simulation.simulator import extract_gcode_strokes_in_page_coords
from ui.pages.handwriting_preview_page import HandwritingPreviewPage
from ui.pages.page_configuration_page import PageConfigurationPage


def _build_two_page_text_doc(container: ServiceContainer) -> None:
    pc = PageConfig(preset="A5", is_confirmed=True)
    p1_traj = container.synthesizer.synthesize(
        "Alpha line one\nBeta line two\nGamma line three\nDelta line four",
        config=SynthesisConfig.from_page_config(pc),
    )
    p2_traj = container.synthesizer.synthesize(
        "Keep on page two",
        config=SynthesisConfig.from_page_config(pc),
    )
    p2_pg = p2_traj.pages[0].model_copy(deep=True, update={"page_index": 1})
    traj = DocumentTrajectories(pages=[p1_traj.pages[0], p2_pg], seed=42, profile_name=p1_traj.profile_name)
    doc = DrawingDocument.from_document_trajectories(traj)
    # Give every block unique ID across pages
    for pi, pg in enumerate(doc.pages):
        for bi, tb in enumerate(pg.text_blocks):
            tb.id = f"p{pi}_tb{bi}"
        pg.sync_flat_strokes()
    st = container.active_state
    st.page_config = pc
    st.document_text = "\f".join(p.text_content for p in doc.pages)
    st.trajectories = traj
    st.drawing_document = doc
    st.active_machine = MachineProfile(name="MultiSelect Test")
    st.editor_undo_stack.clear()
    st.editor_redo_stack.clear()


@pytest.mark.regression
def test_ctrl_click_multiselect_and_deselect_in_preview_widget(
    qtbot, container: ServiceContainer
) -> None:
    _build_two_page_text_doc(container)
    page_w = HandwritingPreviewPage(container)
    qtbot.addWidget(page_w)
    page_w.on_activated()

    canvas = page_w.preview_widget
    canvas.resize(700, 900)
    canvas.show()
    qtbot.wait(20)

    pg0 = container.active_state.drawing_document.pages[0]
    assert len(pg0.text_blocks) >= 4
    ox, oy, scale = canvas._paper_transform()

    def _click_block(tb, mods):
        cx = ox + (tb.bbox_mm.x0 + tb.bbox_mm.x1) * 0.5 * scale
        cy = oy + (tb.bbox_mm.y0 + tb.bbox_mm.y1) * 0.5 * scale
        pt = QPointF(cx, cy)
        ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress, pt, pt, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, mods
        )
        canvas.mousePressEvent(ev)
        rel = QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease, pt, pt, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, mods
        )
        canvas.mouseReleaseEvent(rel)

    # Normal click selects exactly 1
    _click_block(pg0.text_blocks[0], Qt.KeyboardModifier.NoModifier)
    assert len(canvas.selected_items()) == 1

    # Ctrl+Click adds 2nd and 3rd blocks
    _click_block(pg0.text_blocks[1], Qt.KeyboardModifier.ControlModifier)
    _click_block(pg0.text_blocks[2], Qt.KeyboardModifier.ControlModifier)
    sel_ids = {eid for kind, eid in canvas.selected_items() if kind == "text"}
    assert sel_ids == {pg0.text_blocks[0].id, pg0.text_blocks[1].id, pg0.text_blocks[2].id}

    # Ctrl+Click deselects the 2nd block
    _click_block(pg0.text_blocks[1], Qt.KeyboardModifier.ControlModifier)
    sel_ids = {eid for kind, eid in canvas.selected_items() if kind == "text"}
    assert sel_ids == {pg0.text_blocks[0].id, pg0.text_blocks[2].id}

    # Normal click collapses back to single selection
    _click_block(pg0.text_blocks[3], Qt.KeyboardModifier.NoModifier)
    assert canvas.selected_items() == [("text", pg0.text_blocks[3].id)]


@pytest.mark.regression
def test_batch_move_multiple_text_blocks_next_prev_bounds_and_undo_redo(
    container: ServiceContainer,
) -> None:
    _build_two_page_text_doc(container)
    st = container.active_state
    doc = st.drawing_document
    assert doc is not None and len(doc.pages) == 2

    b0, b1, b2, b3 = doc.pages[0].text_blocks[:4]
    rel_dy_01 = b1.bbox_mm.y0 - b0.bbox_mm.y0
    rel_dy_02 = b2.bbox_mm.y0 - b0.bbox_mm.y0
    orig_texts = [b0.text, b1.text, b2.text]
    orig_ids = [b0.id, b1.id, b2.id]
    orig_stroke_counts = [len(b0.strokes), len(b1.strokes), len(b2.strokes)]

    # Boundary checks: cannot move before Page 1 or beyond last page when create_if_missing=False
    bad_prev = move_text_blocks_between_pages(st, 0, -1, orig_ids, create_if_missing=False)
    assert not bad_prev.ok
    bad_next = move_text_blocks_between_pages(st, 1, 2, [doc.pages[1].text_blocks[0].id], create_if_missing=False)
    assert not bad_next.ok

    # Batch move 3 lines from Page 1 -> Page 2 in ONE transaction
    res = move_text_blocks_between_pages(
        st, 0, 1, orig_ids, create_if_missing=False, machine=st.active_machine
    )
    assert res.ok
    assert len(st.editor_undo_stack) == 1

    # Unrelated line b3 stays untouched on Page 1
    assert [tb.id for tb in doc.pages[0].text_blocks] == [b3.id]
    assert doc.pages[0].text_blocks[0].text == b3.text

    # All 3 moved blocks arrive on Page 2 preserving IDs, text, stroke counts, and relative spacing
    moved = [tb for tb in doc.pages[1].text_blocks if tb.id in set(orig_ids)]
    assert [tb.id for tb in moved] == orig_ids
    assert [tb.text for tb in moved] == orig_texts
    assert [len(tb.strokes) for tb in moved] == orig_stroke_counts
    assert (moved[1].bbox_mm.y0 - moved[0].bbox_mm.y0) == pytest.approx(rel_dy_01, abs=0.05)
    assert (moved[2].bbox_mm.y0 - moved[0].bbox_mm.y0) == pytest.approx(rel_dy_02, abs=0.05)
    # Existing Page 2 block preserved
    assert any("Keep on page two" in tb.text for tb in doc.pages[1].text_blocks)

    # Single atomic Undo restores all 3 blocks to Page 1
    assert undo_edit(st).ok
    assert [tb.id for tb in doc.pages[0].text_blocks[:3]] == orig_ids
    assert [tb.text for tb in doc.pages[1].text_blocks] == ["Keep on page two"]

    # Single atomic Redo reapplies batch move
    assert redo_edit(st).ok
    assert [tb.id for tb in doc.pages[0].text_blocks] == [b3.id]
    assert len([tb for tb in doc.pages[1].text_blocks if tb.id in set(orig_ids)]) == 3

    # Move the same 3 blocks back to Page 1 (previous page) in ONE transaction
    res_back = move_text_blocks_between_pages(
        st, 1, 0, orig_ids, create_if_missing=False, machine=st.active_machine
    )
    assert res_back.ok
    assert len([tb for tb in doc.pages[0].text_blocks if tb.id in set(orig_ids)]) == 3
    assert len([tb for tb in doc.pages[1].text_blocks if tb.id in set(orig_ids)]) == 0


@pytest.mark.regression
def test_record_book_preset_uses_7_5mm_spacing_and_other_presets_unchanged(
    qtbot, container: ServiceContainer
) -> None:
    assert "7.5 mm (Record Book)" in RULE_SPACING_PRESETS_MM
    assert RULE_SPACING_PRESETS_MM["7.5 mm (Record Book)"] == pytest.approx(7.5)

    # Record Notebook defaults to 7.5 mm
    rec_cfg = PageConfig(preset="Record Notebook", paper_type="ruled", is_confirmed=True)
    assert rec_cfg.rule_spacing_mm == pytest.approx(7.5)
    baselines = rec_cfg.ruled_baseline_positions()
    assert len(baselines) >= 5
    for a, b in zip(baselines, baselines[1:]):
        assert (b - a) == pytest.approx(7.5, abs=1e-3)

    # Other presets keep existing 8.0 mm default untouched
    for other in ("A4", "A5", "Assignment Notebook", "Compact Notebook (170x300)"):
        other_cfg = PageConfig(preset=other, paper_type="ruled", is_confirmed=True)  # type: ignore[arg-type]
        assert other_cfg.rule_spacing_mm == pytest.approx(8.0)

    # UI PageConfigurationPage switches spacing to 7.5 mm when selecting Record Notebook
    p_page = PageConfigurationPage(container)
    qtbot.addWidget(p_page)
    p_page.rb_ruled.setChecked(True)
    p_page.preset_combo.setCurrentText("A5")
    assert p_page.rule_spacing_spin.value() == pytest.approx(8.0)
    p_page.preset_combo.setCurrentText("Record Notebook")
    assert p_page.rule_spacing_spin.value() == pytest.approx(7.5)
    assert p_page.rule_preset_combo.currentText() == "7.5 mm (Record Book)"
    built = p_page.build_page_config()
    assert built.rule_spacing_mm == pytest.approx(7.5)

    # Synthesis + G-code parity preserve 7.5 mm ruled baselines
    s_cfg = SynthesisConfig.from_page_config(rec_cfg)
    assert s_cfg.rule_spacing_mm == pytest.approx(7.5)
    traj = container.synthesizer.synthesize(
        "Line one\nLine two\nLine three",
        config=s_cfg,
    )
    pg = traj.pages[0]
    assert (pg.ruled_baselines_mm[1] - pg.ruled_baselines_mm[0]) == pytest.approx(7.5, abs=1e-3)

    machine = MachineProfile(
        name="Record Parity",
        usable_min_x_mm=10.0,
        usable_min_y_mm=0.0,
        usable_max_x_mm=210.0,
        usable_max_y_mm=220.0,
        origin_x_mm=75.0,
        origin_y_mm=5.0,
        pen_offset_x_mm=65.0,
        pen_offset_y_mm=0.0,
        pen_offset_z_mm=-10.0,
    )
    gen = GCodeGenerator().generate(traj, machine, GCodeGenerationConfig())
    assert gen.validation_report.is_valid
    extracted = extract_gcode_strokes_in_page_coords(
        gen.combined_gcode,
        machine,
        page_width_mm=pg.width_mm,
        page_height_mm=pg.height_mm,
        orientation="portrait",
    )
    orig_first = [s for s in pg.strokes if len(s.points) >= 2][0]
    assert extracted[0][0].y == pytest.approx(orig_first.points[0].y, abs=0.05)
