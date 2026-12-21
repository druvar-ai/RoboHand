"""Regression tests covering Section 8: Homing Safety, Coordinate Integrity,
Execution-State Tracking, Fault Injection, and Controlled Recovery (Simulated Hardware).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.container import ServiceContainer
from core.exceptions import GCodeGenerationError
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.execution_controller import (
    DocumentExecutionState,
    ExecutionSafetyError,
    SafeDocumentExecutor,
    SafetyRecoveryError,
    SimulatedPrinterTransport,
    build_execution_plan_from_gcode,
)
from core.printer.homing_safety import evaluate_homing_safety
from core.printer.machine_profile import MachineProfile
from core.printer.paper_surface_calibration import (
    PaperSurfaceCalibration,
    RaisedObstacle,
    build_preflight_checklist,
)


def _calibrated_safe_machine(
    *,
    book_mm: float = 14.0,
    xy_obstructed: bool = False,
    obstacles: list[RaisedObstacle] | None = None,
) -> MachineProfile:
    ps = PaperSurfaceCalibration(
        surface_mode="raised_notebook",
        notebook_installed=book_mm > 1.0,
        notebook_thickness_mm=book_mm,
        plate_thickness_mm=2.0,
        spacer_thickness_mm=1.0,
        bare_bed_z_reference_mm=0.0,
        bare_bed_reference_valid=True,
        calibrated_stack_total_mm=3.0 + book_mm,
        measured_paper_surface_z_mm=3.0 + book_mm,
        nozzle_to_pen_z_offset_mm=10.3,
        min_nozzle_clearance_mm=5.0,
        pen_contact_z_mm=13.3 + book_mm,
        pen_up_clearance_mm=5.0,
        pen_up_z_mm=18.3 + book_mm,
        safe_travel_clearance_mm=12.0,
        safe_travel_z_mm=25.3 + book_mm,
        pen_mount_type="spring_loaded",
        max_pen_compression_mm=1.2,
        is_calibrated=True,
        calibration_confirmed=True,
        calibration_method="manual",
        allow_xy_homing_with_notebook=False,
        xy_homing_obstructed=xy_obstructed,
        raised_obstacles=list(obstacles or []),
    )
    return MachineProfile(
        name="Kobra 2 Neo Safety Test",
        is_calibrated=True,
        vertical_offset_verified=True,
        usable_min_x_mm=10.0,
        usable_min_y_mm=0.0,
        usable_max_x_mm=210.0,
        usable_max_y_mm=220.0,
        origin_x_mm=75.0,
        origin_y_mm=10.0,
        pen_offset_x_mm=65.0,
        pen_offset_y_mm=0.0,
        pen_offset_z_mm=-10.3,
        paper_surface=ps,
    )


@pytest.mark.regression
def test_normal_homing_after_section_and_page_and_exact_post_home_coords(
    tmp_path: Path, container: ServiceContainer
) -> None:
    """Scenarios 1, 2 & 7: Section & page homing completes safely and next writing XY matches plan."""
    m = _calibrated_safe_machine(book_mm=14.0)
    pc = PageConfig(preset="Assignment Notebook", notebook_thickness_mm=14.0, is_confirmed=True)
    p1_lines = "\n".join(f"Section line {i:02d} on page one." for i in range(1, 27))
    p2_lines = "Page two opening stroke."
    traj = container.synthesizer.synthesize(
        f"{p1_lines}\f{p2_lines}",
        config=SynthesisConfig.from_page_config(pc),
    )
    gen = container.gcode_generator.generate(traj, m, GCodeGenerationConfig(enable_multipass=True))
    assert gen.validation_report.is_valid

    plan = build_execution_plan_from_gcode(gen, m, job_id="multi_section_page")
    assert plan.page_count == 2
    assert plan.section_count >= 3

    transport = SimulatedPrinterTransport(z_mm=m.effective_safe_z(14.0))
    executor = SafeDocumentExecutor(state_path=tmp_path / "exec_state.json")
    final_state = executor.execute_plan(plan, m, transport)

    assert final_state.status == "completed"
    assert final_state.completed_section_indices == list(range(plan.section_count))
    assert final_state.skipped_section_indices == []
    assert final_state.last_completed_global_section_index == plan.section_count - 1
    assert final_state.homing_completed is True
    assert final_state.coordinate_integrity_verified is True
    assert final_state.wait_3s_completed is True
    assert final_state.positioning_touch_performed is True
    assert final_state.handwriting_started is True
    assert final_state.units_mode == "G21"
    assert final_state.positioning_mode == "G90"

    # Scenario 7: Verify post-homing G0 XY target for each subsequent section matches planned start coordinate
    for sec in plan.sections[1:]:
        assert sec.next_start_xy_mm is not None
        nx, ny = sec.next_start_xy_mm
        expected_move = f"G0 X{nx:.3f} Y{ny:.3f}"
        matches = [i for i, cmd in enumerate(transport.command_log) if cmd.startswith(expected_move)]
        assert matches, f"Expected post-home travel '{expected_move}' not found in executed command log."
        # Verify G28 X Y occurred before that travel, followed by G21, G90
        move_idx = matches[0]
        window_before = transport.command_log[max(0, move_idx - 12) : move_idx]
        assert "G28 X Y" in window_before
        assert "G21" in window_before and "G90" in window_before


@pytest.mark.regression
def test_pen_lift_failure_blocks_xy_travel_and_homing(
    tmp_path: Path, container: ServiceContainer
) -> None:
    """Scenario 3: Pen-lift failure or stuck Z prevents XY homing/travel and demands manual inspection."""
    m = _calibrated_safe_machine(book_mm=14.0)
    pc = PageConfig(preset="A5", notebook_thickness_mm=14.0, is_confirmed=True)
    traj = container.synthesizer.synthesize("Page 1\fPage 2", config=SynthesisConfig.from_page_config(pc))
    gen = container.gcode_generator.generate(traj, m, GCodeGenerationConfig())
    plan = build_execution_plan_from_gcode(gen, m, job_id="pen_lift_fail")

    # Simulate mechanical Z stall stuck at pen-down Z whenever trying to lift
    transport = SimulatedPrinterTransport(
        z_mm=m.effective_safe_z(14.0),
        stuck_pen_z_mm=m.effective_z_pen_down(14.0),
    )
    state_file = tmp_path / "pen_lift_state.json"
    executor = SafeDocumentExecutor(state_path=state_file)
    state = DocumentExecutionState(
        job_id=plan.job_id,
        total_required_sections=plan.section_count,
        total_required_pages=plan.page_count,
    )

    with pytest.raises(ExecutionSafetyError) as exc_info:
        executor.execute_plan(plan, m, transport, existing_state=state)

    assert "PEN_LIFT_FAILURE" in str(exc_info.value)
    assert state.status == "halted_error"
    assert state.failure_code == "PEN_LIFT_FAILURE"
    assert state.pen_state == "uncertain"
    assert state.recovery_required is True
    assert state.last_completed_global_section_index == 0  # Section 0 wrote before transition failed
    assert 1 not in state.completed_section_indices
    # CRITICAL: No G28 X Y emitted when pen-lift verification failed!
    assert "G28 X Y" not in transport.command_log


@pytest.mark.regression
def test_homing_failure_halts_without_retries_or_next_xy(
    tmp_path: Path, container: ServiceContainer
) -> None:
    """Scenario 4: Homing failure stops document immediately, keeps pen lifted, no auto-retry."""
    m = _calibrated_safe_machine(book_mm=14.0)
    pc = PageConfig(preset="A5", notebook_thickness_mm=14.0, is_confirmed=True)
    traj = container.synthesizer.synthesize("First Page\fSecond Page", config=SynthesisConfig.from_page_config(pc))
    gen = container.gcode_generator.generate(traj, m, GCodeGenerationConfig())
    plan = build_execution_plan_from_gcode(gen, m, job_id="homing_fail")

    # Endstop error on first G28 X Y transition
    transport = SimulatedPrinterTransport(z_mm=m.effective_safe_z(14.0), homing_error_on_call=1)
    executor = SafeDocumentExecutor(state_path=tmp_path / "homing_fail_state.json")
    state = DocumentExecutionState(
        job_id=plan.job_id,
        total_required_sections=plan.section_count,
        total_required_pages=plan.page_count,
    )

    with pytest.raises(ExecutionSafetyError) as exc_info:
        executor.execute_plan(plan, m, transport, existing_state=state)

    assert "HOMING_FAILURE" in str(exc_info.value)
    assert state.status == "halted_error"
    assert state.failure_code == "HOMING_FAILURE"
    assert state.homing_completed is False
    assert state.recovery_required is True
    assert state.pen_state == "lifted_safe"
    # No automatic retries occurred (homing attempted strictly once before halting)
    assert transport._homing_calls == 1
    assert state.current_z_mm is not None and state.current_z_mm >= m.effective_safe_z(14.0) - 0.05

    # Bad home coordinates reported by M114 also halt cleanly
    transport_bad_xy = SimulatedPrinterTransport(z_mm=m.effective_safe_z(14.0), bad_homing_xy=(42.0, 55.0))
    state2 = DocumentExecutionState(
        job_id="bad_home_xy",
        total_required_sections=plan.section_count,
        total_required_pages=plan.page_count,
    )
    with pytest.raises(ExecutionSafetyError) as exc2:
        executor.execute_plan(plan, m, transport_bad_xy, existing_state=state2)
    assert "HOMING_FAILURE" in str(exc2.value)
    assert state2.homing_completed is False
    assert transport_bad_xy._homing_calls == 1


@pytest.mark.regression
def test_communication_timeout_and_interrupted_recovery_no_duplication(
    tmp_path: Path, container: ServiceContainer
) -> None:
    """Scenarios 5 & 6: Comm failure/power loss halts, persists state, requires verified recovery, and never duplicates completed sections."""
    m = _calibrated_safe_machine(book_mm=14.0)
    pc = PageConfig(preset="A5", notebook_thickness_mm=14.0, is_confirmed=True)
    traj = container.synthesizer.synthesize(
        "Alpha page one\fBeta page two\fGamma page three",
        config=SynthesisConfig.from_page_config(pc),
    )
    gen = container.gcode_generator.generate(traj, m, GCodeGenerationConfig())
    plan = build_execution_plan_from_gcode(gen, m, job_id="comm_and_recovery")
    assert plan.section_count == 3

    # 1. Timeout during Page 2 wait/transition -> does NOT assume completed
    timeout_transport = SimulatedPrinterTransport(
        z_mm=m.effective_safe_z(14.0),
        timeout_on_substring="G4 P3000",
    )
    state_file = tmp_path / "recovery_state.json"
    executor = SafeDocumentExecutor(state_path=state_file)
    st1 = DocumentExecutionState(
        job_id=plan.job_id,
        total_required_sections=plan.section_count,
        total_required_pages=plan.page_count,
    )
    with pytest.raises(ExecutionSafetyError) as exc_to:
        executor.execute_plan(plan, m, timeout_transport, existing_state=st1)
    assert "COMM_TIMEOUT" in str(exc_to.value)
    assert st1.recovery_required is True
    assert st1.completed_section_indices == [0]

    # 2. Simulated restart / power loss recovery from persisted state file
    loaded = SafeDocumentExecutor.load_for_recovery(state_file)
    assert loaded.status == "awaiting_recovery"
    assert loaded.homing_completed is False
    assert loaded.coordinate_integrity_verified is False
    assert loaded.pen_state == "uncertain"
    assert loaded.recovery_required is True
    assert loaded.last_completed_global_section_index == 0

    # Attempting to resume WITHOUT verified manual recovery must fail
    clean_transport = SimulatedPrinterTransport(z_mm=m.effective_safe_z(14.0))
    with pytest.raises(SafetyRecoveryError):
        executor.execute_plan(plan, m, clean_transport, existing_state=loaded)

    # Partial confirmation (missing obstacle clearance confirmation) also blocked
    with pytest.raises(SafetyRecoveryError):
        executor.confirm_manual_recovery(
            loaded,
            plan,
            m,
            clean_transport,
            inspection_confirmed=True,
            physical_obstruction_cleared=False,
            next_position_verified=True,
        )

    # Full verified recovery lifts pen safely, re-homes XY, re-asserts G21/G90, then resumes strictly at Section 1
    recovered = executor.confirm_manual_recovery(
        loaded,
        plan,
        m,
        clean_transport,
        inspection_confirmed=True,
        physical_obstruction_cleared=True,
        next_position_verified=True,
    )
    assert recovered.rehoming_verified is True
    assert recovered.recovery_required is False

    resumed_state = executor.execute_plan(plan, m, clean_transport, existing_state=recovered)
    assert resumed_state.status == "completed"
    # Section 0 was NOT duplicated; sections completed once each in order [0, 1, 2]
    assert resumed_state.completed_section_indices == [0, 1, 2]
    assert resumed_state.skipped_section_indices == []
    # Verify recovery began with G28 X Y -> G21 -> G90 before executing Section 1's commands
    assert clean_transport.command_log[:5] == [
        f"G0 Z{m.effective_safe_z(14.0):.3f} F1200",
        "M400",
        "G28 X Y",
        "M400",
        "G21",
    ]


@pytest.mark.regression
def test_obstructed_homing_blocks_unsafe_movements_and_validator_enforces_coord_state(
    container: ServiceContainer,
) -> None:
    """Scenario 8 & Coordinate Integrity: Obstructed path/obstacles block homing; missing post-home G21/G90 rejected."""
    pc = PageConfig(preset="A5", notebook_thickness_mm=14.0, is_confirmed=True)
    traj = container.synthesizer.synthesize("Page 1\fPage 2", config=SynthesisConfig.from_page_config(pc))

    # 1. Explicit obstruction flag blocks transition homing cleanly (never substitutes fake parking move)
    obstructed_m = _calibrated_safe_machine(book_mm=14.0, xy_obstructed=True)
    assess_obs = evaluate_homing_safety(obstructed_m, book_thickness_mm=14.0)
    assert not assess_obs.is_safe
    assert assess_obs.homing_command == "NONE"
    assert assess_obs.reason_code == "OBSTRUCTED_PATH"

    with pytest.raises(GCodeGenerationError) as exc_obs:
        container.gcode_generator.generate(traj, obstructed_m, GCodeGenerationConfig())
    assert "OBSTRUCTED_PATH" in str(exc_obs.value)

    # Shutdown sequence also does NOT emit G28 or fake park when obstructed
    end_lines = "\n".join(obstructed_m.end_sequence_for_job(book_thickness_mm=14.0))
    assert "G28" not in end_lines
    assert "SAFETY HOLD" in end_lines

    # 2. Raised obstacle (e.g. tall binder clip along homing sweep) blocks homing before damage
    tall_clip = RaisedObstacle(
        name="Front Spine Clip",
        x0_mm=0.0,
        y0_mm=0.0,
        x1_mm=50.0,
        y1_mm=50.0,
        top_z_mm=42.0,
    )
    clip_m = _calibrated_safe_machine(book_mm=14.0, obstacles=[tall_clip])
    assess_clip = evaluate_homing_safety(clip_m, book_thickness_mm=14.0)
    assert not assess_clip.is_safe
    assert assess_clip.reason_code == "OBSTACLE_COLLISION"
    assert assess_clip.homing_command == "NONE"
    with pytest.raises(GCodeGenerationError) as exc_clip:
        container.gcode_generator.generate(traj, clip_m, GCodeGenerationConfig())
    assert "OBSTACLE_COLLISION" in str(exc_clip.value)

    # Preflight checklist catches obstructed homing
    checks = {c.key: c for c in build_preflight_checklist(obstructed_m)}
    assert checks["homing_safety"].passed is False

    # 3. Validator rejects post-homing XY move that omits G21/G90 re-assertion
    safe_m = _calibrated_safe_machine(book_mm=14.0)
    bad_post_home_gcode = "\n".join(
        [
            "G21",
            "G90",
            f"G0 Z{safe_m.effective_safe_z(14.0):.3f} F1200",
            "G0 X90.0 Y50.0 F7200",
            "G28 X Y",
            "M400",
            "G0 X95.0 Y60.0 F7200",  # missing G21/G90 after mid-job homing!
        ]
    )
    rep_bad = container.gcode_validator.validate(bad_post_home_gcode, safe_m, book_thickness_mm=14.0)
    assert not rep_bad.is_valid
    assert any(e.code == "COORDINATE_STATE_NOT_REASSERTED" for e in rep_bad.errors)

    # 4. Executor refuses incomplete/skipped completion
    gen_ok = container.gcode_generator.generate(traj, safe_m, GCodeGenerationConfig())
    plan_missing = build_execution_plan_from_gcode(gen_ok, safe_m, job_id="skip_check")
    # Simulate a plan missing section 0 while section_count expects 2 sections
    plan_missing.sections = [plan_missing.sections[1]]
    exec_skip = SafeDocumentExecutor()
    skip_state = DocumentExecutionState(
        job_id="skip_check",
        total_required_sections=2,
        total_required_pages=2,
    )
    with pytest.raises(ExecutionSafetyError) as exc_skip:
        exec_skip.execute_plan(
            plan_missing,
            safe_m,
            SimulatedPrinterTransport(z_mm=safe_m.effective_safe_z(14.0)),
            existing_state=skip_state,
        )
    assert "INCOMPLETE_DOCUMENT" in str(exc_skip.value)
    assert skip_state.status != "completed"
    assert skip_state.skipped_section_indices == [0]


@pytest.mark.regression
def test_pen_lift_verification_rejects_none_malformed_and_out_of_range_positions(
    tmp_path: Path, container: ServiceContainer
) -> None:
    """Missing (None), malformed, or out-of-range position after pen lift must trigger PEN_LIFT_FAILURE and block XY/G28."""
    m = _calibrated_safe_machine(book_mm=14.0)
    pc = PageConfig(preset="A5", notebook_thickness_mm=14.0, is_confirmed=True)
    traj = container.synthesizer.synthesize("First page\fSecond page", config=SynthesisConfig.from_page_config(pc))
    gen = container.gcode_generator.generate(traj, m, GCodeGenerationConfig())
    plan = build_execution_plan_from_gcode(gen, m, job_id="pen_lift_none")

    sec0_cmd_count = sum(1 for ln in plan.sections[0].commands if ln.split(";", 1)[0].strip())

    # 1. query_position() returns None when verifying pre-homing pen lift after Section 0
    tr_none = SimulatedPrinterTransport(
        z_mm=m.effective_safe_z(14.0),
        return_none_after_commands=sec0_cmd_count + 4,
    )
    ex_none = SafeDocumentExecutor(state_path=tmp_path / "none_lift.json")
    st_none = DocumentExecutionState(
        job_id=plan.job_id,
        total_required_sections=plan.section_count,
        total_required_pages=plan.page_count,
    )
    with pytest.raises(ExecutionSafetyError) as exc_none:
        ex_none.execute_plan(plan, m, tr_none, existing_state=st_none)
    assert "PEN_LIFT_FAILURE" in str(exc_none.value)
    assert st_none.pen_state == "uncertain"
    assert st_none.pen_lift_verified is False
    assert "G28 X Y" not in tr_none.command_log

    # 2. Invalid/malformed/out-of-range position responses after pen lift fail safely
    for bad_pos in [
        ("bad", 0.0, 40.0),
        (0.0, float("nan"), 40.0),
        (0.0, 0.0, 999.0),
        (250.0, 0.0, 40.0),
    ]:
        tr_bad = SimulatedPrinterTransport(
            z_mm=m.effective_safe_z(14.0),
            has_malformed_position=True,
            malformed_position_value=bad_pos,
            malformed_after_commands=sec0_cmd_count + 4,
        )
        st_bad = DocumentExecutionState(
            job_id=plan.job_id,
            total_required_sections=plan.section_count,
            total_required_pages=plan.page_count,
        )
        with pytest.raises(ExecutionSafetyError) as exc_bad:
            ex_none.execute_plan(plan, m, tr_bad, existing_state=st_bad)
        assert "PEN_LIFT_FAILURE" in str(exc_bad.value)
        assert st_bad.pen_state == "uncertain"
        assert st_bad.pen_lift_verified is False
        assert "G28 X Y" not in tr_bad.command_log


@pytest.mark.regression
def test_post_homing_verification_requires_confirmed_coords_and_honors_home_offsets(
    tmp_path: Path, container: ServiceContainer
) -> None:
    """Missing position after G28 X Y triggers HOMING_FAILURE; non-zero configured home offsets are verified strictly."""
    m = _calibrated_safe_machine(book_mm=14.0)
    pc = PageConfig(preset="A5", notebook_thickness_mm=14.0, is_confirmed=True)
    traj = container.synthesizer.synthesize("One\fTwo", config=SynthesisConfig.from_page_config(pc))
    gen = container.gcode_generator.generate(traj, m, GCodeGenerationConfig())
    plan = build_execution_plan_from_gcode(gen, m, job_id="home_query_verify")

    # 1. query_position() returns None right after G28 X Y -> HOMING_FAILURE, homing_completed stays False
    tr_none_home = SimulatedPrinterTransport(
        z_mm=m.effective_safe_z(14.0),
        return_none_on_query_after_homing=True,
    )
    ex = SafeDocumentExecutor(state_path=tmp_path / "home_none.json")
    st = DocumentExecutionState(
        job_id=plan.job_id,
        total_required_sections=plan.section_count,
        total_required_pages=plan.page_count,
    )
    with pytest.raises(ExecutionSafetyError) as exc_hn:
        ex.execute_plan(plan, m, tr_none_home, existing_state=st)
    assert "HOMING_FAILURE" in str(exc_hn.value)
    assert st.homing_completed is False
    assert st.recovery_required is True

    # 2. Machine with explicit non-zero configured home reference + offset rejects uncalibrated (0,0) and accepts true home
    offset_m = m.model_copy(
        update={
            "home_x_mm": 5.0,
            "home_y_mm": 2.0,
            "home_offset_x_mm": 3.0,
            "home_offset_y_mm": 1.0,
            "home_coordinate_reference_confirmed": True,
        }
    )
    assert offset_m.expected_home_xy() == (8.0, 3.0)
    gen_off = container.gcode_generator.generate(traj, offset_m, GCodeGenerationConfig())
    plan_off = build_execution_plan_from_gcode(gen_off, offset_m, job_id="offset_home")

    # If transport reports (0.0, 0.0) when machine expects (8.0, 3.0) -> HOMING_FAILURE!
    tr_wrong_zero = SimulatedPrinterTransport(
        z_mm=offset_m.effective_safe_z(14.0),
        home_x_mm=0.0,
        home_y_mm=0.0,
    )
    st_wrong = DocumentExecutionState(
        job_id="offset_mismatch",
        total_required_sections=plan_off.section_count,
        total_required_pages=plan_off.page_count,
    )
    with pytest.raises(ExecutionSafetyError) as exc_off:
        ex.execute_plan(plan_off, offset_m, tr_wrong_zero, existing_state=st_wrong)
    assert "HOMING_FAILURE" in str(exc_off.value)
    assert st_wrong.homing_completed is False

    # Matching configured home coordinates (8.0, 3.0) passes and completes cleanly
    tr_true_off = SimulatedPrinterTransport(
        z_mm=offset_m.effective_safe_z(14.0),
        home_x_mm=8.0,
        home_y_mm=3.0,
    )
    done_off = ex.execute_plan(plan_off, offset_m, tr_true_off)
    assert done_off.status == "completed"
    assert done_off.homing_completed is True

    # 3. Unconfirmed home coordinate reference must never assume (0,0)
    unconf_m = m.model_copy(update={"home_coordinate_reference_confirmed": False})
    with pytest.raises(GCodeGenerationError):
        container.gcode_generator.generate(traj, unconf_m, GCodeGenerationConfig())


@pytest.mark.regression
def test_partial_section_interruption_blocks_silent_replay_and_enforces_reconciliation(
    tmp_path: Path, container: ServiceContainer
) -> None:
    """Power loss / timeout mid-section tracks exact phase, blocks silent replay or skip, requires explicit reconciliation, and never reports false completed status."""
    m = _calibrated_safe_machine(book_mm=14.0)
    pc = PageConfig(preset="A5", notebook_thickness_mm=14.0, is_confirmed=True)
    traj = container.synthesizer.synthesize(
        "Alpha block one\fBeta middle block\fGamma final block",
        config=SynthesisConfig.from_page_config(pc),
    )
    gen = container.gcode_generator.generate(traj, m, GCodeGenerationConfig())
    plan = build_execution_plan_from_gcode(gen, m, job_id="partial_section_recovery")
    assert plan.section_count == 3

    # 1. Inject communication timeout DURING handwriting inside Section 1 (after Section 0 finished & Section 1 started writing)
    sec0_count = len([c for c in plan.sections[0].commands if c.split(";", 1)[0].strip()])
    sec1_prefix_count = sec0_count + 20  # mid-stroke inside Section 1!
    tr_power = SimulatedPrinterTransport(
        z_mm=m.effective_safe_z(14.0),
        interrupt_after_commands=sec1_prefix_count + 8,
    )
    state_file = tmp_path / "partial_state.json"
    executor = SafeDocumentExecutor(state_path=state_file)
    st_mid = DocumentExecutionState(
        job_id=plan.job_id,
        total_required_sections=plan.section_count,
        total_required_pages=plan.page_count,
    )
    with pytest.raises(ExecutionSafetyError) as exc_mid:
        executor.execute_plan(plan, m, tr_power, existing_state=st_mid)
    assert "COMM_TIMEOUT" in str(exc_mid.value)

    # Also test mid-handwriting timeout specifically on G1 X after Section 0 finished
    tr_comm_hw = SimulatedPrinterTransport(
        z_mm=m.effective_safe_z(14.0),
        timeout_on_substring=next(
            c.split(";", 1)[0].strip()
            for c in plan.sections[1].commands
            if c.split(";", 1)[0].strip().startswith("G1 X")
        ),
    )
    hw_state_file = tmp_path / "comm_hw_state.json"
    ex_hw = SafeDocumentExecutor(state_path=hw_state_file)
    with pytest.raises(ExecutionSafetyError) as exc_hw:
        ex_hw.execute_plan(plan, m, tr_comm_hw)
    assert "COMM_TIMEOUT" in str(exc_hw.value)
    hw_loaded = SafeDocumentExecutor.load_for_recovery(hw_state_file)
    assert hw_loaded.section_states[0] == "completed"
    assert hw_loaded.section_states[1] == "partial_interrupted"
    assert hw_loaded.section_states[2] == "untouched"
    assert 1 in hw_loaded.interrupted_section_indices
    assert 1 not in hw_loaded.completed_section_indices

    # Preserve an untouched crash snapshot for testing Path B alongside mark_interrupted verification
    state_file_b = tmp_path / "partial_state_b.json"
    state_file_b.write_text(state_file.read_text(encoding="utf-8"), encoding="utf-8")
    marked_copy = SafeDocumentExecutor.mark_interrupted(
        SafeDocumentExecutor.load_for_recovery(state_file_b),
        reason="Simulated unexpected power outage mid-section",
    )
    assert marked_copy.status == "interrupted"
    assert marked_copy.section_states[1] == "partial_interrupted"
    assert marked_copy.homing_completed is False
    assert marked_copy.pen_state == "uncertain"

    # Verify power-loss persisted state distinguishes completed (0), partial_interrupted (1), untouched (2)
    loaded = SafeDocumentExecutor.load_for_recovery(state_file)
    assert loaded.status == "awaiting_recovery"
    assert loaded.current_global_section_index == 1
    assert loaded.section_states[0] == "completed"
    assert loaded.section_states[1] == "partial_interrupted"
    assert loaded.section_states[2] == "untouched"
    assert loaded.commands_executed_in_section > 0
    assert loaded.handwriting_started is True or loaded.positioning_touch_performed is True

    # 2. Attempting to resume OR recover WITHOUT explicit partial-section reconciliation MUST FAIL
    tr_resume = SimulatedPrinterTransport(z_mm=m.effective_safe_z(14.0))
    with pytest.raises(SafetyRecoveryError):
        executor.execute_plan(plan, m, tr_resume, existing_state=loaded)
    with pytest.raises(SafetyRecoveryError) as exc_no_rec:
        executor.confirm_manual_recovery(
            loaded,
            plan,
            m,
            tr_resume,
            inspection_confirmed=True,
            physical_obstruction_cleared=True,
            next_position_verified=True,
            interrupted_section_action=None,
        )
    assert "reconciliation" in str(exc_no_rec.value).lower()

    # 3. Path A: Operator finishes partial Section 1 manually & reconciles to skip to untouched Section 2
    rec_skip = executor.confirm_manual_recovery(
        loaded,
        plan,
        m,
        tr_resume,
        inspection_confirmed=True,
        physical_obstruction_cleared=True,
        next_position_verified=True,
        interrupted_section_action="finish_manually_skip_to_next",
        interrupted_section_note="Finished remaining words of page 2 by hand.",
    )
    assert rec_skip.section_states[1] == "reconciled_skip_to_next"
    assert 1 not in rec_skip.completed_section_indices

    res_partial = executor.execute_plan(plan, m, tr_resume, existing_state=rec_skip)
    # Resumed cleanly on Section 2 without duplicating Section 0 OR replaying Section 1!
    assert res_partial.completed_section_indices == [0, 2]
    assert res_partial.skipped_section_indices == [1]
    assert 1 not in res_partial.completed_section_indices
    # CRITICAL: Never falsely claim full document completion when Section 1 was partial/skipped!
    assert res_partial.status == "completed_partial"
    assert res_partial.status != "completed"
    # Verify Section 0 strokes were NOT re-sent on tr_resume
    sec0_first_xy = plan.sections[0].next_start_xy_mm
    assert sec0_first_xy is not None
    assert f"G0 X{sec0_first_xy[0]:.3f} Y{sec0_first_xy[1]:.3f}" not in "\n".join(tr_resume.command_log)

    # 4. Path B: If operator explicitly resets paper ("reprint_after_paper_reset"), Section 1 reprints cleanly without duplicating Section 0
    executor_b = SafeDocumentExecutor(state_path=state_file_b)
    loaded_b = SafeDocumentExecutor.load_for_recovery(state_file_b)
    assert loaded_b.section_states[1] == "partial_interrupted"
    tr_retry = SimulatedPrinterTransport(z_mm=m.effective_safe_z(14.0))
    rec_retry = executor_b.confirm_manual_recovery(
        loaded_b,
        plan,
        m,
        tr_retry,
        inspection_confirmed=True,
        physical_obstruction_cleared=True,
        next_position_verified=True,
        interrupted_section_action="reprint_after_paper_reset",
        interrupted_section_note="Inserted fresh sheet for Page 2.",
    )
    assert rec_retry.section_states[1] == "reconciled_retry_section"
    res_full = executor_b.execute_plan(plan, m, tr_retry, existing_state=rec_retry)
    assert res_full.status == "completed"
    assert res_full.completed_section_indices == [0, 1, 2]
    assert res_full.skipped_section_indices == []
    assert f"G0 X{sec0_first_xy[0]:.3f} Y{sec0_first_xy[1]:.3f}" not in "\n".join(tr_retry.command_log)

