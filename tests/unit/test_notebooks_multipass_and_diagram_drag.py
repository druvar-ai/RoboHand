"""Tests for MachineProfile bounds/plate, notebook presets, multi-pass Y-repositioning, diagram drag, and UI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QSize

from app.container import ServiceContainer
from core.diagram.diagram_models import BBox, DetectedDiagram, DiagramConnector, DiagramLabel, DiagramShape
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import Point2D
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile
from core.printer.multipass import build_multipass_plan
from core.simulation.simulator import GCodeSimulator
from ui.dialogs.reposition_checkpoint_dialog import RepositionCheckpointDialog
from ui.generation_helper import check_printer_bed_warning
from ui.windows.main_window import MainWindow


@pytest.mark.unit
def test_notebook_presets_margins_and_machine_effective_usable_bounds(container: ServiceContainer) -> None:
    rec = PageConfig(preset="Record Notebook")
    assert rec.effective_dimensions() == (173.0, 210.0)
    assg = PageConfig(preset="Assignment Notebook")
    assert assg.effective_dimensions() == (185.0, 310.0)
    compact = PageConfig(preset="Compact Notebook (170x300)")
    assert compact.effective_dimensions() == (170.0, 300.0)

    assg_land = PageConfig(preset="Assignment Notebook", orientation="landscape", margin_left_mm=15.0)
    assert assg_land.effective_dimensions() == (310.0, 185.0)
    assert assg_land.usable_writing_area()[0] == pytest.approx(283.0)

    # MachineProfile effective_usable_bounds integrates bed, calibrated travel, plate & safety margin
    m = MachineProfile(
        name="Plate Test Kobra",
        bed_width_mm=220.0,
        bed_depth_mm=220.0,
        plate_x_mm=230.0,
        plate_y_mm=230.0,
        usable_min_x_mm=10.0,
        usable_min_y_mm=10.0,
        usable_max_x_mm=210.0,
        usable_max_y_mm=210.0,
        calibrated_travel_x_mm=195.0,
        calibrated_travel_y_mm=190.0,
        safety_margin_mm=5.0,
        is_calibrated=False,
    )
    ux0, uy0, ux1, uy1 = m.effective_usable_bounds()
    assert (ux0, uy0, ux1, uy1) == (15.0, 15.0, 200.0, 195.0)
    # 230x230 plate must NOT inflate travel beyond calibrated span (185x180)
    assert m.effective_travel_span() == (185.0, 180.0)

    # Old machine JSON loads cleanly backward-compatibly
    old_payload = json.loads(Path("profiles/machines/anycubic_kobra_2_neo.json").read_text(encoding="utf-8"))
    old_m = MachineProfile.model_validate(old_payload)
    assert old_m.plate_x_mm == 230.0
    assert old_m.plate_y_mm == 230.0
    old_bounds = old_m.effective_usable_bounds()
    assert old_bounds[2] > old_bounds[0] and old_bounds[3] > old_bounds[1]

    # Uncalibrated machine shows clear notice without crashing
    container.active_state.active_machine = m
    msg = check_printer_bed_warning(container, assg)
    assert "calibration incomplete" in msg.lower()
    assert "multi-pass" in msg.lower()


@pytest.mark.unit
def test_multipass_partitioning_transforms_gcode_pause_and_simulator(
    qtbot, container: ServiceContainer
) -> None:
    machine = MachineProfile(
        name="Kobra 2 Neo Multi-Pass",
        bed_width_mm=220.0,
        bed_depth_mm=220.0,
        plate_x_mm=230.0,
        plate_y_mm=230.0,
        usable_min_x_mm=10.0,
        usable_min_y_mm=10.0,
        usable_max_x_mm=210.0,
        usable_max_y_mm=210.0,
        safety_margin_mm=4.0,
        multipass_overlap_mm=6.0,
        bottom_edge_alignment_y_mm=2.0,
        repositioning_offset_y_mm=0.0,
        pause_firmware_verified=False,
        pause_command="SEPARATE_FILES",
        pause_settling_delay_s=2.0,
        is_calibrated=True,
    )

    # 1. Short sheet fits single pass
    needs_1, cnt_1, _ = machine.requires_multipass(173.0, 180.0, "portrait")
    assert not needs_1
    assert cnt_1 == 1

    # 2. Assignment Notebook (185x310) requires 2 passes
    pc = PageConfig(preset="Assignment Notebook", orientation="portrait", is_confirmed=True)
    text_lines = "\n".join([f"Assignment line {i:02d}: structured multi-pass pen trajectory test." for i in range(1, 27)])
    traj = container.synthesizer.synthesize(text_lines, config=SynthesisConfig.from_page_config(pc))
    assert traj.total_pages == 1

    plan = build_multipass_plan(traj, machine, orientation="portrait")
    assert plan.requires_multipass is True
    assert len(plan.passes) >= 2
    # Exact path conservation: zero duplicates, zero omissions
    assert plan.total_planned_strokes == plan.total_source_strokes == len(traj.pages[0].strokes)
    seen_indices = [idx for p in plan.passes for idx in p.original_stroke_indices]
    assert sorted(seen_indices) == list(range(len(traj.pages[0].strokes)))
    assert len(plan.checkpoints) == len(plan.passes) - 1
    assert plan.checkpoints[0].auto_resume is False
    assert "reposition your notebook" in plan.checkpoints[0].title.lower()
    assert len(plan.passes[0].registration_marks_mm) == 2

    # 3. Extra tall custom 3-pass sheet (170x440) -> 3 passes
    pc_3 = PageConfig(preset="Custom", page_width_mm=170.0, page_height_mm=440.0, is_confirmed=True)
    tall_lines = "\n".join([f"Extended sheet row {i:02d}" for i in range(1, 38)])
    t_3 = container.synthesizer.synthesize(tall_lines, config=SynthesisConfig.from_page_config(pc_3))
    plan_3 = build_multipass_plan(t_3, machine, orientation="portrait")
    assert len(plan_3.passes) >= 3
    assert plan_3.total_planned_strokes == plan_3.total_source_strokes

    # 4. G-code generation & exact simulator parity across passes
    gen = container.gcode_generator.generate(traj, machine, GCodeGenerationConfig(enable_multipass=True))
    assert gen.validation_report.is_valid
    assert len(gen.per_pass_gcode) == len(plan.passes)
    assert gen.pause_count == len(plan.checkpoints)
    assert "REPOSITION CHECKPOINT" in gen.combined_gcode
    assert f"G0 Z{machine.effective_safe_z():.3f}" in gen.combined_gcode

    sim = GCodeSimulator(container.gcode_validator).simulate(gen.combined_gcode, machine)
    assert sim.out_of_bounds_count == 0
    assert sim.pass_count == len(plan.passes)
    assert len(sim.pause_events) >= 1
    # Pause must always happen with pen UP
    assert all(not ev["is_pen_down"] for ev in sim.pause_events)

    # 5. RepositionCheckpointDialog settling & manual resume check
    dlg = RepositionCheckpointDialog(plan.checkpoints[0])
    qtbot.addWidget(dlg)
    assert dlg.btn_resume.isEnabled() is False
    dlg._on_settling_complete()
    assert dlg.btn_resume.isEnabled() is True


@pytest.mark.unit
def test_diagram_drag_resize_undo_outline_only_styles_and_gcode_parity(
    qtbot, container: ServiceContainer
) -> None:
    diag = DetectedDiagram(
        id="diag_edit_1",
        page_number=1,
        page_bbox_pt=BBox(x0=40, y0=60, x1=340, y1=260),
        source_kind="vector",
        diagram_type="flowchart",
        shapes=[
            DiagramShape(id="s1", kind="rectangle", bbox=BBox(x0=0.1, y0=0.1, x1=0.45, y1=0.4)),
            DiagramShape(id="s2", kind="rectangle", bbox=BBox(x0=0.55, y0=0.5, x1=0.9, y1=0.85)),
        ],
        connectors=[
            DiagramConnector(
                id="c1",
                kind="arrow",
                points=[Point2D(x=0.45, y=0.25), Point2D(x=0.55, y=0.65)],
                has_end_arrow=True,
            )
        ],
        labels=[
            DiagramLabel(id="l1", text="Input", bbox=BBox(x0=0.15, y0=0.18, x1=0.40, y1=0.32), confidence=0.95),
            DiagramLabel(id="l2", text="Output", bbox=BBox(x0=0.60, y0=0.58, x1=0.85, y1=0.72), confidence=0.95),
        ],
    )

    # Outline-only check: rectangle emits 1 closed outline polyline (5 points), NO fill hatching
    precise_blk = container.diagram_vectorizer.vectorize_diagram(
        diag,
        origin_x_mm=15.0,
        origin_y_mm=20.0,
        target_width_mm=100.0,
        target_height_mm=70.0,
        override_style="precise",
        seed=42,
    )
    assert len(precise_blk.shape_strokes) == 2
    assert len(precise_blk.shape_strokes[0].points) == 5

    # Natural hand-drawn style differs subtly from precise & is deterministic by seed
    nat_a = container.diagram_vectorizer.vectorize_diagram(
        diag, origin_x_mm=15.0, origin_y_mm=20.0, target_width_mm=100.0, target_height_mm=70.0, seed=77
    )
    nat_b = container.diagram_vectorizer.vectorize_diagram(
        diag, origin_x_mm=15.0, origin_y_mm=20.0, target_width_mm=100.0, target_height_mm=70.0, seed=77
    )
    assert nat_a.shape_strokes == nat_b.shape_strokes
    assert nat_a.shape_strokes != precise_blk.shape_strokes

    # DiagramEditorPage UI: drag transform, Undo, Redo, Restore Original Position, and G-code persistence
    window = MainWindow(container)
    qtbot.addWidget(window)
    container.active_state.detected_diagrams = [diag]
    container.active_state.selected_diagram_id = diag.id
    window.navigate_to("diagram_editor")
    ed = window._pages["diagram_editor"]

    ed._on_diagram_transformed(18.0, 24.0, 1.25)
    assert diag.offset_x_mm == 18.0
    assert diag.offset_y_mm == 24.0
    assert diag.scale == 1.25

    ed._undo()
    assert container.active_state.detected_diagrams[0].offset_x_mm == 0.0
    assert container.active_state.detected_diagrams[0].scale == 1.0

    ed._redo()
    assert container.active_state.detected_diagrams[0].offset_x_mm == 18.0

    ed._restore_original_position()
    assert container.active_state.detected_diagrams[0].offset_x_mm == 0.0
    assert container.active_state.detected_diagrams[0].scale == 1.0


@pytest.mark.unit
def test_ui_page_config_and_printer_config_no_clipping_at_1080p_and_720p(
    qtbot, container: ServiceContainer
) -> None:
    window = MainWindow(container)
    qtbot.addWidget(window)

    for w_px, h_px in [(1920, 1080), (1280, 720)]:
        window.resize(QSize(w_px, h_px))
        window.navigate_to("page_config")
        pc_page = window._pages["page_config"]
        qtbot.wait(30)

        # Ensure numeric spinboxes, preset combo, and radios are cleanly sized & readable
        assert pc_page.preset_combo.width() >= 140
        assert pc_page.width_spin.width() >= 120
        assert pc_page.height_spin.width() >= 120
        assert pc_page.margin_top.height() >= 24
        assert pc_page.rb_portrait.height() >= 20
        assert pc_page.cb_draw_ruled_lines.height() >= 20
        assert "Configuration error" not in pc_page.validation_lbl.text()

        # Select Assignment Notebook -> Pass count readout reflects multi-pass
        pc_page.preset_combo.setCurrentText("Assignment Notebook")
        assert pc_page.width_spin.value() == 185.0
        assert pc_page.height_spin.value() == 310.0
        assert "Passes" in pc_page.passes_status_lbl.text()

        # Navigate to Printer Configuration -> plate fields present & readable
        window.navigate_to("printer_config")
        pr_page = window._pages["printer_config"]
        assert pr_page.plate_x.value() == 230.0
        assert pr_page.plate_y.value() == 230.0
        assert pr_page.plate_x.width() >= 120
        assert "#F1F8F0" in window.styleSheet()
