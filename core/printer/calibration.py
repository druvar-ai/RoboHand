"""Printer calibration G-code snippet generators, manual test positions, and verification workflow."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from core.exceptions import MachineConfigError
from core.geometry.transforms import (
    OFFSET_CONVENTION,
    paper_footprint_nozzle_bounds,
    paper_to_machine_point,
)
from core.printer.machine_profile import MachineProfile


@dataclass(frozen=True)
class CalibrationOperationResult:
    """Generated G-code and operator safety checklist for a single calibration step."""

    operation_name: str
    description: str
    gcode_text: str
    safety_notes: list[str]


class CalibrationService:
    """Generates safe, XYZ-only manual calibration test G-code for Anycubic Kobra 2 Neo.

    Never emits heating commands (M104/M109/M140/M190), automatic Z-probing (G29/M420),
    extrusion (E), or firmware-overwriting commands (M500/M851).
    """

    def generate_manual_test_position(
        self,
        machine: MachineProfile,
        position: Literal[
            "paper_origin",
            "paper_center",
            "perimeter_corners",
            "pen_up_clearance",
            "pen_contact_jog",
            "safe_small_pattern",
            "pause_resume_test",
        ],
        *,
        target_z_mm: float | None = None,
    ) -> CalibrationOperationResult:
        """Unified manual test-position dispatcher using signed pen offsets (carriage = pen - offset)."""
        if machine.pen_offset_z_mm > 0.0:
            raise MachineConfigError(
                f"Unsafe pen Z offset ({machine.pen_offset_z_mm:+.2f} mm): pen must extend below nozzle (negative offset)."
            )
        if position == "paper_origin":
            return self.generate_origin_check(machine)
        if position == "paper_center":
            return self.generate_z_pen_test(machine, test_contact=False)
        if position == "perimeter_corners":
            return self.generate_xy_boundary_test(machine)
        if position == "pen_up_clearance":
            return self.generate_pen_up_clearance_check(
                machine,
                pen_contact_z_mm=machine.effective_z_pen_down(),
                pen_up_z_mm=machine.effective_z_pen_up(),
                safe_travel_z_mm=machine.effective_safe_z(),
            )
        if position == "pen_contact_jog":
            z_tgt = target_z_mm if target_z_mm is not None else machine.effective_z_pen_down()
            ps = machine.paper_surface
            return self.generate_pen_contact_jog_move(
                machine,
                target_z_mm=z_tgt,
                measured_surface_z_mm=ps.measured_paper_surface_z_mm or (
                    machine.paper_surface_reference_mm + ps.notebook_thickness_mm
                ),
                pen_tip_offset_mm=abs(machine.pen_offset_z_mm),
                pen_mount_type=ps.pen_mount_type,
                max_compression_mm=ps.max_pen_compression_mm,
            )
        if position == "pause_resume_test":
            return self.generate_pause_resume_test(machine)
        return self.generate_safe_small_calibration_pattern(machine)

    def generate_pause_resume_test(
        self,
        machine: MachineProfile,
        *,
        pause_command: Literal["SINGLE_FILE", "M25", "M0", "SEPARATE_FILES"] | None = None,
    ) -> CalibrationOperationResult:
        """Generate a short test script verifying firmware pause/resume and absolute coordinate retention."""
        zp = machine.resolve_z_profile(book_thickness_mm=0.0)
        z_down, z_up, z_safe = zp.pen_down_z_mm, zp.pen_up_z_mm, zp.safe_travel_z_mm
        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
        cx, cy = (ux0 + ux1) * 0.5, (uy0 + uy1) * 0.5
        x0, x1 = max(ux0 + 5.0, cx - 10.0), min(ux1 - 5.0, cx + 10.0)
        y1 = max(uy0 + 5.0, cy - 10.0)
        y2 = min(uy1 - 5.0, cy + 10.0)
        cmd_mode = pause_command or machine.pause_command
        test_pause_cmd = cmd_mode if cmd_mode in {"M25", "M0"} else "M25"
        write_f = min(machine.writing_speed_mm_min, 900.0)

        lines = [
            "; HandWrite Studio - One-Time Firmware Pause/Resume Verification Test (Blank Sheet Only)",
            f"; Configured Mode: {cmd_mode} | Testing Command: {test_pause_cmd}",
            "; Do NOT assume M0 is supported on Anycubic Kobra 2 Neo without confirming this physical test.",
            "G21",
            "G90",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f} ; Safe clearance before rapid XY",
            f"G0 X{x0:.3f} Y{y1:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{min(machine.z_speed_mm_min, 300.0):.0f} ; Segment 1 before pause",
            f"G1 X{x1:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f} ; Lift pen clear before parking",
            f"G0 X{ux0:.3f} Y{uy1:.3f} F{machine.travel_speed_mm_min:.0f} ; Move to safe park position",
            "M400 ; Drain motion planner",
            f"M117 Pause test ({test_pause_cmd}) - Resume to draw Mark 2",
            f"{test_pause_cmd} ; Firmware pause under verification",
            "G21 ; Re-assert mm units after resume",
            "G90 ; Re-assert absolute coordinates after resume",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f} ; Safe Z clearance before XY return",
            f"G0 X{x0:.3f} Y{y2:.3f} F{machine.travel_speed_mm_min:.0f} ; Return to aligned X={x0:.3f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{min(machine.z_speed_mm_min, 300.0):.0f} ; Segment 2 after resume",
            f"G1 X{x1:.3f} Y{y2:.3f} F{write_f:.0f}",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}",
            "M400",
        ]
        return CalibrationOperationResult(
            operation_name=f"Pause/Resume Firmware Test ({test_pause_cmd})",
            description=(
                f"Draws Mark 1, lifts pen, parks safely, executes {test_pause_cmd}, "
                "and draws parallel Mark 2 upon resume to confirm zero X/Y/Z drift."
            ),
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Run on scrap paper taped to the bare bed first.",
                f"Confirm the printer actually pauses cleanly at '{test_pause_cmd}', displays LCD prompt, and resumes without losing XY alignment between Mark 1 and Mark 2.",
                "If pause hangs or ignores M0, test M25 (SD pause) or keep Pause Mode set to SINGLE_FILE (auto XY homing + 3s G4 dwell in one combined file).",
            ],
        )

    def generate_home_axes(
        self,
        machine: MachineProfile,
        *,
        notebook_installed: bool | None = None,
    ) -> CalibrationOperationResult:
        nb_on_bed = (
            notebook_installed
            if notebook_installed is not None
            else machine.paper_surface.is_raised_surface_active()
        )
        if nb_on_bed:
            raise MachineConfigError(
                "BLOCKED: Remove the notebook and writing material before bare-bed Z homing and auto-leveling."
            )
        z_safe = machine.effective_safe_z()
        lines = [
            "; Calibration Step: Bare-Bed Home Axes (Notebook Confirmed Removed)",
            "; Heaters NOT commanded (0C ambient); Inductive probing disabled",
            "G21 ; Millimeters",
            "G90 ; Absolute positioning",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f} ; Ensure clearance first",
            "G28 X Y Z ; Home all axes on verified bare bed",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f} ; Return to safe Z",
        ]
        return CalibrationOperationResult(
            operation_name="Bare-Bed Home Axes",
            description="Safely homes X, Y, and Z axes on an empty bed and raises carriage to Safe Z.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Remove the notebook and writing material before bare-bed Z homing.",
                "Does NOT issue G29 auto-leveling, heating (M104/M140), or EEPROM writes (M500/M851).",
            ],
        )

    def generate_bare_bed_home_and_level(
        self,
        machine: MachineProfile,
        *,
        notebook_removed_confirmed: bool,
        include_auto_level: bool = False,
        loading_clearance_mm: float = 45.0,
    ) -> CalibrationOperationResult:
        """Optional bare-bed homing helper with strict notebook block; never forces G29 auto-leveling."""
        if not notebook_removed_confirmed:
            raise MachineConfigError(
                "BLOCKED: Remove the notebook and writing material before bare-bed Z homing and auto-leveling."
            )
        if include_auto_level:
            raise MachineConfigError(
                "BLOCKED: Automatic bed probing (G29) is disabled in manual pen-plotter mode."
            )
        lift_z = max(machine.effective_safe_z(), loading_clearance_mm)
        lines = [
            "; Manual Calibration Preparation: Clear-Bed Reference Home (No Auto-Level)",
            "; Heaters NOT commanded (0C ambient)",
            "G21 ; Millimeters",
            "G90 ; Absolute positioning",
            "G28 X Y Z ; Establish bare-bed X/Y/Z reference (bed confirmed empty)",
            f"G0 Z{lift_z:.3f} F{machine.z_speed_mm_min:.0f} ; Raise high for safe notebook loading",
        ]
        return CalibrationOperationResult(
            operation_name="Clear-Bed Reference Home",
            description="Establishes empty-bed reference (optional) and lifts carriage cleanly for notebook loading.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Do NOT run G28 Z with the notebook installed.",
                f"Carriage lifts to Z={lift_z:.1f} mm before loading notebook/plate.",
            ],
        )

    def generate_surface_measurement_move(
        self,
        machine: MachineProfile,
        *,
        estimated_stack_mm: float,
        x_mm: float | None = None,
        y_mm: float | None = None,
    ) -> CalibrationOperationResult:
        """Move above notebook center at generous clearance without G28 Z so operator measures paper surface height."""
        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
        tx = x_mm if x_mm is not None else (ux0 + ux1) * 0.5
        ty = y_mm if y_mm is not None else (uy0 + uy1) * 0.5
        safe_approach = min(machine.max_z_mm - 5.0, max(machine.effective_safe_z(), estimated_stack_mm + 20.0))
        lines = [
            "; Manual Calibration Step: Surface Height Approach (NO G28 Z, NO heaters)",
            "G21",
            "G90",
            f"G0 Z{safe_approach:.3f} F{machine.z_speed_mm_min:.0f} ; Approach high above estimated {estimated_stack_mm:.1f} mm stack",
            f"G0 X{tx:.3f} Y{ty:.3f} F{machine.travel_speed_mm_min:.0f} ; Position above notebook surface",
            "M0 ; Measure paper surface height and enter value in Manual Calibration",
        ]
        return CalibrationOperationResult(
            operation_name="Measure Paper Surface Z",
            description="Positions carriage high above installed plate/notebook to measure surface reference.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Never issue G28 Z while notebook is installed.",
                "Record measured surface reference + notebook thickness in Manual Calibration.",
            ],
        )

    def generate_pen_contact_jog_move(
        self,
        machine: MachineProfile,
        *,
        target_z_mm: float,
        measured_surface_z_mm: float,
        pen_tip_offset_mm: float = 10.0,
        pen_mount_type: Literal["spring_loaded", "rigid"] = "spring_loaded",
        max_compression_mm: float = 1.5,
    ) -> CalibrationOperationResult:
        """Low-force Z jog to verify exact paper contact within mechanical and >=10mm nozzle limits."""
        allowance = 0.25 if pen_mount_type == "rigid" else max_compression_mm
        safe_floor = measured_surface_z_mm + pen_tip_offset_mm - allowance
        if target_z_mm < safe_floor - 0.01:
            raise MachineConfigError(
                f"Blocked unsafe jog Z={target_z_mm:.2f} mm: would force {pen_mount_type} pen past "
                f"safe floor {safe_floor:.2f} mm into paper/bed."
            )
        center_nozzle = paper_to_machine_point(
            machine.paper_width_mm * 0.5,
            machine.paper_height_mm * 0.5,
            paper_width_mm=machine.paper_width_mm,
            paper_height_mm=machine.paper_height_mm,
            origin_x_mm=machine.origin_x_mm,
            origin_y_mm=machine.origin_y_mm,
            pen_offset_x_mm=machine.pen_offset_x_mm,
            pen_offset_y_mm=machine.pen_offset_y_mm,
        )
        if not machine.is_point_within_usable_bounds(center_nozzle.x, center_nozzle.y):
            ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
            cx, cy = (ux0 + ux1) * 0.5, (uy0 + uy1) * 0.5
        else:
            cx, cy = center_nozzle.x, center_nozzle.y

        approach_z = min(machine.max_z_mm, target_z_mm + 8.0)
        slow_z_f = min(machine.z_speed_mm_min, 240.0)
        lines = [
            "; Manual Calibration Test: Low-Force Pen Contact Check (XYZ only, NO heaters)",
            "G21",
            "G90",
            f"G0 Z{approach_z:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{cx:.3f} Y{cy:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{target_z_mm:.3f} F{slow_z_f:.0f} ; Slow controlled lower to test paper contact",
            "M0 ; Inspect pen contact & confirm nozzle remains >= 10 mm above notebook",
            f"G0 Z{approach_z:.3f} F{machine.z_speed_mm_min:.0f}",
        ]
        return CalibrationOperationResult(
            operation_name="Low-Force Pen Contact Test",
            description="Slowly lowers carriage at <=240 mm/min so pen contacts paper cleanly without forcing mount.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                f"Safe mechanical floor enforced: carriage Z >= {safe_floor:.2f} mm ({pen_mount_type}).",
                "Confirm nozzle tip remains >= 10 mm clear of notebook at contact.",
            ],
        )

    def generate_pen_up_clearance_check(
        self,
        machine: MachineProfile,
        *,
        pen_contact_z_mm: float,
        pen_up_z_mm: float,
        safe_travel_z_mm: float,
    ) -> CalibrationOperationResult:
        """Safe non-writing clearance dry run over paper perimeter at Pen-Up Z (using signed offsets)."""
        if pen_up_z_mm < pen_contact_z_mm + 2.0:
            raise MachineConfigError(
                f"Pen-Up Z ({pen_up_z_mm:.2f} mm) must clear Pen Contact ({pen_contact_z_mm:.2f} mm) by >= 2.0 mm."
            )
        if safe_travel_z_mm < pen_up_z_mm:
            raise MachineConfigError("Safe travel Z must be >= Pen-Up Z.")
        fits, _ = machine.paper_fits_usable_area()
        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
        if fits:
            x0, y0, x1, y1 = paper_footprint_nozzle_bounds(
                paper_width_mm=machine.paper_width_mm,
                paper_height_mm=machine.paper_height_mm,
                origin_x_mm=machine.origin_x_mm + machine.paper_start_x_mm,
                origin_y_mm=machine.origin_y_mm + machine.paper_start_y_mm,
                pen_offset_x_mm=machine.pen_offset_x_mm,
                pen_offset_y_mm=machine.pen_offset_y_mm,
            )
        else:
            x0, y0, x1, y1 = ux0 + 10.0, uy0 + 10.0, ux1 - 10.0, uy1 - 10.0

        lines = [
            "; Manual Calibration Test: Non-Writing Pen-Up Clearance Perimeter (XYZ only, NO heaters)",
            "G21",
            "G90",
            f"G0 Z{safe_travel_z_mm:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{x0:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 Z{pen_up_z_mm:.3f} F{machine.z_speed_mm_min:.0f} ; Lower only to Pen-Up clearance",
            f"G0 X{x1:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 X{x1:.3f} Y{y1:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 X{x0:.3f} Y{y1:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 X{x0:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 Z{safe_travel_z_mm:.3f} F{machine.z_speed_mm_min:.0f} ; Return to Safe Travel Z",
        ]
        return CalibrationOperationResult(
            operation_name="Pen-Up & Clip Clearance Dry Run",
            description="Traces paper perimeter at Pen-Up Z using signed nozzle carriage transforms.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Confirm BOTH the pen tip AND side-mounted nozzle clear notebook, spine, and clips at all 4 corners.",
            ],
        )

    def generate_safe_small_calibration_pattern(
        self,
        machine: MachineProfile,
    ) -> CalibrationOperationResult:
        """Compact 30x30mm test box using calibrated Z + signed XY transforms (no G28 Z, no heaters)."""
        ps = machine.paper_surface
        ok, errs = ps.validate_calibration_state(
            max_z_mm=machine.max_z_mm,
            min_z_mm=machine.min_allowed_z_mm,
        )
        if not ok:
            raise MachineConfigError("; ".join(errs))

        z_down = machine.effective_z_pen_down()
        z_up = machine.effective_z_pen_up()
        z_safe = machine.effective_safe_z()
        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
        cx, cy = (ux0 + ux1) * 0.5, (uy0 + uy1) * 0.5
        half = 15.0
        x0, y0, x1, y1 = max(ux0, cx - half), max(uy0, cy - half), min(ux1, cx + half), min(uy1, cy + half)
        write_f = min(machine.writing_speed_mm_min, 1200.0)

        lines = [
            "; HandWrite Studio - Small Safe Calibration Pattern (30x30 mm, XYZ only)",
            *machine.startup_sequence_for_job(decimal_places=3),
            f"G0 X{x0:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{min(machine.z_speed_mm_min, 300.0):.0f}",
            f"G1 X{x1:.3f} Y{y0:.3f} F{write_f:.0f}",
            f"G1 X{x1:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G1 X{x0:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G1 X{x0:.3f} Y{y0:.3f} F{write_f:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            *machine.end_sequence_for_job(decimal_places=3),
        ]
        return CalibrationOperationResult(
            operation_name="Small Safe Calibration Pattern",
            description="Draws a compact 30x30 mm test box at manually calibrated Z height.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                f"Uses calibrated Z_down={z_down:.3f} mm, Z_up={z_up:.3f} mm, Z_safe={z_safe:.3f} mm.",
                "Always dry-run Z clearance before ink contact and monitor the first lower carefully.",
            ],
        )

    def generate_origin_check(self, machine: MachineProfile) -> CalibrationOperationResult:
        nozzle_pt = paper_to_machine_point(
            0.0,
            machine.paper_height_mm,
            paper_width_mm=machine.paper_width_mm,
            paper_height_mm=machine.paper_height_mm,
            origin_x_mm=machine.origin_x_mm + machine.paper_start_x_mm,
            origin_y_mm=machine.origin_y_mm + machine.paper_start_y_mm,
            pen_offset_x_mm=machine.pen_offset_x_mm,
            pen_offset_y_mm=machine.pen_offset_y_mm,
        )
        if not machine.is_point_within_usable_bounds(nozzle_pt.x, nozzle_pt.y):
            raise MachineConfigError(
                f"Transformed nozzle carriage origin ({nozzle_pt.x:.2f}, {nozzle_pt.y:.2f}) falls outside usable bounds "
                f"X[{machine.usable_min_x_mm:.1f}, {machine.usable_max_x_mm:.1f}] "
                f"Y[{machine.usable_min_y_mm:.1f}, {machine.usable_max_y_mm:.1f}]."
            )
        z_safe = machine.effective_safe_z()
        z_up = machine.effective_z_pen_up()
        lines = [
            f"; Manual Calibration Test: Move Pen Tip to Paper Origin (offset {OFFSET_CONVENTION})",
            "; Heaters NOT commanded (0C ambient)",
            "G21",
            "G90",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{nozzle_pt.x:.3f} Y{nozzle_pt.y:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            "M0 ; Inspect pen tip alignment with paper bottom-left corner",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}",
        ]
        return CalibrationOperationResult(
            operation_name="Verify XY Origin",
            description="Moves nozzle carriage so the side-mounted pen tip hovers over paper front-left corner.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                f"Commanded nozzle XY=({nozzle_pt.x:.2f}, {nozzle_pt.y:.2f}) places pen tip at ({machine.origin_x_mm + machine.paper_start_x_mm:.2f}, {machine.origin_y_mm + machine.paper_start_y_mm:.2f}).",
                "Verify the pen tip sits over paper front-left corner and the nozzle stays clear of the paper/clips.",
            ],
        )

    def generate_xy_boundary_test(self, machine: MachineProfile) -> CalibrationOperationResult:
        fits, msg = machine.paper_fits_usable_area()
        if not fits:
            raise MachineConfigError(msg)
        x0, y0, x1, y1 = paper_footprint_nozzle_bounds(
            paper_width_mm=machine.paper_width_mm,
            paper_height_mm=machine.paper_height_mm,
            origin_x_mm=machine.origin_x_mm + machine.paper_start_x_mm,
            origin_y_mm=machine.origin_y_mm + machine.paper_start_y_mm,
            pen_offset_x_mm=machine.pen_offset_x_mm,
            pen_offset_y_mm=machine.pen_offset_y_mm,
        )
        z_safe = machine.effective_safe_z()
        z_up = machine.effective_z_pen_up()
        lines = [
            "; Manual Calibration Test: Dry-Run Paper Perimeter (Pen Up, Signed Offsets)",
            "; Heaters NOT commanded (0C ambient)",
            "G21",
            "G90",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{x0:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{x1:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 X{x1:.3f} Y{y1:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 X{x0:.3f} Y{y1:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 X{x0:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}",
        ]
        return CalibrationOperationResult(
            operation_name="Test XY Movement",
            description="Traces paper perimeter with pen tip at Pen-Up Z via transformed nozzle coordinates.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Verify pen stays inside paper perimeter and nozzle carriage stays within bed limits.",
            ],
        )

    def generate_z_pen_test(
        self,
        machine: MachineProfile,
        *,
        test_contact: bool = False,
    ) -> CalibrationOperationResult:
        nozzle_center = paper_to_machine_point(
            machine.paper_width_mm * 0.5,
            machine.paper_height_mm * 0.5,
            paper_width_mm=machine.paper_width_mm,
            paper_height_mm=machine.paper_height_mm,
            origin_x_mm=machine.origin_x_mm + machine.paper_start_x_mm,
            origin_y_mm=machine.origin_y_mm + machine.paper_start_y_mm,
            pen_offset_x_mm=machine.pen_offset_x_mm,
            pen_offset_y_mm=machine.pen_offset_y_mm,
        )
        if not machine.is_point_within_usable_bounds(nozzle_center.x, nozzle_center.y):
            raise MachineConfigError(
                f"Transformed paper center ({nozzle_center.x:.2f}, {nozzle_center.y:.2f}) is outside usable bounds."
            )

        z_down = machine.effective_z_pen_down()
        z_up = machine.effective_z_pen_up()
        z_safe = machine.effective_safe_z()
        lines = [
            "; Manual Calibration Test: Z Pen-Up / Pen-Down Contact Check (XYZ only, NO heaters)",
            "G21",
            "G90",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{nozzle_center.x:.3f} Y{nozzle_center.y:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
        ]
        if test_contact:
            lines.extend(
                [
                    "M0 ; Confirm pen clears paper at Pen-Up Z before lowering",
                    f"G1 Z{z_down:.3f} F{min(machine.z_speed_mm_min, 300.0):.0f} ; Lower slowly to Pen-Down Z",
                    "M0 ; Inspect paper contact and verify >= 10 mm nozzle clearance",
                    f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
                ]
            )
        lines.append(f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}")
        return CalibrationOperationResult(
            operation_name="Z Contact & Pressure Test" if test_contact else "Z Pen-Up Position Check",
            description="Moves pen tip to paper center and checks configured Z pen-up/pen-down heights.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                f"Configured Z Pen-Up: {z_up:.3f} mm, Effective Pen-Down: {z_down:.3f} mm.",
                "Nozzle remains clear of paper surface while pen contacts.",
            ],
        )

    def generate_calibration_pattern(
        self,
        machine: MachineProfile,
        *,
        test_speed_mm_min: float | None = None,
    ) -> CalibrationOperationResult:
        """Generate a calibration square, crosshair, and diagonals mapped via signed nozzle transforms."""
        fits, msg = machine.paper_fits_usable_area()
        if not fits:
            raise MachineConfigError(msg)

        z_down = machine.effective_z_pen_down()
        z_up = machine.effective_z_pen_up()
        write_f = test_speed_mm_min or machine.writing_speed_mm_min
        if write_f <= 0 or write_f > machine.max_xy_speed_mm_min:
            raise MachineConfigError(f"Invalid test writing speed: {write_f}")

        ox, oy, x_end, y_end = paper_footprint_nozzle_bounds(
            paper_width_mm=machine.paper_width_mm,
            paper_height_mm=machine.paper_height_mm,
            origin_x_mm=machine.origin_x_mm + machine.paper_start_x_mm,
            origin_y_mm=machine.origin_y_mm + machine.paper_start_y_mm,
            pen_offset_x_mm=machine.pen_offset_x_mm,
            pen_offset_y_mm=machine.pen_offset_y_mm,
        )
        margin = 15.0
        box_w = min(60.0, max(20.0, (x_end - ox) - 2 * margin))
        box_h = min(60.0, max(20.0, (y_end - oy) - 2 * margin))
        x0 = ox + margin
        y0 = oy + margin
        x1 = x0 + box_w
        y1 = y0 + box_h
        xm = (x0 + x1) * 0.5
        ym = (y0 + y1) * 0.5

        lines = [
            "; HandWrite Studio - Manual Calibration Pattern (XYZ only, signed offsets)",
            *machine.startup_sequence_for_job(decimal_places=3),
            f"G0 X{x0:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G1 X{x1:.3f} Y{y0:.3f} F{write_f:.0f}",
            f"G1 X{x1:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G1 X{x0:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G1 X{x0:.3f} Y{y0:.3f} F{write_f:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{x0:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G1 X{x1:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{x1:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G1 X{x0:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{xm:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G1 X{xm:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{x0:.3f} Y{ym:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G1 X{x1:.3f} Y{ym:.3f} F{write_f:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            *machine.end_sequence_for_job(decimal_places=3),
        ]
        return CalibrationOperationResult(
            operation_name="Calibration Pattern",
            description=f"Draws a {box_w:.0f}x{box_h:.0f} mm test square with diagonals and crosshair.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Measure the drawn square to verify XY offset accuracy and corner clearance.",
            ],
        )
