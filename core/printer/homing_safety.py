"""Safety-critical homing feasibility, obstacle sweep, and coordinate-integrity verification."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from core.exceptions import MachineConfigError
from core.printer.paper_surface_calibration import nozzle_to_pen_tip_xy

if TYPE_CHECKING:
    from core.printer.machine_profile import MachineProfile


class HomingSafetyAssessment(BaseModel):
    """Structured safety verification result prior to issuing any homing command."""

    is_safe: bool
    homing_command: Literal["G28 X Y", "G28 X Y Z", "NONE"] = "NONE"
    z_lift_required_mm: float = 0.0
    reason_code: str = "SAFE_XY_HOMING"
    block_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    required_user_decision: str = ""
    next_coordinate_verified: bool = True


def evaluate_homing_safety(
    machine: "MachineProfile",
    *,
    book_thickness_mm: float | None = None,
    z_lift_mm: float | None = None,
    current_xy: tuple[float, float] | None = None,
    next_target_xy: tuple[float, float] | None = None,
    allow_z_home_on_bare_bed: bool = False,
) -> HomingSafetyAssessment:
    """Verify whether genuine homing can execute safely without book/pen collision or coordinate loss.

    Never approves arbitrary parking moves as a substitute for homing, and never approves
    Z homing (G28 / G28 Z) while a raised surface or mounted pen is active.
    """
    ps = machine.paper_surface
    blocks: list[str] = []
    warnings: list[str] = []

    if (
        not math.isfinite(machine.pen_offset_x_mm)
        or not math.isfinite(machine.pen_offset_y_mm)
        or not math.isfinite(machine.pen_offset_z_mm)
        or machine.pen_offset_z_mm >= 0.0
    ):
        blocks.append(
            f"Unsafe or non-finite pen offsets (X={machine.pen_offset_x_mm}, "
            f"Y={machine.pen_offset_y_mm}, Z={machine.pen_offset_z_mm}); pen tip must extend below nozzle."
        )
        return HomingSafetyAssessment(
            is_safe=False,
            homing_command="NONE",
            reason_code="UNSAFE_PEN_OFFSET",
            block_reasons=blocks,
            required_user_decision="Correct signed pen offsets so pen tip extends below nozzle before homing.",
            next_coordinate_verified=False,
        )

    if ps.coordinate_reference_lost or (
        ps.calibration_method == "bare_bed_assisted" and ps.is_calibrated and not ps.bare_bed_reference_valid
    ):
        blocks.append(
            ps.reference_lost_reason
            or "Machine coordinate reference is lost or uncertain; cannot verify safe Z clearance."
        )
        return HomingSafetyAssessment(
            is_safe=False,
            homing_command="NONE",
            reason_code="REFERENCE_LOST",
            block_reasons=blocks,
            required_user_decision="Inspect bed/book clearance, re-establish reference, and recalibrate before continuing.",
            next_coordinate_verified=False,
        )

    try:
        zp = machine.resolve_z_profile(book_thickness_mm)
    except MachineConfigError as exc:
        blocks.append(str(exc))
        return HomingSafetyAssessment(
            is_safe=False,
            homing_command="NONE",
            reason_code="INSUFFICIENT_Z_CLEARANCE",
            block_reasons=blocks,
            required_user_decision="Resolve Z height limits / book thickness configuration before homing.",
            next_coordinate_verified=False,
        )

    req_safe_z = max(
        zp.safe_travel_z_mm,
        zp.pen_up_z_mm,
        ps.min_required_safe_travel_z() if ps.is_calibrated else 0.0,
    )
    eff_z = float(z_lift_mm) if z_lift_mm is not None else req_safe_z
    if not math.isfinite(eff_z) or eff_z < req_safe_z - 0.01:
        blocks.append(
            f"Requested pen-lift Z ({eff_z:.3f} mm) is below required safe clearance ({req_safe_z:.3f} mm)."
        )
        return HomingSafetyAssessment(
            is_safe=False,
            homing_command="NONE",
            z_lift_required_mm=req_safe_z,
            reason_code="INSUFFICIENT_Z_CLEARANCE",
            block_reasons=blocks,
            required_user_decision="Lift pen to Safe Travel Z before initiating XY homing.",
            next_coordinate_verified=False,
        )

    if eff_z > machine.max_z_mm:
        blocks.append(
            f"Required Safe Travel Z ({eff_z:.3f} mm) exceeds machine max Z limit ({machine.max_z_mm:.1f} mm)."
        )
        return HomingSafetyAssessment(
            is_safe=False,
            homing_command="NONE",
            z_lift_required_mm=req_safe_z,
            reason_code="AXIS_LIMIT_EXCEEDED",
            block_reasons=blocks,
            required_user_decision="Reduce stack/book thickness so Z lift fits inside printer Z travel limits.",
            next_coordinate_verified=False,
        )

    if ps.xy_homing_obstructed:
        blocks.append(
            "XY homing path is marked physically obstructed for the installed book/clamp setup."
        )
        return HomingSafetyAssessment(
            is_safe=False,
            homing_command="NONE",
            z_lift_required_mm=eff_z,
            reason_code="OBSTRUCTED_PATH",
            block_reasons=blocks,
            required_user_decision=(
                "Remove/relocate obstructing clips or book edges, clear XY homing path, and uncheck obstruction "
                "before enabling automatic homing (never substitute a park position as homing)."
            ),
            next_coordinate_verified=False,
        )

    try:
        home_x, home_y = machine.expected_home_xy()
    except MachineConfigError as exc:
        blocks.append(str(exc))
        return HomingSafetyAssessment(
            is_safe=False,
            homing_command="NONE",
            reason_code="REFERENCE_LOST",
            block_reasons=blocks,
            required_user_decision="Confirm machine home coordinates and coordinate offsets before homing.",
            next_coordinate_verified=False,
        )

    # Check frame collision at XY home (nozzle = (home_x, home_y), pen_tip = (home_x + pen_offset_x, home_y + pen_offset_y))
    home_pen = nozzle_to_pen_tip_xy(
        home_x,
        home_y,
        offset_x_mm=machine.pen_offset_x_mm,
        offset_y_mm=machine.pen_offset_y_mm,
    )
    mount_r = ps.pen_mount_envelope_radius_mm
    if (
        home_pen.x < -mount_r
        or home_pen.y < -mount_r
        or home_pen.x > machine.bed_width_mm
        or home_pen.y > machine.bed_depth_mm
    ):
        blocks.append(
            f"At XY home ({home_x:.1f}, {home_y:.1f}), pen assembly sits at ({home_pen.x:.1f}, {home_pen.y:.1f}) mm "
            f"outside safe carriage/frame clearance."
        )
        return HomingSafetyAssessment(
            is_safe=False,
            homing_command="NONE",
            z_lift_required_mm=eff_z,
            reason_code="OBSTRUCTED_PATH",
            block_reasons=blocks,
            required_user_decision="Verify pen holder mount clearance near configured XY home frame.",
            next_coordinate_verified=False,
        )

    # Verify pen tip, nozzle, and mount clear surface & raised obstacles along XY homing sweep to (0, 0)
    nozzle_z = ps.nozzle_z_at_carriage(eff_z)
    mount_z = round(nozzle_z - ps.mount_lowest_body_below_nozzle_mm, 3)
    pen_tip_z = round(nozzle_z + float(machine.pen_offset_z_mm), 3)
    surface_z = zp.surface_z_mm
    if ps.is_calibrated:
        if ps.enforce_nozzle_clearance and (nozzle_z - surface_z) < ps.min_nozzle_clearance_mm - 0.05:
            blocks.append(
                f"Nozzle clearance at homing Z ({nozzle_z - surface_z:.2f} mm) is below required "
                f"{ps.min_nozzle_clearance_mm:.1f} mm."
            )
        if pen_tip_z <= surface_z + 1.5:
            blocks.append(
                f"Pen tip at homing Z ({pen_tip_z:.2f} mm) does not safely clear book/paper surface ({surface_z:.2f} mm)."
            )
        if mount_z <= surface_z + 0.5:
            blocks.append(
                f"Lowest pen-mount body at homing Z ({mount_z:.2f} mm) collides with surface ({surface_z:.2f} mm)."
            )
        if blocks:
            return HomingSafetyAssessment(
                is_safe=False,
                homing_command="NONE",
                z_lift_required_mm=eff_z,
                reason_code="INSUFFICIENT_Z_CLEARANCE",
                block_reasons=blocks,
                required_user_decision="Increase Safe Travel Z height above book and mount before homing.",
                next_coordinate_verified=False,
            )

    ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
    sweep_x0 = min(home_x, float(current_xy[0]) if current_xy is not None else ux0)
    sweep_x1 = max(home_x, float(current_xy[0]) if current_xy is not None else ux1)
    sweep_y0 = min(home_y, float(current_xy[1]) if current_xy is not None else uy0)
    sweep_y1 = max(home_y, float(current_xy[1]) if current_xy is not None else uy1)
    nozzle_r = ps.nozzle_envelope_radius_mm

    for obs in ps.raised_obstacles:
        nozzle_overlaps = (
            obs.x0_mm <= sweep_x1 + nozzle_r
            and obs.x1_mm >= sweep_x0 - nozzle_r
            and obs.y0_mm <= sweep_y1 + nozzle_r
            and obs.y1_mm >= sweep_y0 - nozzle_r
        )
        pen_min_x = sweep_x0 + min(0.0, machine.pen_offset_x_mm) - mount_r
        pen_max_x = sweep_x1 + max(0.0, machine.pen_offset_x_mm) + mount_r
        pen_min_y = sweep_y0 + min(0.0, machine.pen_offset_y_mm) - mount_r
        pen_max_y = sweep_y1 + max(0.0, machine.pen_offset_y_mm) + mount_r
        pen_overlaps = (
            obs.x0_mm <= pen_max_x
            and obs.x1_mm >= pen_min_x
            and obs.y0_mm <= pen_max_y
            and obs.y1_mm >= pen_min_y
        )
        if nozzle_overlaps and min(nozzle_z, mount_z) <= obs.top_z_mm + 0.5:
            blocks.append(
                f"Nozzle/mount during XY homing (Z={min(nozzle_z, mount_z):.2f} mm) would hit raised obstacle "
                f"'{obs.name}' (top Z={obs.top_z_mm:.2f} mm)."
            )
        elif pen_overlaps and pen_tip_z <= obs.top_z_mm + 0.5:
            blocks.append(
                f"Pen tip during XY homing (Z={pen_tip_z:.2f} mm) would hit raised obstacle "
                f"'{obs.name}' (top Z={obs.top_z_mm:.2f} mm)."
            )
        if blocks:
            return HomingSafetyAssessment(
                is_safe=False,
                homing_command="NONE",
                z_lift_required_mm=eff_z,
                reason_code="OBSTACLE_COLLISION",
                block_reasons=blocks,
                required_user_decision=(
                    f"Raise Safe Travel Z above {obs.top_z_mm + abs(machine.pen_offset_z_mm) + 2.0:.1f} mm "
                    f"or remove '{obs.name}' before executing XY homing."
                ),
                next_coordinate_verified=False,
            )

    next_ok = True
    if next_target_xy is not None:
        nx, ny = float(next_target_xy[0]), float(next_target_xy[1])
        if not (math.isfinite(nx) and math.isfinite(ny)):
            blocks.append("Next target coordinate after homing contains non-finite values.")
            next_ok = False
        elif not (0.0 <= nx <= machine.bed_width_mm and 0.0 <= ny <= machine.bed_depth_mm):
            blocks.append(
                f"Post-homing target ({nx:.2f}, {ny:.2f}) exceeds bed limits "
                f"[0..{machine.bed_width_mm:.1f}, 0..{machine.bed_depth_mm:.1f}]."
            )
            next_ok = False
        elif not machine.is_point_within_usable_bounds(nx, ny):
            blocks.append(
                f"Post-homing writing start ({nx:.2f}, {ny:.2f}) exceeds usable bounds "
                f"X[{ux0:.1f}, {ux1:.1f}] Y[{uy0:.1f}, {uy1:.1f}]."
            )
            next_ok = False
        else:
            env_ok, env_msg = ps.check_tool_collision_envelope(
                nx,
                ny,
                zp.pen_down_z_mm,
                pen_offset_x_mm=machine.pen_offset_x_mm,
                pen_offset_y_mm=machine.pen_offset_y_mm,
                pen_offset_z_mm=machine.pen_offset_z_mm,
                bed_width_mm=machine.bed_width_mm,
                bed_depth_mm=machine.bed_depth_mm,
            )
            if not env_ok:
                blocks.append(f"Post-homing coordinate failed collision check: {env_msg}")
                next_ok = False
        if not next_ok:
            return HomingSafetyAssessment(
                is_safe=False,
                homing_command="NONE",
                z_lift_required_mm=eff_z,
                reason_code="AXIS_LIMIT_EXCEEDED",
                block_reasons=blocks,
                required_user_decision="Adjust page margins/placement so post-homing writing start is inside safe limits.",
                next_coordinate_verified=False,
            )

    raised_active = ps.is_raised_surface_active() or (book_thickness_mm is not None and book_thickness_mm > 1.0)
    if allow_z_home_on_bare_bed and not raised_active and not ps.notebook_installed:
        cmd: Literal["G28 X Y", "G28 X Y Z", "NONE"] = "G28 X Y Z"
        code = "SAFE_BARE_BED_HOMING"
    else:
        cmd = "G28 X Y"
        code = "SAFE_XY_HOMING"

    if not ps.is_calibrated:
        warnings.append("Machine Z calibration is unverified; verify physical pen lift clearance before homing.")

    return HomingSafetyAssessment(
        is_safe=True,
        homing_command=cmd,
        z_lift_required_mm=round(eff_z, 3),
        reason_code=code,
        block_reasons=[],
        warnings=warnings,
        next_coordinate_verified=next_ok,
    )
