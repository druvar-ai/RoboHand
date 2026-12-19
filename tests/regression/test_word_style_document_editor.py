"""Comprehensive regression tests for the Word-style Editable Document Editor (Parts 1-16)."""

from __future__ import annotations

from pathlib import Path

import cv2
import pymupdf
import numpy as np
import pytest
from PySide6.QtCore import Qt

from app.container import ServiceContainer
from core.diagram.diagram_models import BBox
from core.document.editor_session import ensure_drawing_document, move_element_between_pages, redo_edit, undo_edit
from core.document.extractor import DocumentExtractor
from core.document.semantic_document import SemanticDocument, build_semantic_document, export_semantic_file
from core.document.semantic_editor import (
    add_diagram_component,
    apply_block_formatting,
    apply_editor_page_layout,
    crop_or_rotate_image_block,
    delete_page_at_index,
    duplicate_page_at_index,
    edit_diagram_label_inline,
    edit_single_table_cell,
    edit_text_block_with_format,
    find_in_document,
    group_diagram_components,
    insert_blank_table,
    insert_horizontal_separator,
    insert_image_on_page,
    insert_new_text_block,
    insert_page_relative,
    merge_table_cell_range,
    merge_text_blocks,
    modify_table_rows_cols,
    move_image_block,
    reflow_document_pages,
    reorder_page_index,
    replace_all_in_document,
    replace_single_match,
    resize_image_block,
    rotate_diagram_block,
    set_element_page_break,
    split_table_merged_cell,
    split_text_block,
    trace_image_to_vectors,
    update_or_delete_diagram_component,
)
from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import CharacterTemplate, Point2D, VectorStroke
from core.handwriting.page_config import PageConfig
from core.handwriting.profile import HandwritingProfile
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile
from core.printer.paper_surface_calibration import PenNozzleCalibration
from ui.windows.full_page_preview_window import FullPagePreviewWindow


def _calibrated_safe_machine() -> MachineProfile:
    return MachineProfile(
        name="Word Editor Safe Kobra 14mm",
        bed_width_mm=220.0,
        bed_depth_mm=220.0,
        origin_x_mm=5.0,
        origin_y_mm=10.0,
        pen_offset_x_mm=0.0,
        is_calibrated=True,
        paper_surface=PenNozzleCalibration(
            surface_mode="raised_notebook",
            notebook_installed=True,
            notebook_thickness_mm=14.0,
            plate_thickness_mm=2.0,
            spacer_thickness_mm=10.0,
            bare_bed_z_reference_mm=0.0,
            bare_bed_reference_valid=True,
            calibrated_stack_total_mm=26.0,
            measured_paper_surface_z_mm=26.0,
            nozzle_to_pen_z_offset_mm=12.0,
            min_nozzle_clearance_mm=10.0,
            pen_contact_z_mm=38.0,
            pen_up_clearance_mm=5.0,
            pen_up_z_mm=43.0,
            safe_travel_clearance_mm=12.0,
            safe_travel_z_mm=50.0,
            is_calibrated=True,
            calibration_confirmed=True,
            calibrated_at="2026-12-11T12:00:00Z",
        ),
    )


def _learned_sample_profile() -> HandwritingProfile:
    prof = HandwritingProfile(name="Custom User Sample Style")
    # Inject a distinct extracted glyph template for 'e' so we can verify sample template reuse
    prof.templates["e"] = [
        CharacterTemplate(
            character="e",
            advance_width=0.58,
            source="extracted",
            confidence=0.95,
            strokes=[
                VectorStroke(
                    points=[Point2D(x=0.05, y=-0.3), Point2D(x=0.45, y=-0.3), Point2D(x=0.1, y=-0.05), Point2D(x=0.5, y=-0.05)],
                    is_pen_down=True,
                    source="extracted",
                )
            ],
        )
    ]
    return prof


@pytest.mark.regression
def test_word_editor_text_formatting_incremental_table_and_diagram_editing(
    qtbot, tmp_path: Path, container: ServiceContainer
) -> None:
    """Verify semantic sync, incremental text/table/diagram edits, handwriting preservation, and Find/Replace."""
    st = container.active_state
    st.active_machine = _calibrated_safe_machine()
    st.active_profile = _learned_sample_profile()
    st.page_config = PageConfig(preset="A4", is_confirmed=True)

    ext_doc = DocumentExtractor().extract("tests/fixtures/Expt1.pdf")
    st.extracted_document = ext_doc
    st.detected_diagrams = ext_doc.all_diagrams()
    ddoc = container.layout_engine.build_drawing_document(
        document=ext_doc,
        diagrams=st.detected_diagrams,
        profile=st.active_profile,
        config=SynthesisConfig.from_page_config(st.page_config),
    )
    st.drawing_document = ddoc
    st.trajectories = ddoc.to_document_trajectories()
    st.semantic_document = build_semantic_document(
        ddoc,
        title="Expt1 Editable",
        profile_id=st.active_profile_id,
        page_config=st.page_config,
        detected_diagrams=st.detected_diagrams,
    )

    gen = GCodeGenerator()
    st.generated_gcode = gen.generate(st.trajectories, st.active_machine, GCodeGenerationConfig())
    st.gcode_outdated = False

    pg0 = ddoc.pages[0]
    assert len(pg0.text_blocks) >= 2
    tb0 = pg0.text_blocks[0]
    sibling_tb = pg0.text_blocks[1]
    sibling_strokes_before = [(p.x, p.y) for s in sibling_tb.strokes for p in s.points]

    # 1. Edit ONE word -> regenerates ONLY tb0 in learned style, sibling block unchanged, G-code invalidated
    edited_txt = tb0.text + " verified"
    res = edit_text_block_with_format(
        st,
        0,
        tb0.id,
        edited_txt,
        synthesizer=container.synthesizer,
        machine=st.active_machine,
    )
    assert res.ok, res.message
    assert st.gcode_outdated is True
    # Verify learned handwriting profile signature is retained (strokes differ meaningfully from default profile)
    default_strokes, _, _ = container.synthesizer.synthesize_semantic_block(
        edited_txt,
        origin_x_mm=ddoc.pages[0].text_blocks[0].bbox_mm.x0,
        origin_y_mm=ddoc.pages[0].text_blocks[0].bbox_mm.y0,
        max_width_mm=180.0,
        profile=HandwritingProfile(name="Blank Fallback"),
        config=SynthesisConfig.from_page_config(st.page_config),
    )
    edited_pts = [(p.x, p.y) for s in ddoc.pages[0].text_blocks[0].strokes for p in s.points]
    default_pts = [(p.x, p.y) for s in default_strokes for p in s.points]
    assert edited_pts != default_pts
    sibling_strokes_after = [(p.x, p.y) for s in ddoc.pages[0].text_blocks[1].strokes for p in s.points]
    assert sibling_strokes_after == sibling_strokes_before
    assert st.semantic_document is not None
    assert st.semantic_document.pages[0].elements[0].text == edited_txt

    # 2. Bold, Italic, Underline, Strikethrough, Heading, Alignment
    orig_cnt = len(ddoc.pages[0].text_blocks[0].strokes)
    res_fmt = apply_block_formatting(
        st,
        0,
        tb0.id,
        block_kind="heading",
        format_updates={"bold": True, "italic": True, "underline": True, "strikethrough": True, "alignment": "center"},
        synthesizer=container.synthesizer,
    )
    assert res_fmt.ok
    assert len(ddoc.pages[0].text_blocks[0].strokes) > orig_cnt
    assert ddoc.pages[0].text_blocks[0].block_kind == "heading"

    # 3. Split & Merge Paragraphs
    res_ins = insert_new_text_block(
        st,
        0,
        "First part of paragraph and second part cleanly written.",
        block_kind="paragraph",
        synthesizer=container.synthesizer,
    )
    assert res_ins.ok
    ins_id = st.selected_element_id
    ins_idx = st.selected_page_index
    res_split = split_text_block(st, ins_idx, ins_id, 22, synthesizer=container.synthesizer)
    assert res_split.ok
    right_id = st.selected_element_id
    res_merge = merge_text_blocks(st, st.selected_page_index, ins_id, right_id, synthesizer=container.synthesizer)
    assert res_merge.ok
    assert "First part" in next(t for t in ddoc.pages[st.selected_page_index].text_blocks if t.id == ins_id).text

    # 4. Incremental Single Table Cell + Structural Merge/Split/Add Row/Del Col
    tbl_page_idx, tbl_obj = next(
        (pi, tbl)
        for pi, pg in enumerate(ddoc.pages)
        for tbl in getattr(pg, "table_blocks", [])
    )
    sib_cell_pts = [(p.x, p.y) for s in tbl_obj.cells[1].strokes for p in s.points]
    res_cell = edit_single_table_cell(
        st,
        tbl_page_idx,
        tbl_obj.table_id,
        tbl_obj.cells[0].row,
        tbl_obj.cells[0].col,
        "Updated Header",
        synthesizer=container.synthesizer,
    )
    assert res_cell.ok
    updated_tbl = next(t for t in ddoc.pages[tbl_page_idx].table_blocks if t.table_id == tbl_obj.table_id)
    assert updated_tbl.cells[0].text == "Updated Header"
    assert [(p.x, p.y) for s in updated_tbl.cells[1].strokes for p in s.points] == sib_cell_pts

    res_add_r = modify_table_rows_cols(st, tbl_page_idx, tbl_obj.table_id, "add_row", synthesizer=container.synthesizer)
    assert res_add_r.ok
    assert ddoc.pages[tbl_page_idx].table_blocks[0].rows_count == tbl_obj.rows_count + 1
    res_merge_c = merge_table_cell_range(st, tbl_page_idx, tbl_obj.table_id, 1, 0, 1, 1, synthesizer=container.synthesizer)
    assert res_merge_c.ok
    assert any(c.col_span == 2 for c in ddoc.pages[tbl_page_idx].table_blocks[0].cells)
    res_split_c = split_table_merged_cell(st, tbl_page_idx, tbl_obj.table_id, 1, 0, synthesizer=container.synthesizer)
    assert res_split_c.ok
    res_del_c = modify_table_rows_cols(st, tbl_page_idx, tbl_obj.table_id, "del_col", target_index=2, synthesizer=container.synthesizer)
    assert res_del_c.ok
    assert ddoc.pages[tbl_page_idx].table_blocks[0].cols_count == tbl_obj.cols_count - 1

    # 5. Component-level Diagram Editing (Label edit, Add Shape/Arrow, Group/Ungroup, Rotate)
    d_page_idx, d_blk = next(
        (pi, db) for pi, pg in enumerate(ddoc.pages) for db in pg.diagram_blocks
    )
    det = next(d for d in st.detected_diagrams if d.id == d_blk.diagram_id)
    first_lbl = det.active_labels()[0]
    orig_shapes_cnt = len(det.active_shapes())
    orig_conns_cnt = len(det.active_connectors())
    res_dl = edit_diagram_label_inline(st, d_page_idx, d_blk.diagram_id, first_lbl.id, "Ethernet Frame")
    assert res_dl.ok
    assert first_lbl.text == "Ethernet Frame"
    assert len(det.active_shapes()) == orig_shapes_cnt and len(det.active_connectors()) == orig_conns_cnt

    res_as = add_diagram_component(st, d_page_idx, d_blk.diagram_id, comp_type="shape", kind="circle")
    assert res_as.ok and len(det.active_shapes()) == orig_shapes_cnt + 1
    added_shp = det.active_shapes()[-1]
    res_grp = group_diagram_components(st, d_page_idx, d_blk.diagram_id, [det.active_shapes()[0].id, added_shp.id])
    assert res_grp.ok and added_shp.group_id is not None
    res_rot = rotate_diagram_block(st, d_page_idx, d_blk.diagram_id, 15.0)
    assert res_rot.ok and ddoc.pages[d_page_idx].diagram_blocks[0].rotation_deg == pytest.approx(15.0)
    res_del_c2 = update_or_delete_diagram_component(
        st, d_page_idx, d_blk.diagram_id, comp_kind="shape", comp_id=added_shp.id, delete=True
    )
    assert res_del_c2.ok and len(det.active_shapes()) == orig_shapes_cnt

    # 6. Document-wide Find & Replace + Undo
    matches = find_in_document(st, "Updated Header")
    assert len(matches) == 1
    res_r1 = replace_single_match(st, matches[0], "Protocol Layer", synthesizer=container.synthesizer)
    assert res_r1.ok
    assert find_in_document(st, "Protocol Layer")

    res_ra, rep_cnt = replace_all_in_document(st, "Ethernet", "IEEE802.3", synthesizer=container.synthesizer)
    assert res_ra.ok and rep_cnt >= 1
    assert undo_edit(st).ok  # Single atomic Undo reverts all replacements!
    assert find_in_document(st, "Ethernet")


@pytest.mark.regression
def test_word_editor_images_pages_reflow_autosave_recovery_exports_and_ui(
    qtbot, tmp_path: Path, container: ServiceContainer
) -> None:
    """Verify Image insert/edit/trace, Page insert/delete/reorder/reflow, Exports, Recovery, FullPagePreviewWindow UI, and safe G-code."""
    st = container.active_state
    st.active_machine = _calibrated_safe_machine()
    st.page_config = PageConfig(preset="A4", is_confirmed=True)

    # Start clean blank 1-page document + text
    res_p1 = container.synthesizer.synthesize("Header Note", config=SynthesisConfig.from_page_config(st.page_config))
    from core.diagram.diagram_models import DrawingDocument

    st.drawing_document = DrawingDocument.from_document_trajectories(res_p1)
    st.trajectories = res_p1
    st.semantic_document = build_semantic_document(st.drawing_document, title="Notes")

    # 1. Image insert, move, resize, crop/rotate, vector trace (never converted to handwriting text!)
    img_arr = np.full((80, 120, 3), 255, dtype=np.uint8)
    cv2.rectangle(img_arr, (15, 15), (105, 65), (20, 20, 20), 3)
    img_path = tmp_path / "sketch.png"
    cv2.imwrite(str(img_path), img_arr)

    res_img = insert_image_on_page(st, 0, img_path, width_mm=60.0)
    assert res_img.ok
    img_id = st.selected_element_id
    doc = ensure_drawing_document(st)
    assert doc is not None and len(doc.pages[0].image_blocks) == 1
    assert not any("sketch" in tb.text.lower() for tb in doc.pages[0].text_blocks)

    assert move_image_block(st, 0, img_id, 10.0, 15.0).ok
    assert resize_image_block(st, 0, img_id, 72.0).ok
    assert crop_or_rotate_image_block(
        st, 0, img_id, crop_box=BBox(x0=0.05, y0=0.05, x1=0.95, y1=0.95), rotation_deg=90.0
    ).ok
    assert trace_image_to_vectors(st, 0, img_id, enable=True).ok
    assert len(doc.pages[0].image_blocks[0].traced_strokes) > 0

    # 2. Separators, Blank Tables, Page Insert / Duplicate / Reorder / Delete / Layout / Auto Reflow
    assert insert_horizontal_separator(st, 0).ok
    assert insert_blank_table(st, 0, rows=2, cols=2, synthesizer=container.synthesizer).ok
    assert insert_page_relative(st, 0, position="after").ok
    assert len(doc.pages) == 2
    assert duplicate_page_at_index(st, 0).ok
    assert len(doc.pages) == 3
    assert reorder_page_index(st, 2, 0).ok
    assert delete_page_at_index(st, 2).ok
    assert len(doc.pages) == 2

    # Test Page Break & Automatic Reflow
    assert insert_new_text_block(st, 0, "Overflowing paragraph forced past bottom.", origin_y_mm=290.0, synthesizer=container.synthesizer).ok
    # Even if inserted near bottom, check explicit reflow works cleanly
    assert reflow_document_pages(st).ok
    assert apply_editor_page_layout(st, columns=2).ok
    assert doc.pages[0].columns == 2

    # 3. FullPagePreviewWindow Word-Style UI, Inline Editing & Synchronized Exports
    win = FullPagePreviewWindow(container)
    qtbot.addWidget(win)
    win.refresh_from_state()
    menu_titles = [act.text() for act in win.menu_bar.actions()]
    assert menu_titles == ["File", "Edit", "Insert", "Format", "Layout", "View"]

    st.selected_page_index = 0
    st.selected_element_kind = "text"
    st.selected_element_id = doc.pages[0].text_blocks[0].id
    win.refresh_from_state()
    assert win.canvas.begin_inline_edit_selected() is True
    assert win.canvas._inline_editor is not None
    win._on_inline_cell_committed  # ensure handler bound cleanly
    win._on_inline_text_committed(doc.pages[0].text_blocks[0].id, "Edited Live Header")
    assert doc.pages[0].text_blocks[0].text == "Edited Live Header"

    win.cb_rulers.setChecked(True)
    assert win.canvas._show_rulers is True
    win.fit_to_width()

    # Vector PDF & Markdown/JSON Exports
    pdf_out = tmp_path / "exported_doc.pdf"
    md_out = tmp_path / "exported_doc.md"
    sem = build_semantic_document(doc, title="Exported")
    export_semantic_file(doc, sem, pdf_out, fmt="pdf")
    export_semantic_file(doc, sem, md_out, fmt="markdown")
    assert pdf_out.exists() and pdf_out.stat().st_size > 200
    opened_pdf = pymupdf.open(str(pdf_out))
    assert len(opened_pdf) == len(doc.pages)
    opened_pdf.close()
    assert "Edited Live Header" in md_out.read_text(encoding="utf-8")

    # 4. Project Save + Save As + Crash Autosave Recovery
    proj = container.project_manager.create_project(
        "Word Editor Persist",
        active_machine=st.active_machine,
        active_machine_id=st.active_machine_id,
    )
    st.project_id = proj.project_id
    st.name = proj.name
    st.project_dir = proj.project_dir
    container.project_manager.save_project(st)

    # Simulate unsaved edit -> autosave -> unexpected close -> recover!
    assert edit_text_block_with_format(st, 0, doc.pages[0].text_blocks[0].id, "Crash Safe Edit", synthesizer=container.synthesizer).ok
    snap_path = container.project_manager.write_autosave(st)
    assert snap_path is not None and snap_path.exists()
    recovered = container.project_manager.recover_autosave(
        default_machine=st.active_machine,
        default_machine_id=st.active_machine_id,
    )
    assert recovered is not None
    assert recovered.drawing_document is not None
    assert recovered.drawing_document.pages[0].text_blocks[0].text == "Crash Safe Edit"
    assert recovered.semantic_document is not None

    # Save As & Reopen verification
    saved_as = container.project_manager.save_as_project(recovered, "Word Editor Clone")
    reopened = container.project_manager.open_project(saved_as.project_id)
    assert reopened.semantic_document is not None
    assert reopened.drawing_document.pages[0].text_blocks[0].text == "Crash Safe Edit"

    # 5. Final G-Code Regeneration & Hardware Safety Verification
    gcode = GCodeGenerator().generate(reopened.trajectories, st.active_machine, GCodeGenerationConfig())
    assert gcode.validation_report.is_valid, gcode.validation_report.errors
    assert "M104" not in gcode.combined_gcode and "M140" not in gcode.combined_gcode
    assert "G28 X Y Z" not in gcode.combined_gcode
