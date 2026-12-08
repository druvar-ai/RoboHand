"""Printer calibration G-code snippet generators and verification workflow."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from core.exceptions import MachineConfigError
from core.printer.machine_profile import MachineProfile


@dataclass(frozen=True)
class CalibrationOperationResult:
    """Generated G-code and operator safety checklist for a single calibration step."""

    operation_name: str
    description: str
    gcode_text: str
    safety_notes: list[str]


class CalibrationService:
    """Generates safe, non-destructive calibration test G-code for Anycubic Kobra 2 Neo.

    Never emits firmware-overwriting commands (M500, M851, heating, or extrusion).
    """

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
            "; Calibration Step 1: Bare-Bed Home Axes (Notebook Removed)",
            "M104 S0 ; Ensure nozzle heater OFF (0C)",
            "M140 S0 ; Ensure heated bed OFF (0C)",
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
                "Remove the notebook and writing material before bare-bed Z homing and auto-leveling.",
                "Confirm the mounted pen tip does not strike the bed or obstruct the inductive Z probe.",
                "Does NOT modify firmware Z-offset (M851) or EEPROM (M500).",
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
        """Wizard Step 2: Bare-bed homing and optional inductive auto-leveling with strict notebook block."""
        if not notebook_removed_confirmed:
            raise MachineConfigError(
                "BLOCKED: Remove the notebook and writing material before bare-bed Z homing and auto-leveling."
            )
        lift_z = max(machine.effective_safe_z(), loading_clearance_mm)
        lines = [
            "; Paper Surface Wizard Step 2: Bare-Bed Reference Home & Auto-Level",
            "M104 S0 ; Ensure nozzle heater OFF (0C)",
            "M140 S0 ; Ensure heated bed OFF (0C)",
            "G21 ; Millimeters",
            "G90 ; Absolute positioning",
            "G28 X Y Z ; Establish bare-bed X/Y/Z reference (bed confirmed clear)",
        ]
        if include_auto_level:
            lines.append("G29 ; Bare-bed inductive probe leveling (ONLY permitted with bed empty)")
        lines.append(f"G0 Z{lift_z:.3f} F{machine.z_speed_mm_min:.0f} ; Raise high for safe notebook loading")
        return CalibrationOperationResult(
            operation_name="Bare-Bed Home & Level",
            description="Establishes the bare-bed Z reference and lifts carriage to load plate/notebook safely.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Do NOT run G28 Z or G29 auto-leveling with the notebook installed.",
                f"Carriage lifts to Z={lift_z:.1f} mm after homing so notebook and plate can be placed safely.",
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
        """Wizard Step 3: Move above notebook at generous clearance without G28 Z so operator measures surface height."""
        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
        tx = x_mm if x_mm is not None else (ux0 + ux1) * 0.5
        ty = y_mm if y_mm is not None else (uy0 + uy1) * 0.5
        safe_approach = min(machine.max_z_mm - 5.0, max(machine.effective_safe_z(), estimated_stack_mm + 20.0))
        lines = [
            "; Paper Surface Wizard Step 3: Surface Height Approach (NO G28 Z)",
            "M104 S0 ; Ensure nozzle heater OFF (0C)",
            "M140 S0 ; Ensure heated bed OFF (0C)",
            "G21",
            "G90",
            f"G0 Z{safe_approach:.3f} F{machine.z_speed_mm_min:.0f} ; Approach high above estimated {estimated_stack_mm:.1f} mm stack",
            f"G0 X{tx:.3f} Y{ty:.3f} F{machine.travel_speed_mm_min:.0f} ; Move over center of notebook",
            "M0 ; Measure actual paper surface height relative to established bare-bed Z reference",
        ]
        return CalibrationOperationResult(
            operation_name="Measure Paper Surface Z",
            description="Positions head safely above installed plate/notebook to measure actual surface height.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Never issue G28 Z during this step.",
                "Record total measured height (plate + spacer + mount + notebook) on the Paper Surface wizard.",
            ],
        )

    def generate_pen_contact_jog_move(
        self,
        machine: MachineProfile,
        *,
        target_z_mm: float,
        measured_surface_z_mm: float,
        pen_tip_offset_mm: float = 0.0,
        pen_mount_type: Literal["spring_loaded", "rigid"] = "spring_loaded",
        max_compression_mm: float = 1.5,
    ) -> CalibrationOperationResult:
        """Wizard Step 4: Low-force Z jog to calibrate exact paper contact within mechanical mount limits."""
        allowance = 0.25 if pen_mount_type == "rigid" else max_compression_mm
        safe_floor = measured_surface_z_mm + pen_tip_offset_mm - allowance
        if target_z_mm < safe_floor - 0.01:
            raise MachineConfigError(
                f"Blocked unsafe jog Z={target_z_mm:.2f} mm: would force {pen_mount_type} pen past "
                f"safe floor {safe_floor:.2f} mm into paper/bed."
            )
        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
        cx, cy = (ux0 + ux1) * 0.5, (uy0 + uy1) * 0.5
        approach_z = min(machine.max_z_mm, target_z_mm + 8.0)
        slow_z_f = min(machine.z_speed_mm_min, 240.0)
        lines = [
            "; Paper Surface Wizard Step 4: Low-Force Pen Contact Calibration (NO G28 Z)",
            "M104 S0 ; Ensure nozzle heater OFF (0C)",
            "M140 S0 ; Ensure heated bed OFF (0C)",
            "G21",
            "G90",
            f"G0 Z{approach_z:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{cx:.3f} Y{cy:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{target_z_mm:.3f} F{slow_z_f:.0f} ; Slow controlled lower to test paper kiss contact",
            "M0 ; Inspect pen contact/spring compression; jog up/down cleanly until ideal",
            f"G0 Z{approach_z:.3f} F{machine.z_speed_mm_min:.0f}",
        ]
        return CalibrationOperationResult(
            operation_name="Low-Force Pen Contact Test",
            description="Slowly lowers pen at <=240 mm/min to verify paper contact without crushing mount.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                f"Safe mechanical floor enforced: Z >= {safe_floor:.2f} mm ({pen_mount_type}).",
                "Watch closely at paper contact; keep hand near power switch on initial touch.",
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
        """Wizard Step 5: Safe non-writing clearance dry run over paper perimeter at Pen-Up Z."""
        if pen_up_z_mm < pen_contact_z_mm + 2.0:
            raise MachineConfigError(
                f"Pen-Up Z ({pen_up_z_mm:.2f} mm) must clear Pen Contact ({pen_contact_z_mm:.2f} mm) by >= 2.0 mm."
            )
        if safe_travel_z_mm < pen_up_z_mm:
            raise MachineConfigError("Safe travel Z must be >= Pen-Up Z.")
        fits, msg = machine.paper_fits_usable_area()
        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
        if fits:
            x0 = machine.origin_x_mm + machine.pen_offset_x_mm
            y0 = machine.origin_y_mm + machine.pen_offset_y_mm
            x1 = min(ux1, x0 + machine.paper_width_mm)
            y1 = min(uy1, y0 + machine.paper_height_mm)
        else:
            x0, y0, x1, y1 = ux0 + 10.0, uy0 + 10.0, ux1 - 10.0, uy1 - 10.0

        lines = [
            "; Paper Surface Wizard Step 5: Non-Writing Pen-Up Clearance Test (NO G28 Z)",
            "M104 S0 ; Ensure nozzle heater OFF (0C)",
            "M140 S0 ; Ensure heated bed OFF (0C)",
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
            description="Traces perimeter at calibrated Pen-Up Z without touching the notebook.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Confirm the pen tip clears the notebook, spine, tape, and all binder clips at all 4 corners.",
            ],
        )

    def generate_safe_small_calibration_pattern(
        self,
        machine: MachineProfile,
    ) -> CalibrationOperationResult:
        """Final physical test step: small 30x30mm square using calibrated paper-surface Z and NO G28 Z."""
        ps = machine.paper_surface
        ok, errs = ps.validate_calibration_state(
            max_z_mm=machine.max_z_mm,
            min_z_mm=machine.min_allowed_z_mm,
        )
        if not ok:
            raise MachineConfigError("; ".join(errs))

        z_down = ps.to_machine_z(0.0, max_z_mm=machine.max_z_mm, min_z_mm=machine.min_allowed_z_mm)
        z_up = ps.to_machine_z(ps.pen_up_clearance_mm, max_z_mm=machine.max_z_mm, min_z_mm=machine.min_allowed_z_mm)
        z_safe = machine.effective_safe_z()
        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
        cx, cy = (ux0 + ux1) * 0.5, (uy0 + uy1) * 0.5
        half = 15.0
        x0, y0, x1, y1 = max(ux0, cx - half), max(uy0, cy - half), min(ux1, cx + half), min(uy1, cy + half)
        write_f = min(machine.writing_speed_mm_min, 1200.0)

        lines = [
            "; HandWrite Studio - Small Safe Calibration Pattern (30x30 mm)",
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
            description="Draws a compact 30x30 mm test box at calibrated paper-surface Z height.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                f"Uses calibrated Z_down={z_down:.3f} mm, Z_up={z_up:.3f} mm, Z_safe={z_safe:.3f} mm.",
                "Always dry-run Z clearance before ink contact and monitor the first lower carefully.",
            ],
        )

    def generate_origin_check(self, machine: MachineProfile) -> CalibrationOperationResult:
        ox = machine.origin_x_mm + machine.pen_offset_x_mm
        oy = machine.origin_y_mm + machine.pen_offset_y_mm
        if not machine.is_point_within_usable_bounds(ox, oy):
            raise MachineConfigError(
                f"Configured origin ({ox:.2f}, {oy:.2f}) falls outside usable bounds."
            )
        z_safe = machine.effective_safe_z()
        z_up = machine.effective_z_pen_up()
        lines = [
            "; Calibration Step 2: Move to Paper XY Origin (Pen Up)",
            "M104 S0 ; Ensure nozzle heater OFF (0C)",
            "M140 S0 ; Ensure heated bed OFF (0C)",
            "G21",
            "G90",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{ox:.3f} Y{oy:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            "M0 ; Inspect pen tip alignment with paper bottom-left corner",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}",
        ]
        return CalibrationOperationResult(
            operation_name="Verify XY Origin",
            description="Moves the pen tip above the configured paper corner origin at pen-up Z.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Verify the pen tip sits directly above the bottom-left corner of your paper.",
                "Adjust origin_x_mm / origin_y_mm or pen_offset_x_mm / pen_offset_y_mm if offset.",
            ],
        )

    def generate_xy_boundary_test(self, machine: MachineProfile) -> CalibrationOperationResult:
        fits, msg = machine.paper_fits_usable_area()
        if not fits:
            raise MachineConfigError(msg)
        x0 = machine.origin_x_mm + machine.pen_offset_x_mm
        y0 = machine.origin_y_mm + machine.pen_offset_y_mm
        x1 = x0 + machine.paper_width_mm
        y1 = y0 + machine.paper_height_mm
        z_safe = machine.effective_safe_z()
        z_up = machine.effective_z_pen_up()
        lines = [
            "; Calibration Step 3: Dry-Run Paper Perimeter (Pen Up)",
            "M104 S0 ; Ensure nozzle heater OFF (0C)",
            "M140 S0 ; Ensure heated bed OFF (0C)",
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
            description="Traces the configured paper perimeter at Pen-Up Z without touching paper.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Watch for binder clips or paper tape interference at all four corners.",
            ],
        )

    def generate_z_pen_test(
        self,
        machine: MachineProfile,
        *,
        test_contact: bool = False,
    ) -> CalibrationOperationResult:
        cx = machine.origin_x_mm + machine.pen_offset_x_mm + machine.paper_width_mm * 0.5
        cy = machine.origin_y_mm + machine.pen_offset_y_mm + machine.paper_height_mm * 0.5
        if not machine.is_point_within_usable_bounds(cx, cy):
            raise MachineConfigError("Paper center is outside usable machine bounds.")

        z_down = machine.effective_z_pen_down()
        z_up = machine.effective_z_pen_up()
        z_safe = machine.effective_safe_z()
        lines = [
            "; Calibration Step 4/5/6: Z Pen-Up / Pen-Down Contact Check",
            "M104 S0 ; Ensure nozzle heater OFF (0C)",
            "M140 S0 ; Ensure heated bed OFF (0C)",
            "G21",
            "G90",
            f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G0 X{cx:.3f} Y{cy:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
        ]
        if test_contact:
            lines.extend(
                [
                    "M0 ; Confirm pen clears paper at Pen-Up Z before lowering",
                    f"G1 Z{z_down:.3f} F{machine.z_speed_mm_min:.0f} ; Lower to Pen-Down Z",
                    "M0 ; Inspect paper contact and spring pressure",
                    f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
                ]
            )
        lines.append(f"G0 Z{z_safe:.3f} F{machine.z_speed_mm_min:.0f}")
        return CalibrationOperationResult(
            operation_name="Z Contact & Pressure Test" if test_contact else "Z Pen-Up Position Check",
            description="Moves to paper center and tests configured Z pen-up/pen-down heights.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                f"Configured Z Pen-Up: {z_up:.3f} mm, Effective Pen-Down: {z_down:.3f} mm.",
                "Use a compliant/spring-loaded pen holder to avoid damaging the bed or pen tip.",
            ],
        )

    def generate_calibration_pattern(
        self,
        machine: MachineProfile,
        *,
        test_speed_mm_min: float | None = None,
    ) -> CalibrationOperationResult:
        """Generate a calibration square, crosshair, diagonal, and speed-test pattern."""
        fits, msg = machine.paper_fits_usable_area()
        if not fits:
            raise MachineConfigError(msg)

        z_down = machine.effective_z_pen_down()
        z_up = machine.effective_z_pen_up()
        write_f = test_speed_mm_min or machine.writing_speed_mm_min
        if write_f <= 0 or write_f > machine.max_xy_speed_mm_min:
            raise MachineConfigError(f"Invalid test writing speed: {write_f}")

        ox = machine.origin_x_mm + machine.pen_offset_x_mm
        oy = machine.origin_y_mm + machine.pen_offset_y_mm
        margin = 15.0
        box_w = min(60.0, max(20.0, machine.paper_width_mm - 2 * margin))
        box_h = min(60.0, max(20.0, machine.paper_height_mm - 2 * margin))
        x0 = ox + margin
        y0 = oy + margin
        x1 = x0 + box_w
        y1 = y0 + box_h
        xm = (x0 + x1) * 0.5
        ym = (y0 + y1) * 0.5

        lines = [
            "; HandWrite Studio - Physical Calibration Pattern",
            "; Draws a calibration box, diagonals, crosshair, and pressure/speed test lines",
            *machine.startup_sequence_for_job(decimal_places=3),
            # Square perimeter
            f"G0 X{x0:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G1 X{x1:.3f} Y{y0:.3f} F{write_f:.0f}",
            f"G1 X{x1:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G1 X{x0:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G1 X{x0:.3f} Y{y0:.3f} F{write_f:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            # Diagonal 1
            f"G0 X{x0:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G1 X{x1:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            # Diagonal 2
            f"G0 X{x1:.3f} Y{y0:.3f} F{machine.travel_speed_mm_min:.0f}",
            f"G1 Z{z_down:.3f} F{machine.z_speed_mm_min:.0f}",
            f"G1 X{x0:.3f} Y{y1:.3f} F{write_f:.0f}",
            f"G0 Z{z_up:.3f} F{machine.z_speed_mm_min:.0f}",
            # Center crosshair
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
            description=f"Draws a {box_w:.0f}x{box_h:.0f} mm calibration square with diagonals and crosshair.",
            gcode_text="\n".join(lines) + "\n",
            safety_notes=[
                "Measure the drawn square with a ruler to confirm XY scale accuracy and corner clearance.",
                "Inspect pen-up diagonal transitions for any stray drag marks on paper.",
            ],
        )
