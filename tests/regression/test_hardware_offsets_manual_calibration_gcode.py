"""Hardware configuration, signed XY/Z pen offsets, manual calibration, and safe pen-plotter G-code tests."""

from __future__ import annotations

import re

import pytest
from PySide6.QtWidgets import QMessageBox

from app.container import ServiceContainer
from core.exceptions import MachineConfigError
from core.gcode.compatibility import evaluate_gcode_compatibility
from core.gcode.models import GCodeGenerationConfig
from core.gcode.validator import GCodeValidator
from core.geometry.transforms import (
    NOMINAL_PEN_OFFSET_X_MM,
    NOMINAL_PEN_OFFSET_Y_MM,
    NOMINAL_PEN_OFFSET_Z_MM,
    OFFSET_CONVENTION,
    check_transformed_carriage_bounds,
    paper_footprint_nozzle_bounds,
    paper_to_nozzle_trajectory_point,
    pen_to_nozzle_carriage_xyz,
)
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile
from ui.windows.main_window import MainWindow


@pytest.mark.unit
def test_nominal_offsets_and_authoritative_coordinate_transform() -> None:
    m = MachineProfile(name="Kobra Nominal Test")
    assert m.model_name == "Anycubic Kobra 2 Neo"
    assert OFFSET_CONVENTION == "pen_tip_relative_to_nozzle"
    assert m.pen_offset_x_mm == pytest.approx(NOMINAL_PEN_OFFSET_X_MM)
    assert NOMINAL_PEN_OFFSET_X_MM == pytest.approx(65.0)
    assert m.pen_offset_y_mm == pytest.approx(NOMINAL_PEN_OFFSET_Y_MM)
    assert NOMINAL_PEN_OFFSET_Y_MM == pytest.approx(0.0)
    assert m.pen_offset_z_mm == pytest.approx(NOMINAL_PEN_OFFSET_Z_MM)
    assert NOMINAL_PEN_OFFSET_Z_MM == pytest.approx(-10.0)
    assert not m.is_calibrated  # Initial reference values are never marked permanently calibrated

    # Sign convention check:
    # Target pen tip at bed (150.0, 90.0, 14.0) with offset (+65.0, 0.0, -10.0) ->
    # Nozzle carriage commands (85.0, 90.0, 24.0) and nozzle clearance over 14.0mm paper = 10.0 mm
    pt = pen_to_nozzle_carriage_xyz(
        150.0,
        90.0,
        14.0,
        offset_x_mm=65.0,
        offset_y_mm=0.0,
        offset_z_mm=-10.0,
        paper_surface_z_mm=14.0,
    )
    assert pt.nozzle_x_mm == pytest.approx(85.0)
    assert pt.nozzle_y_mm == pytest.approx(90.0)
    assert pt.nozzle_z_mm == pytest.approx(24.0)
    assert pt.nozzle_clearance_over_paper_mm == pytest.approx(10.0)

    bounds = m.effective_usable_bounds()
    ok, _ = check_transformed_carriage_bounds(
        pt,
        bed_width_mm=m.bed_width_mm,
        bed_depth_mm=m.bed_depth_mm,
        usable_bounds=bounds,
    )
    assert ok

    # Paper-space -> carriage-space trajectory transform accounts for notebook thickness + Z offset
    traj_pt = paper_to_nozzle_trajectory_point(
        20.0,
        30.0,
        0.0,
        paper_width_mm=148.0,
        paper_height_mm=200.0,
        origin_x_mm=75.0,
        origin_y_mm=10.0,
        paper_surface_reference_mm=2.0,
        notebook_thickness_mm=14.0,
        pen_offset_x_mm=65.0,
        pen_offset_y_mm=0.0,
        pen_offset_z_mm=-10.0,
    )
    assert traj_pt.nozzle_x_mm == pytest.approx(30.0)  # (75 + 20) - 65
    assert traj_pt.nozzle_y_mm == pytest.approx(180.0)  # 10 + (200 - 30)
    assert traj_pt.nozzle_z_mm == pytest.approx(26.0)  # (2 + 14) - (-10)
    assert traj_pt.nozzle_clearance_over_paper_mm == pytest.approx(10.0)

    # Footprint bounds check catches negative carriage X when origin_x is too far left for +65 offset
    bad_bounds = paper_footprint_nozzle_bounds(
        paper_width_mm=148.0,
        paper_height_mm=200.0,
        origin_x_mm=20.0,
        origin_y_mm=10.0,
        pen_offset_x_mm=65.0,
        pen_offset_y_mm=0.0,
    )
    assert bad_bounds[0] == pytest.approx(-45.0)


@pytest.mark.unit
def test_manual_calibration_saves_without_auto_probe_and_blocks_unsafe_offsets(
    qtbot, container: ServiceContainer, monkeypatch
) -> None:
    window = MainWindow(container)
    qtbot.addWidget(window)
    window.navigate_to("calibration")
    cal_page = window._pages["calibration"]

    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **kw: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    # Set manually measured offsets and 14mm notebook + 10.5mm nozzle clearance
    cal_page.cal_off_x.setValue(66.5)
    cal_page.cal_off_y.setValue(-1.5)
    cal_page.cal_off_z.setValue(-10.5)
    cal_page.cal_surface_ref.setValue(2.0)
    cal_page.cal_nb_thick.setValue(14.0)
    cal_page.cal_plate_thick.setValue(0.0)
    cal_page.cal_z_down.setValue(26.5)  # 2.0 + 14.0 + 10.5 clearance
    cal_page.cal_z_up.setValue(31.5)
    cal_page.cal_safe_z.setValue(38.5)
    cal_page.cal_origin_x.setValue(76.5)
    cal_page.cal_origin_y.setValue(10.0)
    cal_page.cb_notebook_installed.setChecked(True)
    cal_page.cb_verified.setChecked(True)

    cal_page._save_calibration_record()

    saved = container.active_state.active_machine
    assert saved is not None
    assert saved.is_calibrated
    assert saved.paper_surface.calibration_method == "manual"
    assert saved.paper_surface.is_calibrated
    assert saved.pen_offset_x_mm == pytest.approx(66.5)
    assert saved.pen_offset_y_mm == pytest.approx(-1.5)
    assert saved.pen_offset_z_mm == pytest.approx(-10.5)
    assert saved.paper_surface_reference_mm == pytest.approx(2.0)
    assert saved.effective_z_pen_down() == pytest.approx(26.5)
    assert saved.paper_surface.nozzle_clearance_over_paper_at_pen_down_mm() == pytest.approx(10.5)

    # Check delta vs nominal helper used in PrinterConfigPage
    window.navigate_to("printer_config")
    p_page = window._pages["printer_config"]
    assert "Δ +1.5" in p_page.delta_summary_lbl.text()
    assert "Δ -1.5" in p_page.delta_summary_lbl.text()

    # Check manual test positions produce valid, heater-free, G29-free test G-code
    validator = GCodeValidator()
    for pos in ("paper_origin", "paper_center", "perimeter_corners", "pen_up_clearance", "pen_contact_jog", "safe_small_pattern"):
        op = container.calibration_service.generate_manual_test_position(saved, pos)
        rep = validator.validate(op.gcode_text, saved)
        assert rep.is_valid, f"{pos} failed validation: {rep.errors}"
        assert "M104" not in op.gcode_text
        assert "M140" not in op.gcode_text
        assert "G29" not in op.gcode_text
        assert "G28 X Y Z" not in op.gcode_text

    # Unsafe offset / <10mm clearance must be rejected by save_manual_calibration
    with pytest.raises(MachineConfigError):
        saved.paper_surface.save_manual_calibration(
            paper_surface_reference_mm=0.0,
            notebook_thickness_mm=14.0,
            pen_offset_z_mm=2.0,  # positive = nozzle below pen!
            pen_contact_z_mm=12.0,
            pen_up_z_mm=17.0,
            safe_travel_z_mm=25.0,
        )
    with pytest.raises(MachineConfigError):
        saved.paper_surface.save_manual_calibration(
            paper_surface_reference_mm=0.0,
            notebook_thickness_mm=14.0,
            pen_offset_z_mm=-6.0,  # < 10 mm clearance!
            pen_contact_z_mm=20.0,
            pen_up_z_mm=25.0,
            safe_travel_z_mm=32.0,
        )


@pytest.mark.regression
def test_10_point_export_readiness_gcode_offsets_and_notebook_presets(container: ServiceContainer) -> None:
    st = container.active_state
    base = st.active_machine
    assert base is not None

    ps_cal = base.paper_surface.save_manual_calibration(
        paper_surface_reference_mm=0.0,
        notebook_thickness_mm=14.0,
        pen_offset_z_mm=-10.5,
        pen_contact_z_mm=24.5,
        pen_up_z_mm=29.5,
        safe_travel_z_mm=36.5,
        notebook_installed=True,
        notebook_preset_name="Record Notebook",
    )
    m = base.model_copy(
        update={
            "is_calibrated": True,
            "origin_x_mm": 75.0,
            "origin_y_mm": 10.0,
            "pen_offset_x_mm": 65.0,
            "pen_offset_y_mm": 0.0,
            "pen_offset_z_mm": -10.5,
            "paper_surface_reference_mm": 0.0,
            "z_pen_down_mm": 24.5,
            "z_pen_up_mm": 29.5,
            "safe_z_mm": 36.5,
            "paper_width_mm": 173.0,
            "paper_height_mm": 210.0,
            "paper_surface": ps_cal,
        }
    )

    pc_rec = PageConfig(preset="Record Notebook", notebook_thickness_mm=14.0, is_confirmed=True)
    assert pc_rec.effective_dimensions() == pytest.approx((173.0, 210.0))

    traj = container.synthesizer.synthesize(
        "Side-clamp pen offset +65mm verification line.",
        config=SynthesisConfig.from_page_config(pc_rec),
    )
    gen = container.gcode_generator.generate(traj, m, GCodeGenerationConfig())
    assert gen.validation_report.is_valid, gen.validation_report.errors

    # Verify XYZ only: zero E, zero M104/M109/M140/M190, zero G29, zero bare G28 / G28 Z
    assert re.search(r"(?m)^[^;]*\bE[-+]?\d", gen.combined_gcode) is None
    for forbidden in ("M104", "M109", "M140", "M190", "G29", "M420", "G28 Z"):
        assert forbidden not in gen.combined_gcode
    assert re.search(r"(?m)^[^;]*\bG28\s*(?:;|$)", gen.combined_gcode) is None
    assert "G28 X Y" in gen.combined_gcode
    # Verify X carriage coords are shifted leftward by 65mm vs pen coordinates [75+12 ..]
    assert gen.validation_report.min_x_seen is not None and gen.validation_report.min_x_seen >= 10.0
    assert gen.validation_report.max_x_seen is not None and gen.validation_report.max_x_seen <= 210.0

    # All 10 export readiness checks pass on calibrated setup
    validator = GCodeValidator()
    ready, reasons = validator.validate_export_readiness(
        gen.combined_gcode,
        m,
        paper_width_mm=173.0,
        paper_height_mm=210.0,
        orientation="portrait",
        is_multipass=bool(gen.multipass_plan.get("requires_multipass") or gen.pass_count > gen.page_count),
    )
    assert ready, reasons

    compat = evaluate_gcode_compatibility(gen.combined_gcode, m, validation_report=gen.validation_report)
    assert compat.heaters_verified_off
    assert compat.hardware_execution_ready

    # Failing conditions block export cleanly:
    uncal_m = m.model_copy(update={"is_calibrated": False})
    ok_u, r_u = validator.validate_export_readiness(gen.combined_gcode, uncal_m)
    assert not ok_u and any("Manual calibration is incomplete" in r for r in r_u)

    oob_m = m.model_copy(update={"origin_x_mm": 10.0})  # 10 - 65 = -55 out of bed!
    ok_oob, r_oob = validator.validate_export_readiness(gen.combined_gcode, oob_m)
    assert not ok_oob and any("exceeds usable printer limits" in r for r in r_oob)

    # Assignment notebook multi-pass preserves 3-second boundary wait G4 P3000 + safe XY homing + repositioning workflow
    pc_assign = PageConfig(preset="Assignment Notebook", notebook_thickness_mm=14.0, is_confirmed=True)
    assert pc_assign.effective_dimensions() == pytest.approx((185.0, 310.0))
    long_txt = "\n".join(f"Assignment Notebook line {i:02d}: Y-boundary pause check." for i in range(1, 28))
    mp_traj = container.synthesizer.synthesize(long_txt, config=SynthesisConfig.from_page_config(pc_assign))
    mp_gen = container.gcode_generator.generate(mp_traj, m, GCodeGenerationConfig(enable_multipass=True))
    assert mp_gen.validation_report.is_valid
    assert mp_gen.pass_count >= 2
    assert "G4 P3000" in mp_gen.combined_gcode
    assert "G28 X Y" in mp_gen.combined_gcode
