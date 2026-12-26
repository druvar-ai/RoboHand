"""Strict G-code validator for pen-plotting safety on Anycubic Kobra 2 Neo."""

from __future__ import annotations

import logging
import math
import re

from core.exceptions import MachineConfigError
from core.gcode.models import ValidationIssue, ValidationReport
from core.geometry.transforms import paper_footprint_nozzle_bounds
from core.printer.homing_safety import evaluate_homing_safety
from core.printer.machine_profile import MachineProfile

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"^([A-Z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))$")
_BOOK_THICKNESS_HEADER_RE = re.compile(
    r"^;\s*Book Thickness\s*\(mm\)\s*:\s*([+-]?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_PAGE_BOOK_COMMENT_RE = re.compile(
    r"^;\s*---\s*BEGIN PAGE\s+(\d+)\s*\(Book=([+-]?\d+(?:\.\d+)?)\s*mm",
    re.IGNORECASE,
)
_PAGE_ANY_COMMENT_RE = re.compile(
    r"^;\s*---\s*BEGIN PAGE\s+(\d+)",
    re.IGNORECASE,
)

ALLOWED_COMMANDS = {
    "G0", "G1", "G4", "G21", "G28", "G90",
    "M0", "M25", "M84", "M117", "M204", "M400",
}

FORBIDDEN_COMMANDS = {
    "G20": "Inch units (G20) are forbidden; only metric millimeters (G21) are allowed.",
    "G29": "Automatic bed probing/leveling (G29) is forbidden; use manual calibration.",
    "G91": "Relative positioning (G91) is forbidden; only absolute positioning (G90) is allowed.",
    "G92": "Coordinate/extruder reset (G92) is forbidden.",
    "M82": "Extruder absolute mode (M82) is forbidden for pen plotting.",
    "M83": "Extruder relative mode (M83) is forbidden for pen plotting.",
    "M104": "Nozzle heating commands (M104) are forbidden in native pen-plotter G-code.",
    "M109": "Hotend heating wait (M109) is forbidden for pen plotting; heaters must remain uncommanded.",
    "M140": "Bed heating commands (M140) are forbidden in native pen-plotter G-code.",
    "M190": "Bed heating wait (M190) is forbidden for pen plotting; heaters must remain uncommanded.",
    "M106": "Part cooling fan command (M106) is not permitted.",
    "M420": "Mesh bed leveling state command (M420) is forbidden in manual pen-plotter workflow.",
    "M500": "EEPROM write (M500) is forbidden to protect printer firmware settings.",
    "M502": "EEPROM factory reset (M502) is forbidden.",
    "M851": "Firmware Z-offset modification (M851) is forbidden.",
}


class GCodeValidator:
    """Validates generated or user-supplied plotting G-code against machine safety limits."""

    @staticmethod
    def _resolve_surface_limits(
        machine: MachineProfile,
        eff_book_mm: float | None,
    ) -> tuple[bool, bool, object, float, float, float, float, ValidationIssue | None]:
        ps = machine.paper_surface
        raised_surface = ps.is_raised_surface_active() or (eff_book_mm is not None and eff_book_mm > 1.0)
        surface_checks_active = raised_surface or ps.is_calibrated or (eff_book_mm is not None)
        ps_for_env = (
            ps.model_copy(update={"notebook_thickness_mm": eff_book_mm, "notebook_installed": eff_book_mm > 1.0})
            if eff_book_mm is not None
            else ps
        )
        z_err: ValidationIssue | None = None
        if eff_book_mm is not None or ps.is_calibrated or ps.is_raised_surface_active():
            try:
                zp = machine.resolve_z_profile(eff_book_mm)
                allowance = 0.25 if ps.pen_mount_type == "rigid" else ps.max_pen_compression_mm
                z_threshold = (zp.pen_up_z_mm + zp.pen_down_z_mm) * 0.5
                min_safe_contact_val = max(
                    machine.min_allowed_z_mm,
                    zp.pen_down_z_mm - allowance,
                    ps_for_env.min_safe_contact_z() if ps.is_calibrated else machine.min_allowed_z_mm,
                )
                min_req_pen_up_val = max(
                    zp.pen_down_z_mm + min(2.0, machine.effective_pen_lift_height_mm() * 0.5),
                    ps_for_env.min_required_pen_up_z() if ps.is_calibrated else 0.0,
                )
                min_req_safe_travel_val = max(
                    zp.pen_up_z_mm,
                    ps_for_env.min_required_safe_travel_z() if ps.is_calibrated else 0.0,
                )
            except MachineConfigError as exc:
                z_err = ValidationIssue(
                    severity="ERROR",
                    line_number=0,
                    code="INVALID_Z_COMPENSATION",
                    message=str(exc),
                )
                z_threshold = (machine.effective_z_pen_up() + machine.effective_z_pen_down()) * 0.5
                min_safe_contact_val = machine.min_allowed_z_mm
                min_req_pen_up_val = machine.min_allowed_z_mm + 2.0
                min_req_safe_travel_val = machine.min_allowed_z_mm + 4.0
        else:
            z_threshold = (machine.effective_z_pen_up() + machine.effective_z_pen_down()) * 0.5
            min_safe_contact_val = ps.min_safe_contact_z()
            min_req_pen_up_val = ps.min_required_pen_up_z()
            min_req_safe_travel_val = ps.min_required_safe_travel_z()
        return (
            raised_surface,
            surface_checks_active,
            ps_for_env,
            z_threshold,
            min_safe_contact_val,
            min_req_pen_up_val,
            min_req_safe_travel_val,
            z_err,
        )

    def validate(
        self,
        gcode_text: str,
        machine: MachineProfile,
        *,
        book_thickness_mm: float | None = None,
    ) -> ValidationReport:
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

        header_book_mm: float | None = None
        for ln in lines[:35]:
            m_bt = _BOOK_THICKNESS_HEADER_RE.match(ln.strip())
            if m_bt:
                try:
                    header_book_mm = float(m_bt.group(1))
                except ValueError:
                    pass
                break

        eff_book_mm = book_thickness_mm if book_thickness_mm is not None else header_book_mm
        (
            raised_surface,
            surface_checks_active,
            ps_for_env,
            z_threshold,
            min_safe_contact_val,
            min_req_pen_up_val,
            min_req_safe_travel_val,
            z_env_err,
        ) = self._resolve_surface_limits(machine, eff_book_mm)
        if z_env_err is not None:
            errors.append(z_env_err)

        saw_startup_xy = False
        startup_max_z_seen: float | None = None
        homing_requires_coord_reassert = False
        saw_g21_post_home = False
        saw_g90_post_home = False

        if surface_checks_active:
            if ps.coordinate_reference_lost or (
                ps.calibration_method == "bare_bed_assisted" and ps.is_calibrated and not ps.bare_bed_reference_valid
            ):
                errors.append(
                    ValidationIssue(
                        severity="ERROR",
                        line_number=0,
                        code="COORDINATE_REFERENCE_LOST",
                        message=(
                            ps.reference_lost_reason
                            or "Machine coordinate reference is lost or invalid. Re-verify reference before running."
                        ),
                    )
                )
            if ps.is_calibrated:
                cal_ok, cal_errs = ps_for_env.validate_calibration_state(
                    max_z_mm=machine.max_z_mm,
                    min_z_mm=machine.min_allowed_z_mm,
                )
                if not cal_ok:
                    for ce in cal_errs:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=0,
                                code="PAPER_SURFACE_INVALID",
                                message=ce,
                            )
                        )

        if not (
            math.isfinite(machine.pen_offset_x_mm)
            and math.isfinite(machine.pen_offset_y_mm)
            and math.isfinite(machine.pen_offset_z_mm)
        ):
            errors.append(
                ValidationIssue(
                    severity="ERROR",
                    line_number=0,
                    code="INVALID_PEN_OFFSETS",
                    message="Pen X/Y/Z offset configuration must be finite numbers.",
                )
            )
        elif machine.pen_offset_z_mm >= 0.0:
            errors.append(
                ValidationIssue(
                    severity="ERROR",
                    line_number=0,
                    code="UNSAFE_PEN_Z_OFFSET",
                    message=(
                        f"Pen Z offset ({machine.pen_offset_z_mm:+.2f} mm) places nozzle AT OR BELOW pen tip; "
                        "risk of nozzle collision with book."
                    ),
                )
            )

        xs: list[float] = []
        ys: list[float] = []
        zs: list[float] = []
        cur_page_num: int = 1
        cur_block_label: str = ""

        for line_idx, raw_line in enumerate(lines, start=1):
            stripped_raw = raw_line.strip()
            if stripped_raw.startswith(";"):
                m_pg_any = _PAGE_ANY_COMMENT_RE.match(stripped_raw)
                if m_pg_any:
                    cur_page_num = int(m_pg_any.group(1))
                elif "Section" in stripped_raw or "Pass" in stripped_raw or "Block" in stripped_raw:
                    cur_block_label = stripped_raw.lstrip(";").strip()[:80]
            if book_thickness_mm is None and raw_line.lstrip().startswith(";"):
                m_pg_bt = _PAGE_BOOK_COMMENT_RE.match(stripped_raw)
                if m_pg_bt:
                    try:
                        eff_book_mm = float(m_pg_bt.group(2))
                        (
                            raised_surface,
                            surface_checks_active,
                            ps_for_env,
                            z_threshold,
                            min_safe_contact_val,
                            min_req_pen_up_val,
                            min_req_safe_travel_val,
                            z_env_err,
                        ) = self._resolve_surface_limits(machine, eff_book_mm)
                        if z_env_err is not None:
                            errors.append(z_env_err.model_copy(update={"line_number": line_idx}))
                    except ValueError:
                        pass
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
                saw_g21_post_home = True
                continue
            if norm_cmd == "G90":
                saw_g90 = True
                saw_g90_post_home = True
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
                if raised_surface or ps.notebook_installed or surface_checks_active:
                    if homes_z and (raised_surface or ps.notebook_installed):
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
                    elif homes_xy and ps.xy_homing_obstructed:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="UNSAFE_XY_HOMING_OBSTRUCTED",
                                message="X/Y homing while notebook is installed is disabled because XY homing is obstructed.",
                                raw_line=raw_line,
                            )
                        )
                    elif homes_xy and not homes_z and (
                        cur_z is None or cur_z < min_req_safe_travel_val - 0.01
                    ):
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="UNSAFE_XY_HOMING_LOW_Z",
                                message=(
                                    f"X/Y homing attempted before lifting pen to safe travel Z "
                                    f"(cur_z={cur_z}, required>={min_req_safe_travel_val:.3f} mm)."
                                ),
                                raw_line=raw_line,
                            )
                        )
                if homes_xy and not homes_z and cur_z is not None:
                    h_assess = evaluate_homing_safety(
                        machine,
                        book_thickness_mm=eff_book_mm,
                        z_lift_mm=cur_z,
                        current_xy=(cur_x, cur_y) if (cur_x is not None and cur_y is not None) else None,
                    )
                    if not h_assess.is_safe and h_assess.reason_code in {"OBSTACLE_COLLISION", "OBSTRUCTED_PATH", "INSUFFICIENT_Z_CLEARANCE", "AXIS_LIMIT_EXCEEDED"}:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="UNSAFE_XY_HOMING_OBSTRUCTED",
                                message="; ".join(h_assess.block_reasons),
                                raw_line=raw_line,
                            )
                        )
                if saw_startup_xy:
                    homing_requires_coord_reassert = True
                    saw_g21_post_home = False
                    saw_g90_post_home = False
                if homes_xy:
                    try:
                        hx, hy = machine.expected_home_xy()
                        cur_x = hx if (not axes or "X" in axes) else cur_x
                        cur_y = hy if (not axes or "Y" in axes) else cur_y
                    except MachineConfigError as exc:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="UNCONFIRMED_HOME_REFERENCE",
                                message=str(exc),
                                raw_line=raw_line,
                            )
                        )
                cur_z = 0.0 if homes_z else cur_z
                continue

            if norm_cmd in {"M0", "M25", "M84", "M400", "G4", "M204"}:
                if norm_cmd == "G4":
                    for tok in tokens[1:]:
                        m = _TOKEN_RE.match(tok)
                        if m and m.group(1) in {"P", "S"} and float(m.group(2)) < 0.0:
                            errors.append(
                                ValidationIssue(
                                    severity="ERROR",
                                    line_number=line_idx,
                                    code="INVALID_PAUSE",
                                    message="G4 dwell time cannot be negative.",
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
                    if surface_checks_active and z_val < min_safe_contact_val - 0.01:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="PEN_BELOW_PAPER_SURFACE",
                                message=(
                                    f"Z={z_val:.3f} mm is below safe paper contact limit "
                                    f"({min_safe_contact_val:.3f} mm); risk of colliding with book/bed."
                                ),
                                raw_line=raw_line,
                            )
                        )
                    if surface_checks_active and norm_cmd == "G0" and z_val < min_req_pen_up_val - 0.01:
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="PEN_UP_BELOW_SURFACE",
                                message=(
                                    f"Pen-up / rapid Z={z_val:.3f} mm fails to clear paper surface "
                                    f"(minimum required {min_req_pen_up_val:.3f} mm)."
                                ),
                                raw_line=raw_line,
                            )
                        )
                    if z_val <= z_threshold:
                        pen_down_moves += 1
                    else:
                        pen_up_moves += 1
                        if surface_checks_active and z_val < min_req_pen_up_val - 0.01:
                            errors.append(
                                ValidationIssue(
                                    severity="ERROR",
                                    line_number=line_idx,
                                    code="PEN_UP_BELOW_SURFACE",
                                    message=(
                                        f"Pen-up Z={z_val:.3f} mm fails to clear paper surface "
                                        f"(minimum required {min_req_pen_up_val:.3f} mm)."
                                    ),
                                    raw_line=raw_line,
                                )
                            )

            is_pen_down_now = new_z is not None and new_z <= z_threshold
            if has_xy:
                if homing_requires_coord_reassert:
                    if not (saw_g21_post_home and saw_g90_post_home):
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="COORDINATE_STATE_NOT_REASSERTED",
                                message="XY motion attempted after homing without re-asserting G21 and G90.",
                                raw_line=raw_line,
                            )
                        )
                    homing_requires_coord_reassert = False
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
                if norm_cmd == "G0" and surface_checks_active and new_z is not None and new_z < min_req_pen_up_val - 0.01:
                    errors.append(
                        ValidationIssue(
                            severity="ERROR",
                            line_number=line_idx,
                            code="PEN_UP_BELOW_SURFACE",
                            message=(
                                f"Rapid XY travel attempted at Z={new_z:.3f} mm which fails to clear "
                                f"paper surface ({min_req_pen_up_val:.3f} mm)."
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
                        px_tip = new_x + machine.pen_offset_x_mm
                        py_tip = new_y + machine.pen_offset_y_mm
                        origin_ctx = f" | Origin: {cur_block_label}" if cur_block_label else ""
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="OUT_OF_USABLE_BOUNDS",
                                message=(
                                    f"Page {cur_page_num} [writing]: nozzle ({new_x:.2f}, {new_y:.2f}) "
                                    f"[pen-tip ({px_tip:.2f}, {py_tip:.2f})] exceeds usable printer limits "
                                    f"X[{machine.usable_min_x_mm:.1f}, {machine.usable_max_x_mm:.1f}] "
                                    f"Y[{machine.usable_min_y_mm:.1f}, {machine.usable_max_y_mm:.1f}]{origin_ctx}."
                                ),
                                raw_line=raw_line,
                            )
                        )
                    elif norm_cmd == "G1":
                        pen_down_moves += 1
                elif not is_pen_down_now and new_x is not None and new_y is not None:
                    # Also report travel moves exceeding usable bounds as clear diagnostic warnings/errors
                    # when they fall outside physical bed (OUT_OF_BED_X/Y already emitted above).
                    if not machine.is_point_within_usable_bounds(new_x, new_y) and (
                        new_x < 0.0 or new_x > machine.bed_width_mm or new_y < 0.0 or new_y > machine.bed_depth_mm
                    ):
                        px_tip = new_x + machine.pen_offset_x_mm
                        py_tip = new_y + machine.pen_offset_y_mm
                        origin_ctx = f" | Origin: {cur_block_label}" if cur_block_label else ""
                        errors.append(
                            ValidationIssue(
                                severity="ERROR",
                                line_number=line_idx,
                                code="TRAVEL_OUT_OF_USABLE_BOUNDS",
                                message=(
                                    f"Page {cur_page_num} [travel]: nozzle ({new_x:.2f}, {new_y:.2f}) "
                                    f"[pen-tip ({px_tip:.2f}, {py_tip:.2f})] exceeds usable printer limits "
                                    f"X[{machine.usable_min_x_mm:.1f}, {machine.usable_max_x_mm:.1f}] "
                                    f"Y[{machine.usable_min_y_mm:.1f}, {machine.usable_max_y_mm:.1f}]{origin_ctx}."
                                ),
                                raw_line=raw_line,
                            )
                        )
                if new_x is not None and new_y is not None and new_z is not None:
                    env_ok, env_msg = ps_for_env.check_tool_collision_envelope(
                        new_x,
                        new_y,
                        new_z,
                        pen_offset_x_mm=machine.pen_offset_x_mm,
                        pen_offset_y_mm=machine.pen_offset_y_mm,
                        pen_offset_z_mm=machine.pen_offset_z_mm,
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
            if startup_max_z_seen < min_req_safe_travel_val - 0.01:
                errors.append(
                    ValidationIssue(
                        severity="ERROR",
                        line_number=0,
                        code="INSUFFICIENT_SAFE_TRAVEL",
                        message=(
                            f"Initial safe travel Z ({startup_max_z_seen:.3f} mm) is below required clearance "
                            f"({min_req_safe_travel_val:.3f} mm) for configured paper surface."
                        ),
                    )
                )

        if not machine.is_calibrated and not machine.vertical_offset_verified:
            warnings.append(
                ValidationIssue(
                    severity="WARNING",
                    line_number=0,
                    code="MACHINE_UNCALIBRATED",
                    message=(
                        "Pen-to-nozzle vertical offset has not completed one-time physical verification. "
                        "Verify Z heights before unattended plotting."
                    ),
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

    def validate_export_readiness(
        self,
        gcode_text: str,
        machine: MachineProfile,
        *,
        paper_width_mm: float | None = None,
        paper_height_mm: float | None = None,
        margin_left_mm: float = 0.0,
        margin_right_mm: float = 0.0,
        margin_top_mm: float = 0.0,
        margin_bottom_mm: float = 0.0,
        orientation: str = "portrait",
        is_multipass: bool = False,
        book_thickness_mm: float | None = None,
        require_verified_profile: bool = True,
    ) -> tuple[bool, list[str]]:
        """Execute all hardware and geometry safety checks required prior to exporting G-code."""
        failures: list[str] = []

        # 1. Pen offset configuration exists and is valid
        if not (
            math.isfinite(machine.pen_offset_x_mm)
            and math.isfinite(machine.pen_offset_y_mm)
            and math.isfinite(machine.pen_offset_z_mm)
        ):
            failures.append("Check 1 failed: Pen X/Y/Z offsets must be valid finite numbers.")
        elif machine.pen_offset_z_mm >= 0.0:
            failures.append(
                f"Check 1 failed: Pen Z offset ({machine.pen_offset_z_mm:+.2f} mm) must be negative so pen extends below nozzle."
            )

        # Resolve book thickness from explicit parameter or G-code header
        header_book_mm: float | None = None
        for ln in gcode_text.splitlines()[:35]:
            m_bt = _BOOK_THICKNESS_HEADER_RE.match(ln.strip())
            if m_bt:
                try:
                    header_book_mm = float(m_bt.group(1))
                except ValueError:
                    pass
                break
        eff_book_mm = book_thickness_mm if book_thickness_mm is not None else header_book_mm

        # 2. Profile verification / coordinate integrity
        ps = machine.paper_surface
        if ps.coordinate_reference_lost:
            failures.append(
                f"Check 2 failed: {ps.reference_lost_reason or 'Coordinate reference lost.'}"
            )
        elif require_verified_profile and not (machine.is_calibrated or machine.vertical_offset_verified):
            failures.append("Check 2 failed: Manual calibration is incomplete or unconfirmed.")
        elif ps.is_calibrated:
            ps_chk = (
                ps.model_copy(
                    update={
                        "notebook_thickness_mm": eff_book_mm,
                        "notebook_installed": bool(ps.notebook_installed or eff_book_mm > 1.0),
                    }
                )
                if eff_book_mm is not None
                else ps
            )
            cal_ok, cal_errs = ps_chk.validate_calibration_state(
                max_z_mm=machine.max_z_mm,
                min_z_mm=machine.min_allowed_z_mm,
            )
            if not cal_ok:
                failures.append("Check 2 failed: " + "; ".join(cal_errs))

        # 3. Notebook dimensions are valid
        if paper_width_mm is not None and paper_height_mm is not None:
            pw, ph = paper_width_mm, paper_height_mm
        elif orientation == "landscape":
            pw, ph = machine.paper_height_mm, machine.paper_width_mm
        else:
            pw, ph = machine.paper_width_mm, machine.paper_height_mm

        if pw <= 10.0 or ph <= 10.0 or not (math.isfinite(pw) and math.isfinite(ph)):
            failures.append(f"Check 3 failed: Notebook dimensions ({pw} x {ph} mm) are invalid.")

        # 4. Writing area / notebook fits within printer travel (single-pass or planned multi-pass)
        # When page margins are supplied, check the actual writable region (inside margins) rather
        # than requiring the unmargined physical sheet corner (paper_x=0, paper_y=0) to be reachable
        # by the pen tip. Callers that omit margins keep the strict full-sheet footprint check.
        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
        ox_eff = machine.origin_x_mm + machine.paper_start_x_mm
        oy_eff = machine.origin_y_mm + machine.paper_start_y_mm
        full_nx0, full_ny0, full_nx1, full_ny1 = paper_footprint_nozzle_bounds(
            paper_width_mm=pw,
            paper_height_mm=ph,
            origin_x_mm=ox_eff,
            origin_y_mm=oy_eff,
            pen_offset_x_mm=machine.pen_offset_x_mm,
            pen_offset_y_mm=machine.pen_offset_y_mm,
            orientation=orientation,
        )
        ml = max(0.0, float(margin_left_mm))
        mr = max(0.0, float(margin_right_mm))
        mt = max(0.0, float(margin_top_mm))
        mb = max(0.0, float(margin_bottom_mm))
        has_margins = (ml > 0.0 or mr > 0.0 or mt > 0.0 or mb > 0.0) and (ml + mr < pw) and (mt + mb < ph)
        if has_margins:
            from core.geometry.transforms import paper_to_machine_point

            write_corners = [
                paper_to_machine_point(
                    cx,
                    cy,
                    paper_width_mm=pw,
                    paper_height_mm=ph,
                    origin_x_mm=ox_eff,
                    origin_y_mm=oy_eff,
                    pen_offset_x_mm=machine.pen_offset_x_mm,
                    pen_offset_y_mm=machine.pen_offset_y_mm,
                    orientation=orientation,
                )
                for cx, cy in (
                    (ml, mt),
                    (pw - mr, mt),
                    (pw - mr, ph - mb),
                    (ml, ph - mb),
                )
            ]
            nx0 = round(min(c.x for c in write_corners), 3)
            ny0 = round(min(c.y for c in write_corners), 3)
            nx1 = round(max(c.x for c in write_corners), 3)
            ny1 = round(max(c.y for c in write_corners), 3)
            region_label = "writable margin box (nozzle)"
        else:
            nx0, ny0, nx1, ny1 = full_nx0, full_ny0, full_nx1, full_ny1
            region_label = "nozzle travel (full sheet)"

        x_oob = nx0 < ux0 - 1e-3 or nx1 > ux1 + 1e-3
        y_oob = (not is_multipass) and (ny0 < uy0 - 1e-3 or ny1 > uy1 + 1e-3)
        if x_oob or y_oob:
            hints: list[str] = []
            if x_oob:
                hints.append(
                    f"X[{nx0:.1f}, {nx1:.1f}] outside X[{ux0:.1f}, {ux1:.1f}] "
                    f"(origin_x={machine.origin_x_mm:.1f}, pen_offset_x={machine.pen_offset_x_mm:+.1f})"
                )
            if y_oob:
                hints.append(
                    f"Y[{ny0:.1f}, {ny1:.1f}] outside Y[{uy0:.1f}, {uy1:.1f}] "
                    f"(paper height {ph:.1f} mm exceeds single-pass Y travel {uy1 - uy0:.1f} mm; "
                    "enable multi-pass Y repositioning or use a smaller page size)"
                )
            failures.append(
                f"Check 4 failed: Transformed {region_label} X[{nx0:.1f}, {nx1:.1f}] Y[{ny0:.1f}, {ny1:.1f}] "
                f"exceeds usable printer limits X[{ux0:.1f}, {ux1:.1f}] Y[{uy0:.1f}, {uy1:.1f}]. "
                + " | ".join(hints)
            )

        # 5, 6, 7. Pen-down, pen-up, safe Z, and nozzle clearance safety
        try:
            zp = machine.resolve_z_profile(eff_book_mm)
            if zp.pen_up_z_mm < zp.pen_down_z_mm + 1.5:
                failures.append(
                    f"Check 6 failed: Pen-up Z ({zp.pen_up_z_mm:.2f}) must clear Pen-down Z ({zp.pen_down_z_mm:.2f}) by >= 1.5 mm."
                )
            if zp.safe_travel_z_mm < zp.pen_up_z_mm:
                failures.append(
                    f"Check 6 failed: Safe travel Z ({zp.safe_travel_z_mm:.2f}) must be >= Pen-up Z ({zp.pen_up_z_mm:.2f})."
                )
            if ps.enforce_nozzle_clearance and ps.is_calibrated and zp.nozzle_clearance_mm < ps.min_nozzle_clearance_mm - 0.05:
                failures.append(
                    f"Check 7 failed: Nozzle clearance ({zp.nozzle_clearance_mm:.2f} mm) is below mandatory {ps.min_nozzle_clearance_mm:.1f} mm."
                )
        except Exception as exc:
            failures.append(f"Check 5/6/7 failed: {exc}")

        # 8, 9, 10. Transformed coordinates in limits, no extrusion/heating, pause/resume valid
        rep = self.validate(gcode_text, machine, book_thickness_mm=eff_book_mm)
        if not rep.is_valid:
            failures.extend(f"Check 8/9/10 failed (L{e.line_number} {e.code}): {e.message}" for e in rep.errors)

        if machine.pause_command not in {"SINGLE_FILE", "SEPARATE_FILES", "M0", "M25"}:
            failures.append(f"Check 10 failed: Unsupported pause command '{machine.pause_command}'.")

        has_xy_homing_moves = any(
            ln.split(";", 1)[0].strip().upper().startswith("G28 X Y")
            and "Z" not in ln.split(";", 1)[0].strip().upper().split()[1:]
            for ln in gcode_text.splitlines()
        )
        if has_xy_homing_moves or is_multipass:
            h_assess = evaluate_homing_safety(machine, book_thickness_mm=eff_book_mm)
            if not h_assess.is_safe:
                failures.append(
                    f"Homing safety check failed [{h_assess.reason_code}]: {'; '.join(h_assess.block_reasons)} "
                    f"({h_assess.required_user_decision})"
                )

        if failures:
            logger.warning("Export readiness checks failed (%d): %s", len(failures), "; ".join(failures[:3]))
        return (len(failures) == 0, failures)
