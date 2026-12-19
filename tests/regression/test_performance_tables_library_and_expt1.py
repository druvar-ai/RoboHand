"""Tests for dragging latency optimization, structured PDF tables, Diagram Library, real OCR diagram labels, and Expt1.pdf."""

from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QDialog

from app.container import ServiceContainer
from core.diagram.diagram_layout import DocumentLayoutEngine
from core.diagram.diagram_models import BBox, DetectedDiagram, DiagramConnector, DiagramLabel, DiagramShape
from core.diagram.diagram_vectorizer import DiagramVectorizer
from core.document.editor_session import (
    edit_text_block_content,
    insert_library_diagram_into_page,
    move_diagram_between_pages,
    move_table_between_pages,
    move_table_block,
    move_text_block,
    redo_edit,
    reorder_page_element,
    resize_table_block,
    undo_edit,
    update_table_structure,
)
from core.document.extractor import DocumentExtractor
from core.document.table_extractor import StructuredTableExtractor
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import Point2D
from core.simulation.simulator import GCodeSimulator
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.printer.machine_profile import MachineProfile
from core.printer.paper_surface_calibration import PenNozzleCalibration
from database.base import create_session_factory, create_sqlite_engine
from database.migrations import run_migrations
from database.repositories import DatabaseRepository
from ui.dialogs.diagram_library_selector_dialog import DiagramLibrarySelectorDialog
from ui.dialogs.table_editor_dialog import TableEditorDialog
from ui.widgets.stroke_preview_widget import StrokePreviewWidget
from ui.windows.main_window import MainWindow


def _mouse_event(etype: QMouseEvent.Type, pt: QPointF, button: Qt.MouseButton, buttons: Qt.MouseButton) -> QMouseEvent:
    return QMouseEvent(etype, pt, pt, button, buttons, Qt.KeyboardModifier.NoModifier)


def _calibrated_notebook_machine() -> MachineProfile:
    return MachineProfile(
        name="Test Safe Kobra 14mm",
        bed_width_mm=220.0,
        bed_depth_mm=220.0,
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
            calibrated_at="2026-12-08T12:00:00Z",
        ),
    )


@pytest.mark.regression
def test_dragging_latency_no_regeneration_and_preview_sync(
    qtbot,
    container: ServiceContainer,
    monkeypatch,
) -> None:
    """Dragging text & diagrams must use cached QPixmap/QPainterPath layers without regenerating document or OCR."""
    doc = DocumentExtractor().extract("tests/fixtures/Expt1.pdf")
    st = container.active_state
    st.extracted_document = doc
    st.detected_diagrams = doc.all_diagrams()
    st.page_config = PageConfig(preset="A4", is_confirmed=True)
    ddoc = container.layout_engine.build_drawing_document(
        document=doc,
        diagrams=st.detected_diagrams,
        config=SynthesisConfig.from_page_config(st.page_config),
    )
    st.drawing_document = ddoc
    st.trajectories = ddoc.to_document_trajectories()
    st.selected_page_index = 0

    synth_calls = 0
    orig_synth = container.synthesizer.synthesize

    def _spy_synth(*args, **kwargs):
        nonlocal synth_calls
        synth_calls += 1
        return orig_synth(*args, **kwargs)

    monkeypatch.setattr(container.synthesizer, "synthesize", _spy_synth)

    canvas = StrokePreviewWidget()
    qtbot.addWidget(canvas)
    canvas.resize(860, 1000)
    canvas.show()
    pg0 = ddoc.pages[0]
    tpg0 = st.trajectories.pages[0]
    canvas.set_drawing_page(pg0, tpg0)
    QApplication.processEvents()
    canvas.repaint()

    assert canvas.compiled_paths_count() >= len(pg0.text_blocks)
    tb = pg0.text_blocks[0]
    ox, oy, sc = canvas._paper_transform()
    cx = ox + tb.bbox_mm.center[0] * sc
    cy = oy + tb.bbox_mm.center[1] * sc

    canvas.mousePressEvent(_mouse_event(QMouseEvent.Type.MouseButtonPress, QPointF(cx, cy), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton))
    canvas.repaint()
    hits_before = canvas._base_cache_hits

    # 20 continuous mouse drag moves must produce zero synthesis calls and high cache hit rate
    t0 = time.perf_counter()
    for step in range(1, 21):
        pt = QPointF(cx + step * 2.5, cy + step * 1.5)
        canvas.mouseMoveEvent(_mouse_event(QMouseEvent.Type.MouseMove, pt, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton))
        canvas.repaint()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    avg_frame_ms = elapsed_ms / 20.0

    assert synth_calls == 0, "Document synthesis MUST NOT run during mouse movement"
    assert canvas._base_cache_hits > hits_before, "Offscreen QPixmap cache must hit across drag frames"
    assert avg_frame_ms < 25.0, f"Expected responsive drag frame <25 ms, got {avg_frame_ms:.2f} ms"

    # Mouse release commits once and enables Undo/Redo cleanly
    moved_deltas: list[tuple[str, float, float]] = []
    canvas.text_moved.connect(lambda bid, dx, dy: moved_deltas.append((bid, dx, dy)))
    end_pt = QPointF(cx + 50.0, cy + 30.0)
    canvas.mouseReleaseEvent(_mouse_event(QMouseEvent.Type.MouseButtonRelease, end_pt, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton))
    assert len(moved_deltas) == 1
    assert abs(moved_deltas[0][1]) > 5.0

    res = move_text_block(st, 0, moved_deltas[0][0], moved_deltas[0][1], moved_deltas[0][2])
    assert res.ok
    assert st.gcode_outdated is False or st.generated_gcode is None
    assert undo_edit(st).ok
    assert redo_edit(st).ok


@pytest.mark.regression
def test_structured_pdf_and_raster_table_extraction_handwriting_editor_and_gcode(
    qtbot,
    container: ServiceContainer,
) -> None:
    """Extract 5x3 table from Expt1.pdf, verify outline borders, fitted handwriting, editor, move/resize, and G-code."""
    doc = DocumentExtractor().extract("tests/fixtures/Expt1.pdf")
    tables = doc.all_tables()
    assert len(tables) == 1
    tbl = tables[0]
    assert tbl.title == "Fields to record"
    assert tbl.rows_count == 5
    assert tbl.cols_count == 3
    by_rc = {(c.row, c.col): c.text for c in tbl.cells}
    assert (by_rc[(0, 0)], by_rc[(0, 1)], by_rc[(0, 2)]) == ("Layer", "Wireshark section", "Fields to note")
    assert by_rc[(1, 0)] == "Physical" and "Frame length" in by_rc[(1, 2)]
    assert by_rc[(2, 0)] == "Data Link" and "0x0800 = IPv4" in by_rc[(2, 2)]
    assert by_rc[(3, 0)] == "Network" and "Internet Protocol Version 4" in by_rc[(3, 1)] and "TTL" in by_rc[(3, 2)]
    assert by_rc[(4, 0)] == "Transport" and "Transmission Control Protocol" in by_rc[(4, 1)] and "window size" in by_rc[(4, 2)]

    # Synthesize DrawingDocument with structured table
    st = container.active_state
    st.extracted_document = doc
    st.detected_diagrams = doc.all_diagrams()
    st.page_config = PageConfig(preset="A4", is_confirmed=True)
    ddoc = container.layout_engine.build_drawing_document(
        document=doc,
        diagrams=st.detected_diagrams,
        config=SynthesisConfig.from_page_config(st.page_config),
    )
    st.drawing_document = ddoc
    st.trajectories = ddoc.to_document_trajectories()

    tbl_pg_idx = next(i for i, pg in enumerate(ddoc.pages) if pg.table_blocks)
    tblock = ddoc.pages[tbl_pg_idx].table_blocks[0]
    assert tblock.rows_count == 5 and tblock.cols_count == 3
    assert len(tblock.border_strokes) == 10  # 4 outer + 4 internal horizontal + 2 internal vertical outline lines
    assert len(tblock.all_cell_strokes()) > 200
    # Verify all cell handwriting strokes remain strictly inside cell boundaries
    for cell in tblock.cells:
        for stroke in cell.strokes:
            for pt in stroke.points:
                assert cell.bbox_mm.x0 <= pt.x <= cell.bbox_mm.x1
                assert cell.bbox_mm.y0 <= pt.y <= cell.bbox_mm.y1

    # Table move shifts borders and cell text together
    orig_x0 = tblock.bbox_mm.x0
    orig_border_x = tblock.border_strokes[0].points[0].x
    res_mv = move_table_block(st, tbl_pg_idx, tblock.table_id, 6.0, 4.0)
    assert res_mv.ok
    moved_tbl = st.drawing_document.pages[tbl_pg_idx].table_blocks[0]
    assert moved_tbl.bbox_mm.x0 == pytest.approx(orig_x0 + 6.0, abs=0.2)
    assert moved_tbl.border_strokes[0].points[0].x == pytest.approx(orig_border_x + 6.0, abs=0.2)

    # Resize table recalculates column widths and re-fits cell strokes
    res_rz = resize_table_block(st, tbl_pg_idx, tblock.table_id, moved_tbl.bbox_mm.width * 0.8)
    assert res_rz.ok
    resized_tbl = st.drawing_document.pages[tbl_pg_idx].table_blocks[0]
    assert resized_tbl.bbox_mm.width < moved_tbl.bbox_mm.width

    # TableEditorDialog editing text, padding, and adding row preserves structured model
    dlg = TableEditorDialog(resized_tbl)
    qtbot.addWidget(dlg)
    dlg.pad_spin.setValue(2.2)
    dlg._add_row()
    dlg.grid.item(5, 0).setText("Session")
    edited = dlg.build_updated_table()
    assert edited.rows_count == 6
    assert update_table_structure(st, tbl_pg_idx, edited).ok
    assert st.drawing_document.pages[tbl_pg_idx].table_blocks[0].rows_count == 6

    # G-code generation contains table outline borders & cell writing moves safely with 0C heaters + 10mm nozzle clearance
    safe_m = _calibrated_notebook_machine()
    gen = container.gcode_generator.generate(st.trajectories, safe_m, GCodeGenerationConfig())
    assert gen.validation_report.is_valid
    assert "M104" not in gen.combined_gcode and "M140" not in gen.combined_gcode
    assert gen.total_writing_length_mm > 300.0

    # Also test morphological raster/image grid extraction fallback
    img = np.full((300, 460, 3), 255, dtype=np.uint8)
    for y in (30, 120, 210, 270):
        cv2.line(img, (20, y), (440, y), (20, 20, 20), 2)
    for x in (20, 160, 300, 440):
        cv2.line(img, (x, 30), (x, 270), (20, 20, 20), 2)
    raster_tables = StructuredTableExtractor().extract_tables_from_image(img)
    assert len(raster_tables) == 1
    assert raster_tables[0].rows_count == 3 and raster_tables[0].cols_count == 3


@pytest.mark.regression
def test_reusable_diagram_library_persistence_search_duplicate_delete_and_multipage_insert(
    qtbot,
    tmp_path: Path,
    container: ServiceContainer,
) -> None:
    """Diagram Library stores complete vector diagrams in SQLite, survives restart, duplicates, searches, and inserts."""
    doc = DocumentExtractor().extract("tests/fixtures/Expt1.pdf")
    orig_diag = doc.all_diagrams()[0]

    rec = container.repo.save_diagram_to_library(
        orig_diag,
        name="Network Encapsulation Diagram",
        source_document="Expt1(1).pdf",
    )
    assert rec.component_count == len(orig_diag.active_shapes()) + len(orig_diag.active_connectors()) + len(orig_diag.active_labels())
    assert len(container.repo.list_library_diagrams(search="Encapsulation")) == 1
    assert len(container.repo.list_library_diagrams(source_document="Expt1(1).pdf")) == 1

    dup = container.repo.duplicate_library_diagram(rec.diagram_uid, new_name="Encapsulation Copy")
    assert dup is not None
    assert container.repo.rename_library_diagram(dup.diagram_uid, "Encapsulation Renamed") is not None
    assert len(container.repo.list_library_diagrams()) == 2

    # Persistence after restart (new SQLAlchemy engine/repo on same DB file)
    restarted_engine = create_sqlite_engine(container.config.db_path)
    run_migrations(restarted_engine)
    restarted_repo = DatabaseRepository(create_session_factory(restarted_engine))
    persisted = restarted_repo.get_library_diagram(rec.diagram_uid)
    assert persisted is not None
    restored_diag = DetectedDiagram.model_validate_json(persisted.diagram_json)
    assert len(restored_diag.active_shapes()) == len(orig_diag.active_shapes())
    assert len(restored_diag.active_connectors()) == len(orig_diag.active_connectors())
    assert any("Ethernet" in l.text for l in restored_diag.active_labels())
    restarted_engine.dispose()

    # Insert library diagram onto Page 1 and move to Page 2 cleanly without modifying original library asset
    st = container.active_state
    st.page_config = PageConfig(preset="A4", is_confirmed=True)
    multi_txt = ("Paragraph testing library insertion across pages. " * 48)
    ddoc = container.layout_engine.build_drawing_document(
        text_fallback=multi_txt,
        config=SynthesisConfig.from_page_config(st.page_config),
    )
    assert len(ddoc.pages) >= 2
    st.drawing_document = ddoc
    st.trajectories = ddoc.to_document_trajectories()

    # Selector dialog opens and returns stored diagram cleanly
    sel_dlg = DiagramLibrarySelectorDialog(container)
    qtbot.addWidget(sel_dlg)
    assert sel_dlg.list_widget.count() == 2

    ins_res = insert_library_diagram_into_page(
        st,
        0,
        restored_diag,
        library_asset_id=rec.diagram_uid,
        vectorizer=container.layout_engine.vectorizer,
    )
    assert ins_res.ok
    inserted_id = st.selected_element_id
    assert any(db.library_asset_id == rec.diagram_uid for db in st.drawing_document.pages[0].diagram_blocks)

    mv_res = move_diagram_between_pages(st, 0, 1, inserted_id)
    assert mv_res.ok
    assert not any(db.diagram_id == inserted_id for db in st.drawing_document.pages[0].diagram_blocks)
    assert any(db.diagram_id == inserted_id for db in st.drawing_document.pages[1].diagram_blocks)

    # Deleting duplicate cleans library while original stays intact
    assert container.repo.delete_library_diagram(dup.diagram_uid) is True
    assert len(container.repo.list_library_diagrams()) == 1


@pytest.mark.regression
def test_expt1_real_diagram_labels_placeholder_rejection_and_final_review_ui(
    qtbot,
    container: ServiceContainer,
) -> None:
    """Expt1(1).pdf regression: real diagram labels extracted/handwritten, placeholders rejected, full Final Review UI."""
    doc = DocumentExtractor().extract("tests/fixtures/Expt1.pdf")
    pg0_in = doc.pages[0]

    # Verify all content types detected cleanly
    kinds = {cb.block_kind for cb in pg0_in.content_blocks}
    assert "heading" in kinds
    assert "paragraph" in kinds
    assert "numbered_list" in kinds
    assert "table" in kinds
    assert "diagram" in kinds

    diag = pg0_in.diagrams[0]
    label_texts = [l.text for l in diag.active_labels()]
    for expected in ("Ethernet", "IPv4", "TCP", "HTTP data", "FCS", "Data Link", "Network", "Transport", "Application"):
        assert any(expected in lt for lt in label_texts), f"Missing diagram label {expected!r} in {label_texts}"
    assert any("Physical" in lt and "wire" in lt for lt in label_texts)
    assert all(l.source != "manual_placeholder" for l in diag.active_labels())
    assert not any("Label 1" in lt for lt in label_texts)

    # Placeholder rejection in DiagramVectorizer
    fake_placeholder_diag = DetectedDiagram(
        id="ph_test",
        page_number=1,
        page_bbox_pt=BBox(x0=0, y0=0, x1=200, y1=100),
        source_kind="embedded_image",
        shapes=[DiagramShape(id="s1", kind="rectangle", bbox=BBox(x0=0.1, y0=0.1, x1=0.9, y1=0.9))],
        labels=[DiagramLabel(id="l1", text="[Label 1]", bbox=BBox(x0=0.2, y0=0.2, x1=0.8, y1=0.8), source="manual_placeholder")],
    )
    vec_block = DiagramVectorizer().vectorize_diagram(
        fake_placeholder_diag,
        origin_x_mm=10.0,
        origin_y_mm=10.0,
        target_width_mm=80.0,
        target_height_mm=40.0,
    )
    assert len(vec_block.label_strokes) == 0, "Placeholder labels must NOT generate pen trajectories"

    # Full UI Final Review & Diagram Library Section integration
    st = container.active_state
    st.extracted_document = doc
    st.document_text = doc.full_text
    st.detected_diagrams = doc.all_diagrams()
    st.page_config = PageConfig(preset="Record Notebook", notebook_thickness_mm=14.0, is_confirmed=True)
    ddoc = container.layout_engine.build_drawing_document(
        document=doc,
        diagrams=st.detected_diagrams,
        config=SynthesisConfig.from_page_config(st.page_config),
    )
    st.drawing_document = ddoc
    st.trajectories = ddoc.to_document_trajectories()
    st.active_machine = _calibrated_notebook_machine()

    window = MainWindow(container)
    qtbot.addWidget(window)
    assert "diagram_library" in window._pages
    window.navigate_to("diagram_library")
    assert "Section D: Diagram Library" in window.step_indicator_lbl.text()

    window.navigate_to("handwriting_preview")
    hp = window._pages["handwriting_preview"]
    assert hp.element_list.count() >= 1
    assert hp.btn_insert_library.isEnabled()

    # Reorder & edit text block cleanly on page 0
    if ddoc.pages[0].text_blocks:
        tb_id = ddoc.pages[0].text_blocks[0].id
        if len(ddoc.pages[0].text_blocks) >= 2:
            assert reorder_page_element(st, 0, "text", tb_id, 1).ok
        assert edit_text_block_content(st, 0, tb_id, "A1. Packet Inspection Edited").ok

    # Complete validated multi-pass G-code generation & simulation with safe 14mm notebook + 10mm nozzle clearance
    gen = container.gcode_generator.generate(st.trajectories, st.active_machine, GCodeGenerationConfig(enable_multipass=True))
    assert gen.validation_report.is_valid, f"Validation failed: {gen.validation_report.errors}"
    assert "M104" not in gen.combined_gcode and "M140" not in gen.combined_gcode
    sim = GCodeSimulator().simulate(gen.combined_gcode, st.active_machine)
    assert sim.out_of_bounds_count == 0
    assert sim.writing_length_mm > 600.0
