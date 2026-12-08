"""G-code generator converting multi-page vector trajectories into validated plotting G-code."""

from __future__ import annotations

import logging
import math

from core.exceptions import GCodeGenerationError
from core.gcode.models import GCodeGenerationConfig, GeneratedGCode
from core.gcode.validator import GCodeValidator
from core.geometry.strokes import DocumentTrajectories, PageTrajectories, Point2D
from core.geometry.transforms import paper_to_machine_point
from core.printer.machine_profile import MachineProfile
from core.printer.multipass import build_multipass_plan

logger = logging.getLogger(__name__)


class GCodeGenerator:
    """Generates safe, metric, absolute-mode G-code for Anycubic Kobra 2 Neo."""

    def __init__(self, validator: GCodeValidator | None = None) -> None:
        self._validator = validator or GCodeValidator()

    def generate(
        self,
        trajectories: DocumentTrajectories,
        machine: MachineProfile,
        config: GCodeGenerationConfig | None = None,
    ) -> GeneratedGCode:
        cfg = config or GCodeGenerationConfig()
        if not trajectories.pages:
            raise GCodeGenerationError("Cannot generate G-code from empty document trajectories.")

        ps = machine.paper_surface
        if ps.is_raised_surface_active():
            ok, errs = ps.validate_calibration_state(
                max_z_mm=machine.max_z_mm,
                min_z_mm=machine.min_allowed_z_mm,
            )
            if not ok:
                raise GCodeGenerationError(
                    "Blocked unsafe G-code generation for raised notebook/plate setup: " + "; ".join(errs)
                )

        if ps.is_calibrated or ps.is_raised_surface_active():
            z_down = ps.to_machine_z(0.0, max_z_mm=machine.max_z_mm, min_z_mm=machine.min_allowed_z_mm)
            z_up = ps.to_machine_z(
                ps.pen_up_clearance_mm, max_z_mm=machine.max_z_mm, min_z_mm=machine.min_allowed_z_mm
            )
            z_safe = max(
                ps.effective_safe_travel_z(),
                ps.to_machine_z(
                    ps.safe_travel_clearance_mm,
                    max_z_mm=machine.max_z_mm,
                    min_z_mm=machine.min_allowed_z_mm,
                ),
            )
        else:
            z_up = machine.effective_z_pen_up()
            z_down = machine.effective_z_pen_down()
            z_safe = machine.effective_safe_z()

        write_f = cfg.writing_speed_mm_min or machine.writing_speed_mm_min
        travel_f = cfg.travel_speed_mm_min or machine.travel_speed_mm_min
        z_f = cfg.z_speed_mm_min or machine.z_speed_mm_min
        dp = cfg.decimal_places

        startup_lines = machine.startup_sequence_for_job(decimal_places=dp)
        end_lines = machine.end_sequence_for_job(decimal_places=dp)

        mp_plan = (
            build_multipass_plan(trajectories, machine, orientation=cfg.orientation)
            if cfg.enable_multipass
            else None
        )

        per_page_gcode: list[str] = []
        per_pass_gcode: list[str] = []
        nozzle_clr = ps.nozzle_clearance_over_paper_at_pen_down_mm()
        combined_lines: list[str] = [
            "; HandWrite Studio - Validated Native Pen Plotting G-Code",
            f"; Target Machine: {machine.model_name} ({machine.name})",
            f"; Calibrated: {'YES' if machine.is_calibrated else 'NO (VERIFY BEFORE PRINTING)'}",
            f"; Heater State: Nozzle=0C (M104 S0) | Bed=0C (M140 S0)",
            f"; Surface Mode: {ps.surface_mode} | Notebook Installed: {'YES' if ps.notebook_installed else 'NO'}",
            f"; Stack Heights (mm): Notebook={ps.notebook_thickness_mm:.2f}, Plate={ps.plate_thickness_mm:.2f}, Spacer={ps.spacer_thickness_mm:.2f}, Measured Surface Z={ps.measured_paper_surface_z_mm:.2f}",
            f"; Tool Geometry (mm): Pen-to-Nozzle={ps.effective_pen_extension_below_nozzle_mm():.2f}, Nozzle Clearance={nozzle_clr:.2f} (Min Required={ps.min_nozzle_clearance_mm:.1f})",
            f"; Derived Machine Z (mm): Down={z_down:.3f}, Up={z_up:.3f}, SafeTravel={z_safe:.3f} | CalibratedAt={ps.calibrated_at or 'N/A'}",
            f"; Profile: {trajectories.profile_name} | Seed: {trajectories.seed} | Pages: {len(trajectories.pages)}",
            f"; Multi-Pass Mode: {'ACTIVE' if (mp_plan and mp_plan.requires_multipass) else 'SINGLE-PASS'}",
            "; Units: Millimeters (G21) | Positioning: Absolute (G90) | Heating/Extrusion: DISABLED",
        ]

        if cfg.emit_accel_limits:
            combined_lines.append(
                f"M204 P{machine.max_accel_xy_mm_s2:.0f} T{machine.max_accel_xy_mm_s2:.0f} ; Plotting accel limits"
            )

        combined_lines.extend(startup_lines)

        total_writing_mm = 0.0
        total_travel_mm = 0.0
        total_pen_lifts = 0
        total_z_travel_mm = 0.0
        pause_count = 0
        warnings: list[str] = list(trajectories.warnings)

        if not machine.is_calibrated:
            warnings.append(
                "Machine profile is uncalibrated. Run Calibration steps and confirm Z heights before printing."
            )

        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()

        if mp_plan is not None and mp_plan.requires_multipass:
            warnings.extend(mp_plan.warnings)
            if not machine.pause_firmware_verified or machine.pause_command == "SEPARATE_FILES":
                warnings.append(
                    "Firmware pause command unverified or SEPARATE_FILES selected: export separate per-pass G-code files "
                    "and manually reposition notebook between Pass 1 and Pass 2."
                )

            passes_by_page: dict[int, list] = {}
            for pp in mp_plan.passes:
                passes_by_page.setdefault(pp.page_index, []).append(pp)

            for idx, page in enumerate(trajectories.pages):
                page_passes = passes_by_page.get(idx, [])
                page_combined_body: list[str] = []
                for p_idx, pp in enumerate(page_passes):
                    origin_x = (
                        pp.local_origin_x_mm
                        if pp.total_passes_on_page > 1
                        else machine.origin_x_mm
                    )
                    origin_y = (
                        pp.local_origin_y_mm
                        if pp.total_passes_on_page > 1
                        else machine.origin_y_mm
                    )
                    pass_body, p_w, p_t, p_l, p_z = self._build_page_commands(
                        page=pp.local_page,
                        machine=machine,
                        cfg=cfg,
                        z_up=z_up,
                        z_down=z_down,
                        write_f=write_f,
                        travel_f=travel_f,
                        z_f=z_f,
                        dp=dp,
                        origin_x_mm=origin_x,
                        origin_y_mm=origin_y,
                    )
                    total_writing_mm += p_w
                    total_travel_mm += p_t
                    total_pen_lifts += p_l
                    total_z_travel_mm += p_z

                    pass_header = (
                        f"; --- BEGIN PAGE {idx + 1} PASS {p_idx + 1} OF {pp.total_passes_on_page} "
                        f"(Doc Y {pp.doc_y_start_mm:.1f}..{pp.doc_y_end_mm:.1f} mm, Shift Y={pp.paper_to_plate_shift_y_mm:.1f} mm) ---"
                    )
                    pass_footer = f"; --- END PAGE {idx + 1} PASS {p_idx + 1} ---"

                    standalone_pass = [
                        f"; HandWrite Studio - Page {idx + 1}, Pass {p_idx + 1}/{pp.total_passes_on_page}",
                        f"; Doc Y Region: {pp.doc_y_start_mm:.1f}..{pp.doc_y_end_mm:.1f} mm | Shift Upward: {pp.paper_to_plate_shift_y_mm:.1f} mm",
                        f"; Machine: {machine.model_name} | Derived Z: Down={z_down:.3f}, Up={z_up:.3f}, Safe={z_safe:.3f}",
                        *startup_lines,
                        pass_header,
                        *pass_body,
                        pass_footer,
                        *end_lines,
                    ]
                    per_pass_gcode.append("\n".join(standalone_pass) + "\n")

                    page_combined_body.append(pass_header)
                    page_combined_body.extend(pass_body)
                    page_combined_body.append(pass_footer)

                    if p_idx < len(page_passes) - 1:
                        pause_count += 1
                        page_combined_body.extend(
                            [
                                f"G0 Z{z_safe:.{dp}f} F{z_f:.0f} ; Safe Z lift before notebook repositioning",
                                f"G0 X{ux0:.{dp}f} Y{uy1:.{dp}f} F{travel_f:.0f} ; Safe park position for repositioning",
                                "M400 ; Wait for motion queue clear",
                                "; REPOSITION CHECKPOINT: Y-axis writing region completed. Reposition your notebook.",
                                "; 1. Move notebook upward  2. Align lower plate & lower notebook edges  3. Secure  4. Verify alignment marks  5. Confirm Resume",
                                "M117 Reposition notebook & confirm Resume",
                            ]
                        )
                        if machine.pause_firmware_verified and machine.pause_command in {"M0", "M25"}:
                            page_combined_body.append(
                                f"{machine.pause_command} ; Wait for user resume after notebook repositioning (no auto-resume)"
                            )
                        else:
                            page_combined_body.append(
                                "; SEPARATE_FILES MODE: Pause firmware unverified — run standalone pass files (no auto-resume delay)"
                            )

                standalone_page = [
                    f"; HandWrite Studio - Page {idx + 1} of {len(trajectories.pages)}",
                    f"; Machine: {machine.model_name} | Derived Z: Down={z_down:.3f}, Up={z_up:.3f}, Safe={z_safe:.3f}",
                    *startup_lines,
                    *page_combined_body,
                    *end_lines,
                ]
                per_page_gcode.append("\n".join(standalone_page) + "\n")
                combined_lines.append(f"; --- BEGIN PAGE {idx + 1} ---")
                combined_lines.extend(page_combined_body)
                combined_lines.append(f"; --- END PAGE {idx + 1} ---")
                if idx < len(trajectories.pages) - 1 and cfg.include_page_pause:
                    combined_lines.extend(
                        [
                            f"G0 Z{z_safe:.{dp}f} F{z_f:.0f} ; Safe lift for page swap",
                            f"G0 X{ux0:.{dp}f} Y{uy1:.{dp}f} F{travel_f:.0f} ; Present bed",
                            f"M0 ; Swap paper for page {idx + 2} and resume",
                        ]
                    )
        else:
            fits, fit_msg = machine.paper_fits_usable_area()
            if not fits:
                warnings.append(fit_msg)

            for idx, page in enumerate(trajectories.pages):
                page_body, p_write_mm, p_travel_mm, p_lifts, p_z_mm = self._build_page_commands(
                    page=page,
                    machine=machine,
                    cfg=cfg,
                    z_up=z_up,
                    z_down=z_down,
                    write_f=write_f,
                    travel_f=travel_f,
                    z_f=z_f,
                    dp=dp,
                )
                total_writing_mm += p_write_mm
                total_travel_mm += p_travel_mm
                total_pen_lifts += p_lifts
                total_z_travel_mm += p_z_mm

                standalone = [
                    f"; HandWrite Studio - Page {idx + 1} of {len(trajectories.pages)}",
                    f"; Machine: {machine.model_name} | Derived Z: Down={z_down:.3f}, Up={z_up:.3f}, Safe={z_safe:.3f}",
                    *startup_lines,
                    *page_body,
                    *end_lines,
                ]
                standalone_txt = "\n".join(standalone) + "\n"
                per_page_gcode.append(standalone_txt)
                per_pass_gcode.append(standalone_txt)

                combined_lines.append(f"; --- BEGIN PAGE {idx + 1} ---")
                combined_lines.extend(page_body)
                combined_lines.append(f"; --- END PAGE {idx + 1} ---")
                if idx < len(trajectories.pages) - 1 and cfg.include_page_pause:
                    combined_lines.extend(
                        [
                            f"G0 Z{z_safe:.{dp}f} F{z_f:.0f} ; Safe lift for page swap",
                            f"G0 X{machine.usable_min_x_mm:.{dp}f} Y{machine.usable_max_y_mm:.{dp}f} F{travel_f:.0f} ; Present bed",
                            f"M0 ; Swap paper for page {idx + 2} and resume",
                        ]
                    )

        combined_lines.extend(end_lines)
        combined_text = "\n".join(combined_lines) + "\n"

        report = self._validator.validate(combined_text, machine)
        for p_idx, p_code in enumerate(per_page_gcode):
            p_rep = self._validator.validate(p_code, machine)
            if not p_rep.is_valid:
                for err in p_rep.errors:
                    report.errors.append(
                        err.model_copy(update={"message": f"[Page {p_idx + 1}] {err.message}"})
                    )
                report.is_valid = False
        for pass_i, pass_code in enumerate(per_pass_gcode):
            pp_rep = self._validator.validate(pass_code, machine)
            if not pp_rep.is_valid:
                for err in pp_rep.errors:
                    report.errors.append(
                        err.model_copy(update={"message": f"[Pass {pass_i + 1}] {err.message}"})
                    )
                report.is_valid = False

        xy_write_s = total_writing_mm / (write_f / 60.0)
        xy_travel_s = total_travel_mm / (travel_f / 60.0)
        z_s = total_z_travel_mm / (z_f / 60.0)
        est_duration_s = round((xy_write_s + xy_travel_s + z_s) * 1.15, 1)

        return GeneratedGCode(
            combined_gcode=combined_text,
            per_page_gcode=per_page_gcode,
            per_pass_gcode=per_pass_gcode,
            multipass_plan=mp_plan.model_dump(mode="json") if mp_plan is not None else {},
            validation_report=report,
            page_count=len(trajectories.pages),
            pass_count=max(len(per_pass_gcode), len(trajectories.pages)),
            pause_count=pause_count,
            total_writing_length_mm=round(total_writing_mm, 2),
            total_travel_length_mm=round(total_travel_mm, 2),
            pen_lifts=total_pen_lifts,
            estimated_duration_s=est_duration_s,
            warnings=list(dict.fromkeys(warnings)),
        )

    def _build_page_commands(
        self,
        *,
        page: PageTrajectories,
        machine: MachineProfile,
        cfg: GCodeGenerationConfig,
        z_up: float,
        z_down: float,
        write_f: float,
        travel_f: float,
        z_f: float,
        dp: int,
        origin_x_mm: float | None = None,
        origin_y_mm: float | None = None,
    ) -> tuple[list[str], float, float, int, float]:
        ox_eff = machine.origin_x_mm if origin_x_mm is None else origin_x_mm
        oy_eff = machine.origin_y_mm if origin_y_mm is None else origin_y_mm
        cmds: list[str] = [
            f"G0 Z{z_up:.{dp}f} F{z_f:.0f} ; Ensure pen is lifted before page start",
        ]
        writing_len = 0.0
        travel_len = 0.0
        pen_lifts = 0
        z_travel = 0.0
        last_xy = Point2D(x=ox_eff, y=oy_eff)

        for stroke in page.strokes:
            if len(stroke.points) < 2:
                continue

            mapped_pts = [
                paper_to_machine_point(
                    pt.x,
                    pt.y,
                    paper_width_mm=page.width_mm,
                    paper_height_mm=page.height_mm,
                    origin_x_mm=ox_eff,
                    origin_y_mm=oy_eff,
                    pen_offset_x_mm=machine.pen_offset_x_mm,
                    pen_offset_y_mm=machine.pen_offset_y_mm,
                    orientation=cfg.orientation,
                )
                for pt in stroke.points
            ]

            # Enforce collision envelope for travel & pen-down points before emitting commands
            ps = machine.paper_surface
            for idx_pt, m_pt in enumerate(mapped_pts):
                z_chk = z_up if idx_pt == 0 else z_down
                env_ok, env_msg = ps.check_tool_collision_envelope(
                    m_pt.x,
                    m_pt.y,
                    z_chk,
                    pen_offset_x_mm=machine.pen_offset_x_mm,
                    pen_offset_y_mm=machine.pen_offset_y_mm,
                    bed_width_mm=machine.bed_width_mm,
                    bed_depth_mm=machine.bed_depth_mm,
                )
                if not env_ok:
                    if (
                        ps.is_calibrated
                        or ps.is_raised_surface_active()
                        or "collides with" in env_msg
                        or "Nozzle clearance" in env_msg
                    ):
                        raise GCodeGenerationError(f"Tool collision envelope violation: {env_msg}")

            start_pt = mapped_pts[0]
            # Rapid travel while pen is UP
            travel_len += last_xy.distance_to(start_pt)
            cmds.append(f"G0 X{start_pt.x:.{dp}f} Y{start_pt.y:.{dp}f} F{travel_f:.0f}")

            # Lower pen to paper
            cmds.append(f"G1 Z{z_down:.{dp}f} F{z_f:.0f}")
            z_travel += abs(z_up - z_down)

            prev = start_pt
            for pt in mapped_pts[1:]:
                seg_len = prev.distance_to(pt)
                if seg_len < cfg.min_segment_length_mm and pt is not mapped_pts[-1]:
                    continue
                if math.isfinite(pt.x) and math.isfinite(pt.y):
                    cmds.append(f"G1 X{pt.x:.{dp}f} Y{pt.y:.{dp}f} F{write_f:.0f}")
                    writing_len += seg_len
                    prev = pt

            # Lift pen immediately after stroke
            cmds.append(f"G0 Z{z_up:.{dp}f} F{z_f:.0f}")
            z_travel += abs(z_up - z_down)
            pen_lifts += 1
            last_xy = prev

        return cmds, writing_len, travel_len, pen_lifts, z_travel
