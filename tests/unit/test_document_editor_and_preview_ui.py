"""Tests for scrollable HandwritingPreviewPage, FullPagePreviewWindow, drag editing, cross-page diagram transfer, and G-code safety."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QFileDialog, QMessageBox

from app.container import ServiceContainer
from core.diagram.diagram_models import (
    BBox,
    DetectedDiagram,
    DiagramConnector,
    DiagramLabel,
    DiagramShape,
)
from core.document.editor_session import (
    ensure_drawing_document,
    move_diagram_between_pages,
    move_diagram_block,
    move_text_block,
    resize_diagram_block,
)
from core.geometry.strokes import Point2D
from core.handwriting.page_config import PageConfig
from core.printer.machine_profile import MachineProfile
from core.printer.paper_surface_calibration import PaperSurfaceCalibration
from ui.dialogs.confirm_dialog import HardwarePreflightDialog
from ui.generation_helper import generate_trajectories_sync
from ui.windows.main_window import MainWindow


def _make_sample_diagram(diag_id: str = "diag_move_1", page_number: int = 1) -> DetectedDiagram:
    return DetectedDiagram(
        id=diag_id,
        page_number=page_number,
        page_bbox_pt=BBox(x0=40, y0=60, x1=260, y1=190),
        source_kind="vector",
        diagram_type="flowchart",
        shapes=[
            DiagramShape(id="s1", kind="rectangle", bbox=BBox(x0=0.1, y0=0.1, x1=0.45, y1=0.45)),
            DiagramShape(id="s2", kind="rectangle", bbox=BBox(x0=0.55, y0=0.55, x1=0.9, y1=0.9)),
        ],
        connectors=[
            DiagramConnector(
                id="c1",
                kind="arrow",
                points=[Point2D(x=0.45, y=0.28), Point2D(x=0.55, y=0.72)],
                has_end_arrow=True,
            )
        ],
        labels=[
            DiagramLabel(id="l1", text="Start", bbox=BBox(x0=0.15, y0=0.2, x1=0.4, y1=0.35), confidence=0.95),
            DiagramLabel(id="l2", text="Done", bbox=BBox(x0=0.6, y0=0.65, x1=0.85, y1=0.8), confidence=0.95),
        ],
    )


@pytest.mark.unit
def test_handwriting_preview_scrolling_collapsible_and_no_clipping(
    qtbot, container: ServiceContainer
) -> None:
    st = container.active_state
    st.document_text = "First paragraph of sample handwriting.\n\nSecond paragraph below for testing layout."
    st.page_config = PageConfig(preset="Record Notebook", is_confirmed=True)
    drawing_doc, traj = generate_trajectories_sync(container)
    st.drawing_document = drawing_doc
    st.trajectories = traj

    window = MainWindow(container)
    qtbot.addWidget(window)
    window.resize(QSize(1180, 680))
    window.navigate_to("handwriting_preview")
    preview = window._pages["handwriting_preview"]
    qtbot.wait(40)

    # Top-level vertical scroll area must be active and expose lower controls cleanly
    vbar = preview.workspace_scroll.verticalScrollBar()
    assert vbar.maximum() > 0

    # Scroll down to reach handwriting controls & quality section without altering slider value
    val_before = preview._hum_sliders["cursive_connection_pct"][0].value()
    preview.workspace_scroll.ensureWidgetVisible(preview.btn_regen_seed)
    qtbot.wait(20)
    assert preview.btn_regen_seed.height() >= 24
    assert preview._hum_sliders["cursive_connection_pct"][0].value() == val_before

    # Toggle collapsible sections without overlapping or error
    preview.quality_section.set_expanded(True)
    assert preview.quality_section.is_expanded()
    preview.controls_section.set_expanded(False)
    assert not preview.controls_section.is_expanded()
    preview.controls_section.set_expanded(True)
    assert preview.controls_section.is_expanded()

    # Right compact panel & minimum horizontal workspace allocation
    assert preview.workspace_scroll.width() >= 500
    assert preview.compact_thumbnail.width() >= 180
    assert preview.btn_open_full_preview.text() == "Open Full Preview"


@pytest.mark.unit
def test_full_preview_window_zoom_pan_sync_and_vector_editing(
    qtbot, container: ServiceContainer, monkeypatch
) -> None:
    st = container.active_state
    diag = _make_sample_diagram("diag_sync_1", page_number=1)
    st.detected_diagrams = [diag]
    st.document_text = "Alpha heading\n\fSecond page destination text."
    st.page_config = PageConfig(preset="A4", is_confirmed=True)

    drawing_doc, traj = generate_trajectories_sync(container)
    assert drawing_doc is not None
    assert len(drawing_doc.pages) == 2
    st.drawing_document = drawing_doc
    st.trajectories = traj

    window = MainWindow(container)
    qtbot.addWidget(window)
    window.navigate_to("handwriting_preview")
    preview = window._pages["handwriting_preview"]

    # Open synchronized FullPagePreviewWindow
    full_win = preview.open_full_preview()
    qtbot.addWidget(full_win)
    assert full_win.isVisible()

    # Test Zoom In / Zoom Out / Actual Size / Fit Window
    z0 = full_win.canvas.zoom_factor()
    full_win.zoom_in()
    assert full_win.canvas.zoom_factor() > z0
    full_win.actual_size()
    assert st.preview_zoom == pytest.approx(full_win.canvas.zoom_factor())
    full_win.fit_to_window()
    assert full_win.canvas.zoom_factor() == pytest.approx(1.0)

    # 1. Text block movement transforms actual stroke coordinates & preserves text content
    pg0 = drawing_doc.pages[0]
    assert pg0.text_blocks
    tb0 = pg0.text_blocks[0]
    orig_tb_x = tb0.strokes[0].points[0].x
    orig_tb_y = tb0.strokes[0].points[0].y
    orig_text = tb0.text

    res_tb = move_text_block(st, 0, tb0.id, 10.0, 15.0, machine=st.active_machine)
    assert res_tb.ok
    container.editor_bridge.notify_edit_result(res_tb)
    moved_tb = st.drawing_document.pages[0].text_blocks[0]
    assert moved_tb.text == orig_text
    assert moved_tb.strokes[0].points[0].x == pytest.approx(orig_tb_x + 10.0, abs=0.05)
    assert moved_tb.strokes[0].points[0].y == pytest.approx(orig_tb_y + 15.0, abs=0.05)
    # Full preview & trajectories synchronized
    assert st.trajectories.pages[0].strokes[0].points[0].x == pytest.approx(moved_tb.strokes[0].points[0].x)
    assert full_win.canvas._page.strokes[0].points[0].x == pytest.approx(moved_tb.strokes[0].points[0].x)

    # 2. Diagram proportional resize preserves shape/connector/label count and scales aspect ratio
    db0 = next((d for pg in st.drawing_document.pages for d in pg.diagram_blocks if d.diagram_id == "diag_sync_1"), None)
    assert db0 is not None
    diag_page_idx = next(i for i, pg in enumerate(st.drawing_document.pages) if any(d.diagram_id == "diag_sync_1" for d in pg.diagram_blocks))
    aspect_before = db0.bbox_mm.height / db0.bbox_mm.width
    orig_shapes = len(db0.shape_strokes)
    orig_conns = len(db0.connector_strokes)
    orig_labels = len(db0.label_strokes)

    res_resize = resize_diagram_block(st, diag_page_idx, "diag_sync_1", db0.bbox_mm.width * 0.75)
    assert res_resize.ok
    resized_db = next(d for d in st.drawing_document.pages[diag_page_idx].diagram_blocks if d.diagram_id == "diag_sync_1")
    assert (resized_db.bbox_mm.height / resized_db.bbox_mm.width) == pytest.approx(aspect_before, rel=1e-2)
    assert len(resized_db.shape_strokes) == orig_shapes
    assert len(resized_db.connector_strokes) == orig_conns
    assert len(resized_db.label_strokes) == orig_labels

    # 3. Drag diagram within same page
    dx0_before = resized_db.bbox_mm.x0
    res_diag_move = move_diagram_block(st, diag_page_idx, "diag_sync_1", 8.0, 6.0)
    assert res_diag_move.ok
    container.editor_bridge.notify_edit_result(res_diag_move)
    moved_db = next(d for d in st.drawing_document.pages[diag_page_idx].diagram_blocks if d.diagram_id == "diag_sync_1")
    assert moved_db.bbox_mm.x0 > dx0_before

    # 4. Move diagram cleanly between Page 1 -> Page 2 with NO duplication
    other_idx = 1 if diag_page_idx == 0 else 0
    res_cross = preview.move_diagram_to_page(diag_page_idx, other_idx, "diag_sync_1")
    assert res_cross.ok
    dest_after = res_cross.new_page_index if res_cross.new_page_index is not None else other_idx
    all_diag_occurrences = [
        (pi, db.diagram_id)
        for pi, pg in enumerate(st.drawing_document.pages)
        for db in pg.diagram_blocks
        if db.diagram_id == "diag_sync_1"
    ]
    assert len(all_diag_occurrences) == 1
    assert all_diag_occurrences[0][0] == dest_after

    # 5. Undo & Redo restores previous page assignment and reverts cleanly
    res_u = preview.undo_document_edit()
    assert res_u.ok
    occ_after_undo = [
        pi for pi, pg in enumerate(st.drawing_document.pages)
        for db in pg.diagram_blocks if db.diagram_id == "diag_sync_1"
    ]
    assert occ_after_undo == [diag_page_idx]

    res_r = preview.redo_document_edit()
    assert res_r.ok
    occ_after_redo = [
        pi for pi, pg in enumerate(st.drawing_document.pages)
        for db in pg.diagram_blocks if db.diagram_id == "diag_sync_1"
    ]
    assert occ_after_redo == [dest_after]

    # 6. Prevent invalid cross-page move when destination page has no free room
    # Fill Page 0 completely with a huge blocking text box to verify room rejection
    huge_tb = st.drawing_document.pages[0].text_blocks[0].model_copy(
        update={
            "id": "blocker_tb",
            "bbox_mm": BBox(x0=12.0, y0=14.0, x1=195.0, y1=280.0),
        }
    )
    st.drawing_document.pages[0].text_blocks.append(huge_tb)
    if dest_after != 0:
        res_fail = move_diagram_between_pages(st, dest_after, 0, "diag_sync_1")
        assert not res_fail.ok
        assert "not have enough free room" in res_fail.message.lower()

    # 7. Save & Reload project persistence of edited layout
    proj = container.project_manager.create_project(
        "Edited Layout Persistence",
        active_machine=st.active_machine,
        active_machine_id=st.active_machine_id,
    )
    st.project_id = proj.project_id
    st.name = proj.name
    st.project_dir = proj.project_dir
    container.project_manager.save_project(st)

    reopened = container.project_manager.open_project(proj.project_id)
    assert reopened.drawing_document is not None
    assert reopened.drawing_document.pages[0].text_blocks[0].strokes[0].points[0].x == pytest.approx(
        moved_tb.strokes[0].points[0].x
    )


@pytest.mark.unit
def test_gcode_short_labels_tooltips_unambiguous_actions_and_stale_lockout(
    qtbot, tmp_path: Path, container: ServiceContainer, monkeypatch
) -> None:
    st = container.active_state
    st.document_text = "Short test paragraph for G-code generation and invalidation."
    st.page_config = PageConfig(preset="Record Notebook", is_confirmed=True)
    st.active_machine = MachineProfile(
        name="Test Calibrated Kobra",
        bed_width_mm=220.0,
        bed_depth_mm=220.0,
        is_calibrated=True,
        paper_surface=PaperSurfaceCalibration(
            surface_mode="flat_sheet",
            notebook_installed=False,
            bare_bed_z_reference_mm=0.0,
            bare_bed_reference_valid=True,
            measured_paper_surface_z_mm=0.1,
            nozzle_to_pen_z_offset_mm=12.0,
            pen_contact_z_mm=12.1,
            pen_up_clearance_mm=5.0,
            pen_up_z_mm=17.1,
            safe_travel_clearance_mm=12.0,
            safe_travel_z_mm=24.1,
            is_calibrated=True,
            calibration_confirmed=True,
            calibrated_at="2026-12-08T12:00:00Z",
        ),
    )
    drawing_doc, traj = generate_trajectories_sync(container)
    st.drawing_document = drawing_doc
    st.trajectories = traj

    window = MainWindow(container)
    qtbot.addWidget(window)
    window.resize(QSize(1280, 720))
    window.show()
    window.navigate_to("gcode_generator")
    g_page = window._pages["gcode_generator"]
    qtbot.wait(60)

    # Verify short unambiguous button labels, compact size, and full visible label width
    assert g_page.gen_btn.text() == "Generate & Validate"
    assert g_page.validate_btn.text() == "Validate G-code"
    assert g_page.sim_btn.text() == "Preview G-code"
    assert g_page.export_btn.text() == "Export G-code"
    for btn in (g_page.gen_btn, g_page.validate_btn, g_page.sim_btn, g_page.export_btn):
        assert btn.height() <= 34
        needed = btn.fontMetrics().horizontalAdvance(btn.text())
        assert btn.width() >= needed
        tip = btn.toolTip()
        assert "\n" in tip
        assert len(tip) > 40

    # Prerequisites missing before generation -> Validate, Preview, Export disabled
    assert g_page.gen_btn.isEnabled()
    assert not g_page.validate_btn.isEnabled()
    assert not g_page.export_btn.isEnabled()

    # Generate G-code synchronously via generator and populate UI
    gen = container.gcode_generator.generate(st.trajectories, st.active_machine)
    st.generated_gcode = gen
    st.gcode_outdated = False
    g_page.on_activated()
    assert g_page.validate_btn.isEnabled()
    assert g_page.sim_btn.isEnabled()
    # Export remains locked until preview is explicitly approved
    assert not g_page.export_btn.isEnabled()
    assert g_page.approval_bar.isVisible()
    st.mark_preview_approved(True)
    g_page.on_activated()
    assert g_page.export_btn.isEnabled()
    assert not g_page.approval_bar.isVisible()
    assert not g_page.outdated_banner.isVisible()

    # Moving a text block marks previously generated G-code outdated & locks Export
    tb0 = st.drawing_document.pages[0].text_blocks[0]
    res_mv = move_text_block(st, 0, tb0.id, 12.0, 10.0)
    assert res_mv.ok
    container.editor_bridge.notify_edit_result(res_mv)
    assert st.gcode_outdated is True
    assert g_page.outdated_banner.isVisible()
    assert not g_page.export_btn.isEnabled()

    # Validate G-code checks existing file WITHOUT regenerating it
    old_code = st.generated_gcode.combined_gcode
    g_page._validate_existing()
    assert st.generated_gcode.combined_gcode == old_code
    assert st.gcode_outdated is True
    assert not g_page.export_btn.isEnabled()

    # Regenerating produces updated G-code reflecting moved vector paths and unlocks export after approval
    gen_new = container.gcode_generator.generate(st.trajectories, st.active_machine)
    st.generated_gcode = gen_new
    st.gcode_outdated = False
    st.mark_preview_approved(True)
    g_page.on_activated()
    assert gen_new.combined_gcode != old_code
    assert g_page.export_btn.isEnabled()

    # Export G-code prompts overwrite confirmation if destination already exists
    existing_file = tmp_path / "already_exists.gcode"
    existing_file.write_text("; KEEP ORIGINAL", encoding="utf-8")
    monkeypatch.setattr(HardwarePreflightDialog, "exec", lambda self: HardwarePreflightDialog.DialogCode.Accepted)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(existing_file), "G-Code (*.gcode)"))
    # Decline overwrite warning
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: QMessageBox.StandardButton.Cancel)
    g_page._export_gcode()
    assert existing_file.read_text(encoding="utf-8") == "; KEEP ORIGINAL"

    # Accept overwrite warning -> writes new file
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: QMessageBox.StandardButton.Yes)
    g_page._export_gcode()
    assert "; HandWrite Studio" in existing_file.read_text(encoding="utf-8")
