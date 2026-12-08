"""Strict G-code validator for pen-plotting safety on Anycubic Kobra 2 Neo."""

from __future__ import annotations

import math
import re

from core.gcode.models import ValidationIssue, ValidationReport
from core.printer.machine_profile import MachineProfile

_TOKEN_RE = re.compile(r"^([A-Z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))$")

ALLOWED_COMMANDS = {
    "G0", "G1", "G4", "G21", "G28", "G90",
    "M0", "M25", "M84", "M104", "M117", "M140", "M204", "M400",
}

FORBIDDEN_COMMANDS = {
    "G20": "Inch units (G20) are forbidden; only metric millimeters (G21) are allowed.",
    "G91": "Relative positioning (G91) is forbidden; only absolute positioning (G90) is allowed.",
    "G92": "Coordinate/extruder reset (G92) is forbidden.",
    "M82": "Extruder absolute mode (M82) is forbidden for pen plotting.",
    "M83": "Extruder relative mode (M83) is forbidden for pen plotting.",
    "M109": "Hotend heating wait (M109) is forbidden for pen plotting; heaters must remain 0C.",
    "M190": "Bed heating wait (M190) is forbidden for pen plotting; heaters must remain 0C.",
    "M106": "Part cooling fan command (M106) is not permitted.",
    "M500": "EEPROM write (M500) is forbidden to protect printer firmware settings.",
    "M502": "EEPROM factory reset (M502) is forbidden.",
    "M851": "Firmware Z-offset modification (M851) is forbidden.",
}


class GCodeValidator:
    """Validates generated or user-supplied plotting G-code against machine safety limits."""

    def validate(self, gcode_text: str, machine: MachineProfile) -> ValidationReport:
        errors: list[ValidationIssue] = []
        warnings: list[ValidationIssue] = []

        if not gcode_text or not gcode_text.strip():
            errors.append(
                ValidationIssue(
                    severity="ERROR",
                    line_number=0,
                    code="EMPTY_GCODE",
                    message="G-code content is empty.",
                )
            )
            return ValidationReport(is_valid=False, errors=errors, warnings=warnings)

        lines = gcode_text.splitlines()
        command_count = 0
        pen_down_moves = 0
        pen_up_moves = 0
        saw_g21 = False
        saw_g90 = False
        motion_commands = 0

        cur_x: float | None = None
        cur_y: float | None = None
        cur_z: float | None = None
        ps = machine.paper_surface
        raised_surface = ps.is_raised_surface_active()
        surface_checks_active = raised_surface or ps.is_calibrated
        z_threshold = (machine.effective_z_pen_up() + machine.effective_z_pen_down()) * 0.5
        saw_startup_xy = False
        startup_max_z_seen: float | None = None

        if raised_surface and (not ps.is_calibrated or not ps.calibration_confirmed):
            errors.append(
                ValidationIssue(
                    severity="ERROR",
                    line_number=0,
                    code="PAPER_SURFACE_UNCALIBRATED",
                    message=(
                        f"Paper surface calibration is missing for raised setup "
                        f"(estimated stack {ps.estimated_stack_height_mm():.1f} mm). "
                        "Run Paper Surface Z Calibration before validating/running G-code."
                    ),
                )
            )
        if surface_checks_active:
            if ps.coordinate_reference_lost or not ps.bare_bed_reference_valid:
                errors.append(
                    ValidationIssue(
                        severity="ERROR",
                        line_number=0,
                        code="COORDINATE_REFERENCE_LOST",
                        message=(
                            ps.reference_lost_reason
                            or "Machine coordinate reference is lost or bare-bed reference is unverified."
                        ),
                    )
                )
            cal_ok, cal_errs = ps.validate_calibration_state(
                max_z_mm=machine.max_z_mm,
                min_z_mm=machine.min_allowed_z_mm,
            )
            if ps.is_calibrated and not cal_ok:
                for ce in cal_errs:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=0,
                            code="PAPER_SURFACE_INVALID",
                            message=ce,
                        )
                    )

        xs: list[float] = []
        ys: list[float] = []
        zs: list[float] = []

        for line_idx, raw_line in enumerate(lines, start=1):
            code_part = raw_line.split(";", 1)[0].strip()
            if not code_part:
                continue

            # M117 displays arbitrary message text after command
            if code_part.upper().startswith("M117"):
                command_count += 1
                continue

            tokens = code_part.upper().split()
            cmd = tokens[0]

            if not _TOKEN_RE.match(cmd):
                errors.append(
                    ValidationIssue(
                        severity="ERROR",
                        line_number=line_idx,
                        code="MALFORMED_COMMAND",
                        message=f"Malformed command token '{cmd}'.",
                        raw_line=raw_line,
                    )
                )
                continue

            # Normalize G00 -> G0, G01 -> G1, etc.
            cmd_letter = cmd[0]
            cmd_num = int(float(cmd[1:])) if cmd[1:].isdigit() else cmd[1:]
            norm_cmd = f"{cmd_letter}{cmd_num}"

            if norm_cmd in FORBIDDEN_COMMANDS:
                errors.append(
                    ValidationIssue(
                        severity="ERROR",
                        line_number=line_idx,
                        code="FORBIDDEN_COMMAND",
                        message=FORBIDDEN_COMMANDS[norm_cmd],
                        raw_line=raw_line,
                    )
                )
                continue

            if norm_cmd not in ALLOWED_COMMANDS:
                errors.append(
                    ValidationIssue(
                        severity="ERROR",
                        line_number=line_idx,
                        code="UNRECOGNIZED_COMMAND",
                        message=f"Unrecognized or disallowed command '{norm_cmd}'.",
                        raw_line=raw_line,
                    )
                )
                continue

            command_count += 1
            if norm_cmd == "G21":
                saw_g21 = True
                continue
            if norm_cmd == "G90":
                saw_g90 = True
                continue
            if norm_cmd == "G28":
                # Validate axis letters only
                axes = [tok for tok in tokens[1:]]
                for tok in axes:
                    if tok not in {"X", "Y", "Z"}:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="MALFORMED_PARAM",
                                message=f"Invalid homing axis token '{tok}' on G28.",
                                raw_line=raw_line,
                            )
                        )
                homes_z = (not axes) or ("Z" in axes)
                homes_xy = (not axes) or ("X" in axes) or ("Y" in axes)
                if raised_surface or ps.notebook_installed:
                    if homes_z:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="UNSAFE_Z_HOMING_WITH_NOTEBOOK",
                                message=(
                                    "Z homing (G28 / G28 Z) is unsafe while a raised notebook/plate is installed "
                                    "and can crush the notebook between gantry and bed."
                                ),
                                raw_line=raw_line,
                            )
                        )
                    elif homes_xy and (not ps.allow_xy_homing_with_notebook or ps.xy_homing_obstructed):
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="UNSAFE_XY_HOMING_OBSTRUCTED",
                                message="X/Y homing while notebook is installed is disabled until clearance is verified.",
                                raw_line=raw_line,
                            )
                        )
                cur_x = 0.0
                cur_y = 0.0
                cur_z = 0.0 if homes_z else cur_z
                continue

            if norm_cmd in {"M0", "M25", "M84", "M400", "G4", "M104", "M140", "M204"}:
                if norm_cmd in {"M104", "M140"}:
                    s_val: float | None = None
                    for tok in tokens[1:]:
                        m = _TOKEN_RE.match(tok)
                        if m and m.group(1) == "S":
                            s_val = float(m.group(2))
                    if s_val is None or s_val != 0.0:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="FORBIDDEN_COMMAND",
                                message=(
                                    f"Heater command {norm_cmd} with S={s_val} is forbidden; "
                                    "only S0 (0C OFF) is permitted for pen plotting."
                                ),
                                raw_line=raw_line,
                            )
                        )
                if norm_cmd == "M204":
                    for tok in tokens[1:]:
                        m = _TOKEN_RE.match(tok)
                        if m and m.group(1) in {"P", "T", "R", "S"}:
                            val = float(m.group(2))
                            if val <= 0 or val > machine.max_accel_xy_mm_s2 * 1.5:
                                warnings.append(
                                    ValidationIssue(
                                        severity="WARNING",
                                        line_number=line_idx,
                                        code="HIGH_ACCEL",
                                        message=f"Acceleration {tok} exceeds configured limit.",
                                        raw_line=raw_line,
                                    )
                                )
                continue

            # Parse G0 / G1 parameters
            params: dict[str, float] = {}
            parse_ok = True
            for tok in tokens[1:]:
                m = _TOKEN_RE.match(tok)
                if not m:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="MALFORMED_PARAM",
                            message=f"Malformed parameter '{tok}'.",
                            raw_line=raw_line,
                        )
                    )
                    parse_ok = False
                    break
                axis, raw_val = m.group(1), m.group(2)
                if axis == "E":
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="EXTRUSION_FORBIDDEN",
                            message="Extruder axis 'E' is forbidden in pen-plotting G-code.",
                            raw_line=raw_line,
                        )
                    )
                    parse_ok = False
                    break
                if axis not in {"X", "Y", "Z", "F"}:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="DISALLOWED_AXIS",
                            message=f"Disallowed axis '{axis}' in G-code motion.",
                            raw_line=raw_line,
                        )
                    )
                    parse_ok = False
                    break
                if axis in params:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="DUPLICATE_AXIS",
                            message=f"Duplicate axis '{axis}' on single line.",
                            raw_line=raw_line,
                        )
                    )
                    parse_ok = False
                    break
                val = float(raw_val)
                if not math.isfinite(val):
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="INVALID_COORDINATE",
                            message=f"Non-finite value for axis '{axis}'.",
                            raw_line=raw_line,
                        )
                    )
                    parse_ok = False
                    break
                params[axis] = val

            if not parse_ok:
                continue

            motion_commands += 1
            has_xy = "X" in params or "Y" in params
            has_z = "Z" in params

            if "F" in params:
                f_val = params["F"]
                if f_val <= 0:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="INVALID_SPEED",
                            message=f"Feedrate F={f_val} must be positive.",
                            raw_line=raw_line,
                        )
                    )
                elif has_z and not has_xy and f_val > machine.max_z_speed_mm_min:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="EXCESSIVE_Z_SPEED",
                            message=(
                                f"Z feedrate {f_val:.1f} mm/min exceeds machine max Z speed "
                                f"{machine.max_z_speed_mm_min:.1f} mm/min."
                            ),
                            raw_line=raw_line,
                        )
                    )
                elif has_xy and f_val > machine.max_xy_speed_mm_min:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="EXCESSIVE_XY_SPEED",
                            message=(
                                f"XY feedrate {f_val:.1f} mm/min exceeds machine max XY speed "
                                f"{machine.max_xy_speed_mm_min:.1f} mm/min."
                            ),
                            raw_line=raw_line,
                        )
                    )

            new_x = params.get("X", cur_x)
            new_y = params.get("Y", cur_y)
            new_z = params.get("Z", cur_z)

            if "Z" in params:
                z_val = params["Z"]
                zs.append(z_val)
                if not saw_startup_xy:
                    startup_max_z_seen = z_val if startup_max_z_seen is None else max(startup_max_z_seen, z_val)

                if z_val < machine.min_allowed_z_mm or z_val > machine.max_z_mm:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="UNSAFE_Z",
                            message=(
                                f"Z={z_val:.3f} mm outside allowed range "
                                f"[{machine.min_allowed_z_mm:.3f}, {machine.max_z_mm:.3f}]."
                            ),
                            raw_line=raw_line,
                        )
                    )
                else:
                    if surface_checks_active and z_val < ps.min_safe_contact_z() - 0.01:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="PEN_BELOW_PAPER_SURFACE",
                                message=(
                                    f"Z={z_val:.3f} mm is below safe paper contact limit "
                                    f"({ps.min_safe_contact_z():.3f} mm); risk of colliding with notebook/bed."
                                ),
                                raw_line=raw_line,
                            )
                        )
                    if surface_checks_active and norm_cmd == "G0" and z_val < ps.min_required_pen_up_z() - 0.01:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="PEN_UP_BELOW_SURFACE",
                                message=(
                                    f"Pen-up / rapid Z={z_val:.3f} mm fails to clear paper surface "
                                    f"(minimum required {ps.min_required_pen_up_z():.3f} mm)."
                                ),
                                raw_line=raw_line,
                            )
                        )
                    if z_val <= z_threshold:
                        pen_down_moves += 1
                    else:
                        pen_up_moves += 1
                        if surface_checks_active and z_val < ps.min_required_pen_up_z() - 0.01:
                            errors.append(
                                ValidationIssue(
                                    severity="ERROR",
                                    line_number=line_idx,
                                    code="PEN_UP_BELOW_SURFACE",
                                    message=(
                                        f"Pen-up Z={z_val:.3f} mm fails to clear paper surface "
                                        f"(minimum required {ps.min_required_pen_up_z():.3f} mm)."
                                    ),
                                    raw_line=raw_line,
                                )
                            )

            is_pen_down_now = new_z is not None and new_z <= z_threshold
            if has_xy:
                saw_startup_xy = True
                if new_z is None:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="UNKNOWN_Z_BEFORE_XY",
                            message="XY motion attempted before Z height was explicitly initialized.",
                            raw_line=raw_line,
                        )
                    )
                elif norm_cmd == "G0" and is_pen_down_now:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="RAPID_WHILE_PEN_DOWN",
                            message="Rapid travel move (G0 XY) is unsafe while pen is lowered.",
                            raw_line=raw_line,
                        )
                    )
                if norm_cmd == "G0" and surface_checks_active and new_z is not None and new_z < ps.min_required_pen_up_z() - 0.01:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="PEN_UP_BELOW_SURFACE",
                            message=(
                                f"Rapid XY travel attempted at Z={new_z:.3f} mm which fails to clear "
                                f"paper surface ({ps.min_required_pen_up_z():.3f} mm)."
                            ),
                            raw_line=raw_line,
                        )
                    )
                if "X" in params:
                    xs.append(params["X"])
                if "Y" in params:
                    ys.append(params["Y"])

                if new_x is not None and (new_x < 0.0 or new_x > machine.bed_width_mm):
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="OUT_OF_BED_X",
                            message=f"X={new_x:.3f} mm outside physical bed [0, {machine.bed_width_mm:.1f}].",
                            raw_line=raw_line,
                        )
                    )
                if new_y is not None and (new_y < 0.0 or new_y > machine.bed_depth_mm):
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="OUT_OF_BED_Y",
                            message=f"Y={new_y:.3f} mm outside physical bed [0, {machine.bed_depth_mm:.1f}].",
                            raw_line=raw_line,
                        )
                    )

                # While pen is down, coordinates MUST stay inside usable writing area
                if is_pen_down_now and new_x is not None and new_y is not None:
                    if not machine.is_point_within_usable_bounds(new_x, new_y):
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="OUT_OF_USABLE_BOUNDS",
                                message=(
                                    f"Pen-down coordinate ({new_x:.2f}, {new_y:.2f}) exceeds usable "
                                    f"writing bounds X[{machine.usable_min_x_mm:.1f}, {machine.usable_max_x_mm:.1f}] "
                                    f"Y[{machine.usable_min_y_mm:.1f}, {machine.usable_max_y_mm:.1f}]."
                                ),
                                raw_line=raw_line,
                            )
                        )
                    elif norm_cmd == "G1":
                        pen_down_moves += 1
                if new_x is not None and new_y is not None and new_z is not None:
                    env_ok, env_msg = ps.check_tool_collision_envelope(
                        new_x,
                        new_y,
                        new_z,
                        pen_offset_x_mm=machine.pen_offset_x_mm,
                        pen_offset_y_mm=machine.pen_offset_y_mm,
                        bed_width_mm=machine.bed_width_mm,
                        bed_depth_mm=machine.bed_depth_mm,
                    )
                    if not env_ok:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="TOOL_COLLISION_RISK",
                                message=env_msg,
                                raw_line=raw_line,
                            )
                        )

            cur_x, cur_y, cur_z = new_x, new_y, new_z

        if not saw_g21:
            errors.append(
                ValidationIssue(
                    severity="ERROR",
                    line_number=0,
                    code="MISSING_G21",
                    message="G-code must explicitly set metric units (G21).",
                )
            )
        if not saw_g90:
            errors.append(
                ValidationIssue(
                    severity="ERROR",
                    line_number=0,
                    code="MISSING_G90",
                    message="G-code must explicitly set absolute positioning (G90).",
                )
            )
        if motion_commands == 0:
            errors.append(
                ValidationIssue(
                    severity="ERROR",
                    line_number=0,
                    code="NO_MOTION",
                    message="G-code contains no motion commands.",
                )
            )

        if surface_checks_active and startup_max_z_seen is not None:
            min_safe_travel = ps.min_required_safe_travel_z()
            if startup_max_z_seen < min_safe_travel - 0.01:
                errors.append(
                    ValidationIssue(
                        severity="ERROR",
                        line_number=0,
                        code="INSUFFICIENT_SAFE_TRAVEL",
                        message=(
                            f"Initial safe travel Z ({startup_max_z_seen:.3f} mm) is below required clearance "
                            f"({min_safe_travel:.3f} mm) for configured paper surface."
                        ),
                    )
                )

        if not machine.is_calibrated:
            warnings.append(
                ValidationIssue(
                    severity="WARNING",
                    line_number=0,
                    code="MACHINE_UNCALIBRATED",
                    message="Machine profile is marked uncalibrated. Verify Z heights and paper origin before running.",
                )
            )

        # Diagram & high-lift plotting safety check
        if pen_down_moves > 0 and pen_up_moves == 0:
            warnings.append(
                ValidationIssue(
                    severity="WARNING",
                    line_number=0,
                    code="NO_PEN_LIFTS",
                    message="No pen-up transitions detected during plotting; confirm shapes/text will not drag.",
                )
            )

        return ValidationReport(
            is_valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            line_count=len(lines),
            command_count=command_count,
            pen_down_moves=pen_down_moves,
            pen_up_moves=pen_up_moves,
            min_x_seen=min(xs) if xs else None,
            max_x_seen=max(xs) if xs else None,
            min_y_seen=min(ys) if ys else None,
            max_y_seen=max(ys) if ys else None,
            min_z_seen=min(zs) if zs else None,
            max_z_seen=max(zs) if zs else None,
        )
