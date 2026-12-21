"""Regression tests for simplified pen-plotter workflow, height compensation, multi-page pauses, and preview parity."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QSize
from PySide6.QtWidgets import QMessageBox

from app.config import AppConfig
from app.container import ServiceContainer
from core.exceptions import SynthesisError
from core.gcode.generator import GCodeGenerationError
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import DocumentTrajectories, Point2D, VectorStroke
from core.geometry.transforms import compute_height_compensation_z
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.calibration import CalibrationService
from core.printer.machine_profile import MachineConfigError, MachineProfile
from core.simulation.simulator import (
    GCodeSimulator,
    extract_gcode_strokes_in_page_coords,
    inspect_page_printable_bounds,
)
from ui.generation_helper import generate_trajectories_sync
from ui.windows.main_window import MainWindow


@pytest.mark.regression
def test_persistent_profile_reused_across_book_thicknesses_without_recalibration(tmp_path: Path) -> None:
    cfg1 = AppConfig(workspace_root=tmp_path / "persist_ws", random_seed=42)
    c1 = ServiceContainer(cfg1)
    try:
        custom = MachineProfile(
            name="Kobra 2 Neo Persistent Plotter",
            pen_offset_x_mm=65.0,
            pen_offset_y_mm=0.0,
            pen_offset_z_mm=-11.2,
            pen_lift_height_mm=6.0,
            safe_travel_lift_mm=14.0,
            writing_pressure_offset_mm=-0.15,
            pause_command="M25",
            pause_firmware_verified=True,
            vertical_offset_verified=False,
            is_calibrated=False,
        )
        mid = c1.save_machine_profile(custom)
    finally:
        c1.shutdown()

    # Reload into a fresh container and generate across multiple book thicknesses without recalibrating
    cfg2 = AppConfig(workspace_root=tmp_path / "persist_ws", random_seed=42)
    c2 = ServiceContainer(cfg2)
    try:
        reloaded = next((r for r in c2.repo.list_machine_profiles() if r.id == mid), None)
        assert reloaded is not None
        loaded = MachineProfile.model_validate_json(reloaded.config_json)
        assert loaded.pen_offset_z_mm == pytest.approx(-11.2)
        assert loaded.pen_lift_height_mm == pytest.approx(6.0)
        assert loaded.safe_travel_lift_mm == pytest.approx(14.0)
        assert loaded.writing_pressure_offset_mm == pytest.approx(-0.15)
        assert loaded.pause_command == "M25"
        assert loaded.pause_firmware_verified is True

        synth = c2.synthesizer.synthesize("Persistent profile plot test.", config=SynthesisConfig())
        for thick, exp_down in [(0.0, 11.05), (8.0, 19.05), (18.5, 29.55)]:
            gen = c2.gcode_generator.generate(
                synth,
                loaded,
                GCodeGenerationConfig(book_thickness_mm=thick),
            )
            assert gen.validation_report.is_valid
            zp = gen.z_profiles_by_page[0]
            assert zp["pen_down_z_mm"] == pytest.approx(exp_down, abs=1e-3)
            assert zp["pen_up_z_mm"] == pytest.approx(exp_down + 6.0, abs=1e-3)
            assert zp["safe_travel_z_mm"] == pytest.approx(exp_down + 14.0, abs=1e-3)
            assert f"G1 Z{exp_down:.3f}" in gen.combined_gcode
            assert f"G0 Z{exp_down + 6.0:.3f}" in gen.combined_gcode
            assert "M104" not in gen.combined_gcode
            assert "G29" not in gen.combined_gcode
    finally:
        c2.shutdown()


@pytest.mark.regression
def test_height_compensation_geometry_and_invalid_configs_rejected(container: ServiceContainer) -> None:
    prof = compute_height_compensation_z(
        reference_z_mm=0.0,
        plate_stack_mm=2.0,
        book_thickness_mm=10.0,
        pen_offset_z_mm=-10.0,
        writing_pressure_offset_mm=-0.2,
        pen_lift_height_mm=5.0,
        safe_travel_lift_mm=12.0,
    )
    assert prof.surface_z_mm == pytest.approx(12.0)
    assert prof.pen_down_z_mm == pytest.approx(21.8)
    assert prof.pen_up_z_mm == pytest.approx(26.8)
    assert prof.safe_travel_z_mm == pytest.approx(33.8)
    assert prof.nozzle_clearance_mm == pytest.approx(9.8)

    # Invalid negative book thickness
    with pytest.raises(ValueError, match="negative"):
        compute_height_compensation_z(book_thickness_mm=-2.0)

    # Invalid positive pen offset (nozzle below pen tip)
    with pytest.raises(ValueError, match="below nozzle tip"):
        compute_height_compensation_z(book_thickness_mm=10.0, pen_offset_z_mm=1.0)

    # Too thin vertical extension -> nozzle collision hazard
    with pytest.raises(ValueError, match="colliding"):
        compute_height_compensation_z(book_thickness_mm=5.0, pen_offset_z_mm=-1.5)

    # Book too thick exceeds Z max limit
    with pytest.raises(ValueError, match="exceeds printer Z limit"):
        compute_height_compensation_z(book_thickness_mm=245.0, max_z_mm=250.0)

    # Empty document / empty trajectories rejected cleanly
    with pytest.raises(SynthesisError):
        container.synthesizer.synthesize("   ", config=SynthesisConfig())
    empty_traj = DocumentTrajectories(pages=[], profile_name="Test")
    m = MachineProfile(name="Empty Test")
    with pytest.raises(GCodeGenerationError, match="empty"):
        container.gcode_generator.generate(empty_traj, m)


@pytest.mark.regression
def test_page_turn_thickness_delta_and_per_page_z(container: ServiceContainer) -> None:
    lines = "\n".join(f"Page turn height compensation line {i:02d}." for i in range(1, 55))
    pc = PageConfig(
        preset="A5",
        notebook_thickness_mm=12.0,
        page_turn_thickness_delta_mm=-0.5,
        per_page_thickness_mm={2: 14.0},
        is_confirmed=True,
    )
    assert pc.book_thickness_for_page(0) == pytest.approx(12.0)
    assert pc.book_thickness_for_page(1) == pytest.approx(11.5)
    assert pc.book_thickness_for_page(2) == pytest.approx(14.0)

    traj = container.synthesizer.synthesize(lines, config=SynthesisConfig.from_page_config(pc))
    assert traj.total_pages >= 3

    machine = MachineProfile(
        name="Kobra Page Delta",
        pen_offset_z_mm=-10.0,
        pen_lift_height_mm=5.0,
        safe_travel_lift_mm=12.0,
        pause_command="M25",
        pause_firmware_verified=True,
    )
    cfg = GCodeGenerationConfig(
        orientation="portrait",
        book_thickness_mm=pc.book_thickness_mm,
        page_turn_thickness_delta_mm=pc.page_turn_thickness_delta_mm,
        per_page_thickness_mm=dict(pc.per_page_thickness_mm),
    )
    gen = container.gcode_generator.generate(traj, machine, cfg)
    assert gen.validation_report.is_valid
    assert gen.z_profiles_by_page[0]["pen_down_z_mm"] == pytest.approx(22.0)
    assert gen.z_profiles_by_page[1]["pen_down_z_mm"] == pytest.approx(21.5)
    assert gen.z_profiles_by_page[2]["pen_down_z_mm"] == pytest.approx(24.0)
    assert "G1 Z22.000" in gen.per_page_gcode[0]
    assert "G1 Z21.500" in gen.per_page_gcode[1]
    assert "G1 Z24.000" in gen.per_page_gcode[2]

    sim = GCodeSimulator(container.gcode_validator).simulate(gen.combined_gcode, machine)
    assert sim.out_of_bounds_count == 0
    assert sim.page_count == traj.total_pages


@pytest.mark.regression
@pytest.mark.parametrize("orientation", ["portrait", "landscape"])
def test_preview_to_gcode_stroke_correspondence_and_overflow_warnings(
    container: ServiceContainer,
    orientation: str,
) -> None:
    pc = PageConfig(
        preset="Custom",
        page_width_mm=140.0,
        page_height_mm=170.0,
        orientation=orientation,  # type: ignore[arg-type]
        notebook_thickness_mm=4.0,
        is_confirmed=True,
    )
    traj = container.synthesizer.synthesize("Hello orientation & preview match!", config=SynthesisConfig.from_page_config(pc))
    page = traj.pages[0]

    machine = MachineProfile(
        name="Correspondence Plotter",
        usable_min_x_mm=10.0,
        usable_min_y_mm=10.0,
        usable_max_x_mm=210.0,
        usable_max_y_mm=210.0,
        origin_x_mm=80.0,
        origin_y_mm=15.0,
        pen_offset_x_mm=65.0,
        pen_offset_y_mm=0.0,
        pen_offset_z_mm=-10.0,
        safety_margin_mm=2.0,
    )
    # Round-trip correspondence between page trajectories and generated G-code pen-down strokes
    fits, msg = machine.paper_fits_usable_area(
        orientation=orientation,
        paper_width_mm=page.width_mm,
        paper_height_mm=page.height_mm,
    )
    assert fits, msg
    rep = inspect_page_printable_bounds(page, machine, orientation=orientation, enable_multipass=True)
    assert not rep.has_overflow

    gen = container.gcode_generator.generate(
        traj,
        machine,
        GCodeGenerationConfig(orientation=orientation, book_thickness_mm=4.0),  # type: ignore[arg-type]
    )
    assert gen.validation_report.is_valid
    extracted = extract_gcode_strokes_in_page_coords(
        gen.combined_gcode,
        machine,
        page_width_mm=page.width_mm,
        page_height_mm=page.height_mm,
        orientation=orientation,
    )
    orig_strokes = [s for s in page.strokes if len(s.points) >= 2]
    assert len(extracted) == len(orig_strokes)
    for ext_pts, orig_st in zip(extracted, orig_strokes):
        assert ext_pts[0].x == pytest.approx(orig_st.points[0].x, abs=0.05)
        assert ext_pts[0].y == pytest.approx(orig_st.points[0].y, abs=0.05)
        assert ext_pts[-1].x == pytest.approx(orig_st.points[-1].x, abs=0.05)
        assert ext_pts[-1].y == pytest.approx(orig_st.points[-1].y, abs=0.05)

    # Adding an out-of-bounds stroke triggers explicit overflow detection in preview bounds check
    bad_page = page.model_copy(
        update={
            "strokes": [
                *page.strokes,
                VectorStroke(points=[Point2D(x=-10.0, y=20.0), Point2D(x=page.width_mm + 25.0, y=20.0)]),
            ]
        }
    )
    bad_rep = inspect_page_printable_bounds(bad_page, machine, orientation=orientation)
    assert bad_rep.has_overflow is True
    assert (len(bad_page.strokes) - 1) in bad_rep.out_of_bounds_stroke_indices
    assert bad_rep.warnings


@pytest.mark.regression
@pytest.mark.parametrize(
    "pause_cmd,verified,expect_cmd_emitted",
    [
        ("M25", True, True),
        ("M0", True, True),
        ("SEPARATE_FILES", False, False),
    ],
)
def test_multipage_pause_resume_and_coordinate_accuracy(
    container: ServiceContainer,
    pause_cmd: str,
    verified: bool,
    expect_cmd_emitted: bool,
) -> None:
    lines = "\n".join(f"Page boundary test line {i:02d}: turn sheet smoothly." for i in range(1, 38))
    pc = PageConfig(preset="A5", notebook_thickness_mm=6.0, is_confirmed=True)
    traj = container.synthesizer.synthesize(lines, config=SynthesisConfig.from_page_config(pc))
    assert traj.total_pages >= 2

    machine = MachineProfile(
        name="Pause Mode Tester",
        usable_min_y_mm=0.0,
        usable_max_y_mm=220.0,
        origin_y_mm=5.0,
        pause_command=pause_cmd,  # type: ignore[arg-type]
        pause_firmware_verified=verified,
    )
    cfg = GCodeGenerationConfig(book_thickness_mm=6.0, include_page_pause=True)
    gen = container.gcode_generator.generate(traj, machine, cfg)
    assert gen.validation_report.is_valid
    assert gen.pause_count >= 1
    assert gen.pause_command_used == pause_cmd
    assert "PAGE TURN CHECKPOINT" in gen.combined_gcode
    assert "M117 Next: Page 2" in gen.combined_gcode
    assert "G4 P3000" in gen.combined_gcode
    assert "G28 X Y" in gen.combined_gcode
    assert "G4 P40" in gen.combined_gcode

    non_comment_lines = [ln.split(";", 1)[0].strip() for ln in gen.combined_gcode.splitlines() if ln.split(";", 1)[0].strip()]
    if expect_cmd_emitted:
        assert pause_cmd in non_comment_lines
        p_idx = non_comment_lines.index(pause_cmd)
        # Verify safe Z lift, M400, XY homing, 3s dwell precede pause, and G21/G90 + safe Z follow resume
        pre = non_comment_lines[max(0, p_idx - 7):p_idx]
        post = non_comment_lines[p_idx + 1:p_idx + 5]
        assert any("Z28.000" in c for c in pre)
        assert "M400" in pre
        assert "G28 X Y" in pre
        assert "G4 P3000" in pre
        assert "G21" in post and "G90" in post
        assert any("Z28.000" in c for c in post)
    else:
        assert "M0" not in non_comment_lines
        assert "M25" not in non_comment_lines
        assert "G4 P3000" in non_comment_lines
        assert "G28 X Y" in non_comment_lines

    # Verify Page 2 strokes after resume inside combined G-code AND standalone per-page file retain exact coordinates
    p2_combined = extract_gcode_strokes_in_page_coords(
        gen.combined_gcode,
        machine,
        page_width_mm=traj.pages[1].width_mm,
        page_height_mm=traj.pages[1].height_mm,
        orientation="portrait",
        page_index=1,
    )
    p2_standalone = extract_gcode_strokes_in_page_coords(
        gen.per_page_gcode[1],
        machine,
        page_width_mm=traj.pages[1].width_mm,
        page_height_mm=traj.pages[1].height_mm,
        orientation="portrait",
        page_index=0,
    )
    p2_orig = [s for s in traj.pages[1].strokes if len(s.points) >= 2]
    for extracted_set in (p2_combined, p2_standalone):
        # Touching zero-gap strokes at identical endpoints produce zero-XY pen lifts in SimSegment
        assert abs(len(extracted_set) - len(p2_orig)) <= 2
        assert extracted_set[0][0].x == pytest.approx(p2_orig[0].points[0].x, abs=0.05)
        assert extracted_set[0][0].y == pytest.approx(p2_orig[0].points[0].y, abs=0.05)
        mid_i = min(len(extracted_set) // 2, len(p2_orig) // 2)
        assert extracted_set[mid_i][0].x == pytest.approx(p2_orig[mid_i].points[0].x, abs=0.5)
        assert extracted_set[-1][-1].x == pytest.approx(p2_orig[-1].points[-1].x, abs=0.05)
        assert extracted_set[-1][-1].y == pytest.approx(p2_orig[-1].points[-1].y, abs=0.05)

    # Verify one-time pause/resume firmware test generator works cleanly
    test_op = CalibrationService().generate_pause_resume_test(machine, pause_command="M25")
    assert "M25" in test_op.gcode_text
    assert container.gcode_validator.validate(test_op.gcode_text, machine, book_thickness_mm=0.0).is_valid


@pytest.mark.regression
def test_ui_normal_workflow_hides_calibration_and_requires_preview_approval(
    qtbot,
    container: ServiceContainer,
    monkeypatch,
) -> None:
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: QMessageBox.StandardButton.Yes)
    window = MainWindow(container)
    qtbot.addWidget(window)
    window.resize(QSize(1280, 760))
    window.show()

    # Normal statusbar shows persistent printer & book thickness, not "Uncalibrated"
    assert "Uncalibrated" not in window._context_lbl.text()
    assert "Anycubic Kobra 2 Neo" in window._context_lbl.text()

    # Enter text -> set book thickness & landscape orientation on Page Config -> Preview -> Approve -> Export
    st = container.active_state
    st.document_text = "Simplified pen plotter workflow validation document."

    window.navigate_to("page_config")
    pc_page = window._pages["page_config"]
    pc_page.preset_combo.setCurrentText("A5")
    pc_page.notebook_thickness_spin.setValue(16.5)
    pc_page.page_turn_delta_spin.setValue(-0.2)
    pc_page.rb_landscape.setChecked(True)

    assert "16.5" in pc_page.z_effect_lbl.text()
    assert "Pen Down" in pc_page.z_effect_lbl.text()
    assert not hasattr(pc_page, "paper_surface_widget")

    st.page_config = pc_page.build_page_config().model_copy(update={"is_confirmed": True})
    doc, traj = generate_trajectories_sync(container)
    st.drawing_document = doc
    st.trajectories = traj

    window.navigate_to("handwriting_preview")
    hp_page = window._pages["handwriting_preview"]
    assert not st.preview_approved
    assert "Pending Approval" in hp_page.approval_status_lbl.text()

    # G-code generator disables Export until preview is approved and hides hardware calibration widget
    window.navigate_to("gcode_generator")
    g_page = window._pages["gcode_generator"]
    assert not hasattr(g_page, "paper_surface_widget")
    gen = container.gcode_generator.generate(
        st.trajectories,
        st.active_machine,
        GCodeGenerationConfig(
            orientation=st.page_config.orientation,
            book_thickness_mm=st.page_config.book_thickness_mm,
            page_turn_thickness_delta_mm=st.page_config.page_turn_thickness_delta_mm,
        ),
    )
    st.generated_gcode = gen
    st.gcode_outdated = False
    g_page.on_activated()
    assert not g_page.export_btn.isEnabled()
    assert g_page.approval_bar.isVisible()

    # Approve on Handwriting Preview -> unlocks export without repeating calibration
    window.navigate_to("handwriting_preview")
    assert hp_page.approve_preview() is True
    assert st.preview_approved is True
    assert "APPROVED" in hp_page.approval_status_lbl.text()

    window.navigate_to("gcode_generator")
    assert g_page.export_btn.isEnabled()
    assert not g_page.approval_bar.isVisible()

    # Changing book thickness invalidates both G-code outdated flag and preview approval
    window.navigate_to("page_config")
    pc_page.notebook_thickness_spin.setValue(20.0)
    assert st.preview_approved is False
    assert st.gcode_outdated is True
