"""Hardware Z-axis safety, Paper Surface Calibration Wizard, preflight gate, and handwrite_job.gcode regression tests."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QMessageBox

from app.container import ServiceContainer
from core.exceptions import GCodeGenerationError, MachineConfigError
from core.gcode.models import GCodeGenerationConfig
from core.gcode.validator import GCodeValidator
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.calibration import CalibrationService
from core.printer.machine_profile import MachineProfile
from core.printer.paper_surface_calibration import PaperSurfaceCalibration, build_preflight_checklist
from core.simulation.simulator import GCodeSimulator
from ui.dialogs.confirm_dialog import HardwarePreflightDialog
from ui.dialogs.paper_surface_wizard import PaperSurfaceZCalibrationWizard
from ui.windows.main_window import MainWindow


UPLOADED_UNSAFE_HANDWRITE_JOB_GCODE = """\
; HandWrite Studio - Validated Pen Plotting G-Code
; Target Machine: Anycubic Kobra 2 Neo (Uncalibrated Template)
; Calibrated: NO (VERIFY BEFORE PRINTING)
; Profile: Default Parametric Style | Seed: 42 | Pages: 1
; Units: Millimeters (G21) | Positioning: Absolute (G90) | Heating/Extrusion: DISABLED
G21 ; Set units to millimeters
G90 ; Absolute positioning
G28 X Y Z ; Home axes (confirm pen mount clears clips)
G0 Z15.000 F600 ; Lift to safe Z travel height
G0 Z6.000 F600 ; Ensure pen is lifted before page start
G0 X32.000 Y180.000 F3600
G1 Z1.600 F600
G1 X45.000 Y180.000 F1500
G0 Z6.000 F600
G0 Z15.000 F600 ; Lift pen to safe Z height
G0 X10.000 Y200.000 F3000 ; Present paper forward
M84 ; Disable stepper motors
"""


def _make_calibrated_notebook_machine(
    *,
    notebook_mm: float = 14.0,
    plate_mm: float = 2.0,
    spacer_mm: float = 0.0,
    tip_offset_mm: float = 10.5,
    pen_down_offset_mm: float = -0.3,
    pen_up_clearance_mm: float = 5.0,
    safe_clearance_mm: float = 12.0,
    allow_xy_homing: bool = False,
) -> MachineProfile:
    measured_surface = plate_mm + spacer_mm + notebook_mm
    contact_z = measured_surface + tip_offset_mm
    eff_down = contact_z + pen_down_offset_mm
    pen_up_z = round(eff_down + pen_up_clearance_mm, 3)
    safe_z = round(eff_down + safe_clearance_mm, 3)
    ps = PaperSurfaceCalibration(
        surface_mode="raised_notebook",
        notebook_installed=True,
        bare_bed_z_reference_mm=0.0,
        bare_bed_reference_valid=True,
        notebook_thickness_mm=notebook_mm,
        plate_thickness_mm=plate_mm,
        spacer_thickness_mm=spacer_mm,
        measured_paper_surface_z_mm=measured_surface,
        nozzle_to_pen_z_offset_mm=tip_offset_mm,
        min_nozzle_clearance_mm=10.0,
        pen_tip_offset_mm=0.0,
        pen_mount_type="spring_loaded",
        pen_down_contact_offset_mm=pen_down_offset_mm,
        pen_contact_z_mm=contact_z,
        pen_up_clearance_mm=pen_up_clearance_mm,
        pen_up_z_mm=pen_up_z,
        safe_travel_clearance_mm=safe_clearance_mm,
        safe_travel_z_mm=safe_z,
        allow_xy_homing_with_notebook=allow_xy_homing,
        calibrated_stack_total_mm=plate_mm + spacer_mm + notebook_mm,
        is_calibrated=True,
        calibration_confirmed=True,
        calibrated_at="2026-12-08T12:30:00Z",
    )
    return MachineProfile(
        name=f"Kobra 2 Neo ({notebook_mm:.0f}mm Notebook)",
        is_calibrated=True,
        paper_surface=ps,
        z_pen_down_mm=eff_down,
        z_pen_up_mm=pen_up_z,
        safe_z_mm=safe_z,
    )


@pytest.mark.regression
def test_uploaded_unsafe_handwrite_job_gcode_rejected_for_14mm_notebook() -> None:
    validator = GCodeValidator()

    # Case A: Uncalibrated template with 14mm notebook STILL blocks unsafe bare-bed Z homing & pen plunge
    uncal_machine = MachineProfile(
        name="Uncalibrated 14mm Notebook",
        is_calibrated=False,
        paper_surface=PaperSurfaceCalibration(
            surface_mode="raised_notebook",
            notebook_installed=True,
            notebook_thickness_mm=14.0,
            is_calibrated=False,
        ),
    )
    rep_uncal = validator.validate(UPLOADED_UNSAFE_HANDWRITE_JOB_GCODE, uncal_machine)
    assert not rep_uncal.is_valid
    err_codes = {e.code for e in rep_uncal.errors}
    warn_codes = {w.code for w in rep_uncal.warnings}
    assert "MACHINE_UNCALIBRATED" in warn_codes
    assert "UNSAFE_Z_HOMING_WITH_NOTEBOOK" in err_codes
    assert "PEN_BELOW_PAPER_SURFACE" in err_codes
    assert "PEN_UP_BELOW_SURFACE" in err_codes

    # Case B: Properly calibrated 14mm notebook + 2mm plate ALSO rejects legacy bare-bed G-code
    cal_machine = _make_calibrated_notebook_machine(notebook_mm=14.0, plate_mm=2.0, tip_offset_mm=10.5)
    rep_cal = validator.validate(UPLOADED_UNSAFE_HANDWRITE_JOB_GCODE, cal_machine)
    assert not rep_cal.is_valid
    cal_codes = {e.code for e in rep_cal.errors}
    assert "UNSAFE_Z_HOMING_WITH_NOTEBOOK" in cal_codes
    assert "PEN_BELOW_PAPER_SURFACE" in cal_codes
    assert "PEN_UP_BELOW_SURFACE" in cal_codes
    assert "INSUFFICIENT_SAFE_TRAVEL" in cal_codes


@pytest.mark.unit
@pytest.mark.parametrize("notebook_mm,plate_mm", [(6.0, 0.0), (14.0, 2.0), (22.0, 3.5)])
def test_multiple_notebook_and_plate_heights_z_conversion_and_gcode(
    container: ServiceContainer, notebook_mm: float, plate_mm: float
) -> None:
    machine = _make_calibrated_notebook_machine(
        notebook_mm=notebook_mm,
        plate_mm=plate_mm,
        spacer_mm=1.0,
        tip_offset_mm=10.5,
        pen_down_offset_mm=-0.2,
        pen_up_clearance_mm=5.5,
        safe_clearance_mm=14.0,
    )
    ps = machine.paper_surface
    expected_down = round((plate_mm + 1.0 + notebook_mm + 10.5) - 0.2, 3)
    expected_up = round(expected_down + 5.5, 3)
    expected_safe = round(expected_down + 14.0, 3)

    assert ps.to_machine_z(0.0) == pytest.approx(expected_down)
    assert ps.to_machine_z(ps.pen_up_clearance_mm) == pytest.approx(expected_up)
    assert ps.to_machine_z(ps.safe_travel_clearance_mm) == pytest.approx(expected_safe)
    assert machine.effective_z_pen_down() == pytest.approx(expected_down)
    assert machine.effective_z_pen_up() == pytest.approx(expected_up)
    assert machine.effective_safe_z() == pytest.approx(expected_safe)

    # Verify generated G-code startup, writing strokes, end park, and multi-pass Z safety
    pc = PageConfig(preset="Assignment Notebook", is_confirmed=True)
    lines = "\n".join([f"Safety row {i:02d}: test raised Z calibration." for i in range(1, 27)])
    traj = container.synthesizer.synthesize(lines, config=SynthesisConfig.from_page_config(pc))
    gen = container.gcode_generator.generate(traj, machine, GCodeGenerationConfig(enable_multipass=True))
    assert gen.validation_report.is_valid
    assert gen.pass_count >= 2
    assert f"G1 Z{expected_down:.3f}" in gen.combined_gcode
    assert f"G0 Z{expected_up:.3f}" in gen.combined_gcode
    assert f"G0 Z{expected_safe:.3f}" in gen.combined_gcode
    # Startup and passes MUST NEVER emit G28 Z or bare G28 with raised notebook
    for line in gen.combined_gcode.splitlines():
        code = line.split(";", 1)[0].strip().upper()
        if code.startswith("G28"):
            assert "Z" not in code and code != "G28"
    # Never hardcode bare-bed Z15.000 at end when safe_z > 15
    if expected_safe > 16.0:
        assert "G0 Z15.000" not in gen.combined_gcode

    sim = GCodeSimulator(container.gcode_validator).simulate(gen.combined_gcode, machine)
    assert sim.out_of_bounds_count == 0
    assert all(not ev["is_pen_down"] for ev in sim.pause_events)
    assert gen.validation_report.min_z_seen >= expected_down - 1e-3


@pytest.mark.unit
def test_missing_invalid_lost_reference_and_homing_blocks(container: ServiceContainer) -> None:
    synth = container.synthesizer.synthesize("Test missing calibration", config=SynthesisConfig())

    # 1. Persistent profile adjusts Z dynamically for 14mm book thickness without recalibration
    uncal_nb = MachineProfile(
        name="Persistent Profile 14mm Book",
        paper_surface=PaperSurfaceCalibration(notebook_installed=True, notebook_thickness_mm=14.0, is_calibrated=False),
    )
    gen_nb = container.gcode_generator.generate(synth, uncal_nb, GCodeGenerationConfig(book_thickness_mm=14.0))
    assert gen_nb.validation_report.is_valid
    assert "G1 Z24.000" in gen_nb.combined_gcode

    # 2. Book height changed after one-time calibration automatically adjusts Z without failing validation
    cal_m = _make_calibrated_notebook_machine(notebook_mm=14.0, plate_mm=2.0)
    changed_stack = cal_m.model_copy(
        update={
            "paper_surface": cal_m.paper_surface.model_copy(update={"notebook_thickness_mm": 19.5}),
        }
    )
    ok_s, errs_s = changed_stack.paper_surface.validate_calibration_state()
    assert ok_s, errs_s
    gen_adj = container.gcode_generator.generate(synth, changed_stack, GCodeGenerationConfig(book_thickness_mm=19.5))
    assert gen_adj.validation_report.is_valid
    assert gen_adj.z_profiles_by_page[0]["pen_down_z_mm"] == pytest.approx(cal_m.effective_z_pen_down() + 5.5)

    # 2b. Invalid positive pen Z offset (nozzle below pen) MUST fail
    bad_off = cal_m.model_copy(update={"pen_offset_z_mm": 2.0})
    with pytest.raises(GCodeGenerationError):
        container.gcode_generator.generate(synth, bad_off)

    # 3. Lost coordinate reference blocks generation and validator
    lost_m = cal_m.model_copy(deep=True)
    lost_m.paper_surface.invalidate_coordinate_reference("Stepper motors powered off.")
    with pytest.raises(GCodeGenerationError):
        container.gcode_generator.generate(synth, lost_m)
    rep_lost = GCodeValidator().validate("G21\nG90\nG0 Z25.000 F600\nM84\n", lost_m)
    assert not rep_lost.is_valid
    assert any(e.code == "COORDINATE_REFERENCE_LOST" for e in rep_lost.errors)

    # 4. Out-of-bounds Z conversion rejected
    with pytest.raises(MachineConfigError):
        cal_m.paper_surface.to_machine_z(300.0, max_z_mm=250.0)

    # 5. CalibrationService blocks bare-bed homing & G29 auto-level when notebook installed, and blocks rigid plunge
    svc = CalibrationService()
    with pytest.raises(MachineConfigError):
        svc.generate_home_axes(cal_m, notebook_installed=True)
    with pytest.raises(MachineConfigError):
        svc.generate_bare_bed_home_and_level(cal_m, notebook_removed_confirmed=False, include_auto_level=True)
    with pytest.raises(MachineConfigError):
        svc.generate_bare_bed_home_and_level(cal_m, notebook_removed_confirmed=True, include_auto_level=True)
    op_bare = svc.generate_bare_bed_home_and_level(cal_m, notebook_removed_confirmed=True, include_auto_level=False)
    assert "G28 X Y Z" in op_bare.gcode_text and "G29" not in op_bare.gcode_text

    with pytest.raises(MachineConfigError):
        svc.generate_pen_contact_jog_move(
            cal_m,
            target_z_mm=15.0,
            measured_surface_z_mm=16.0,
            pen_tip_offset_mm=1.0,
            pen_mount_type="rigid",
        )

    # 6. XY homing only allowed when explicitly verified, NEVER G28 Z
    assert "G28 X Y" not in "\n".join(cal_m.startup_sequence_for_job())
    xy_ok_m = _make_calibrated_notebook_machine(allow_xy_homing=True)
    startup_xy = "\n".join(xy_ok_m.startup_sequence_for_job())
    assert "G28 X Y" in startup_xy
    assert "G28 X Y Z" not in startup_xy
    assert GCodeValidator().validate(
        "\n".join([*startup_xy.splitlines(), "G0 X40 Y40 F3000", "M84"]),
        xy_ok_m,
    ).is_valid


@pytest.mark.unit
def test_ui_paper_surface_wizard_preflight_checklist_and_safety_status(
    qtbot, container: ServiceContainer
) -> None:
    window = MainWindow(container)
    qtbot.addWidget(window)
    window.show()
    window.navigate_to("printer_config")
    p_page = window._pages["printer_config"]

    # Initially uncalibrated -> if user toggles notebook installed -> red warning & Calibration required
    p_page.paper_surface_widget.cb_notebook_installed.setChecked(True)
    assert p_page.paper_surface_widget.lbl_status.text() == "Calibration required"
    assert p_page.paper_surface_widget.danger_banner.isVisible()

    # Preflight dialog must FAIL and keep proceed button strictly disabled
    m_cur = container.active_state.active_machine
    pf_bad = HardwarePreflightDialog(m_cur, validation_report=None, parent=window)
    qtbot.addWidget(pf_bad)
    assert not pf_bad.all_passed
    assert not pf_bad.btn_proceed.isEnabled()

    # Run 8-step Pen and Nozzle Calibration Wizard
    wiz = PaperSurfaceZCalibrationWizard(container, window)
    qtbot.addWidget(wiz)
    assert not wiz.btn_next.isEnabled()  # Step 1 blocks until bed clear confirmed
    wiz.cb_bed_clear.setChecked(True)
    assert wiz.btn_next.isEnabled()
    wiz._go_next()  # Step 2: Bare-bed homing
    wiz._gen_step2_gcode()
    assert "G28 X Y Z" in wiz.gcode_edit.toPlainText()
    assert "M104" not in wiz.gcode_edit.toPlainText()
    wiz.cb_bare_ref_done.setChecked(True)
    wiz._go_next()  # Step 3: Install material
    wiz.plate_thick_spin.setValue(2.0)
    wiz.nb_thick_spin.setValue(14.0)
    wiz._go_next()  # Step 4: Measure paper surface
    wiz.measured_surface_spin.setValue(16.2)
    wiz._go_next()  # Step 5: Pen tip & contact
    wiz.nozzle_pen_sep_spin.setValue(10.5)
    wiz.tip_offset_spin.setValue(0.0)
    wiz.contact_z_spin.setValue(26.7)
    wiz.contact_offset_spin.setValue(-0.2)
    wiz._go_next()  # Step 6: Verify >= 10mm nozzle clearance
    wiz.cb_nozzle_verified.setChecked(True)
    assert wiz.btn_next.isEnabled()
    wiz._go_next()  # Step 7: Verify pen-up & safe travel
    wiz.pen_up_z_spin.setValue(31.5)
    wiz.safe_travel_z_spin.setValue(38.5)
    wiz._gen_step5_gcode()
    assert "G0 Z31.500" in wiz.gcode_edit.toPlainText()
    wiz.cb_clearance_verified.setChecked(True)
    wiz._go_next()  # Step 8: Confirm & Save
    assert not wiz.btn_save.isEnabled()
    wiz.cb_final_confirm.setChecked(True)
    assert wiz.btn_save.isEnabled()
    wiz._save_calibration()

    saved_m = container.active_state.active_machine
    assert saved_m is not None
    assert saved_m.is_calibrated
    assert saved_m.paper_surface.is_calibrated
    assert saved_m.effective_z_pen_down() == pytest.approx(26.5)
    assert saved_m.effective_z_pen_up() == pytest.approx(31.5)
    assert saved_m.effective_safe_z() == pytest.approx(38.5)
    assert saved_m.paper_surface.nozzle_clearance_over_paper_at_pen_down_mm() == pytest.approx(10.3)

    # Generate G-code with calibrated machine -> HardwarePreflightDialog passes & unlocks export!
    traj = container.synthesizer.synthesize("Calibrated notebook write test.", config=SynthesisConfig())
    gen = container.gcode_generator.generate(traj, saved_m, GCodeGenerationConfig())
    assert gen.validation_report.is_valid
    pf_ok = HardwarePreflightDialog(saved_m, validation_report=gen.validation_report, parent=window)
    qtbot.addWidget(pf_ok)
    assert pf_ok.all_passed
    assert pf_ok.btn_proceed.isEnabled()

    # Hardware calibration controls must NOT be exposed during normal G-Code generation operation;
    # they belong strictly on Hardware Setup pages (PrinterConfigPage / CalibrationPage).
    window.navigate_to("gcode_generator")
    g_page = window._pages["gcode_generator"]
    assert not hasattr(g_page, "paper_surface_widget")
    window.navigate_to("printer_config")
    p_page = window._pages["printer_config"]
    p_page.paper_surface_widget.refresh()
    assert not p_page.paper_surface_widget.danger_banner.isVisible()
    assert "26.500 mm" in p_page.paper_surface_widget.lbl_pen_down.text()
    assert "VERIFIED" in p_page.paper_surface_widget.lbl_nozzle_clearance.text()
