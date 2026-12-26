"""G-code generator converting multi-page vector trajectories into validated plotting G-code."""

from __future__ import annotations

import logging
import math

from core.exceptions import GCodeGenerationError, MachineConfigError
from core.gcode.models import GCodeGenerationConfig, GeneratedGCode
from core.gcode.validator import GCodeValidator
from core.geometry.strokes import DocumentTrajectories, PageTrajectories, Point2D
from core.geometry.transforms import (
    OFFSET_CONVENTION,
    ZCompensationProfile,
    paper_to_machine_point,
)
from core.printer.homing_safety import evaluate_homing_safety
from core.printer.machine_profile import MachineProfile
from core.printer.multipass import build_multipass_plan

logger = logging.getLogger(__name__)


class GCodeGenerator:
    """Generates safe, metric, absolute-mode G-code for Anycubic Kobra 2 Neo."""

    def __init__(self, validator: GCodeValidator | None = None) -> None:
        self._validator = validator or GCodeValidator()

    def _resolve_page_z_profiles(
        self,
        trajectories: DocumentTrajectories,
        machine: MachineProfile,
        cfg: GCodeGenerationConfig,
    ) -> list[ZCompensationProfile]:
        ps = machine.paper_surface
        fallback_book = (
            ps.notebook_thickness_mm
            if (ps.is_raised_surface_active() or (ps.is_calibrated and ps.notebook_installed))
            else machine.paper_thickness_mm
        )
        has_doc_thickness = (
            cfg.book_thickness_mm is not None
            or bool(cfg.per_page_thickness_mm)
            or abs(cfg.page_turn_thickness_delta_mm) > 1e-6
        )
        profiles: list[ZCompensationProfile] = []
        for idx in range(len(trajectories.pages)):
            arg = (
                cfg.book_thickness_for_page(idx, fallback_mm=fallback_book)
                if has_doc_thickness
                else None
            )
            try:
                zp = machine.resolve_z_profile(arg)
            except MachineConfigError as exc:
                logger.error("Z compensation validation failed on page %d: %s", idx + 1, exc)
                raise GCodeGenerationError(f"Page {idx + 1} height compensation error: {exc}") from exc
            profiles.append(zp)
        return profiles

    @staticmethod
    def _first_stroke_machine_xy(
        page: PageTrajectories,
        machine: MachineProfile,
        cfg: GCodeGenerationConfig,
        *,
        origin_x_mm: float | None = None,
        origin_y_mm: float | None = None,
    ) -> tuple[float, float] | None:
        ox_eff = (machine.origin_x_mm + machine.paper_start_x_mm) if origin_x_mm is None else origin_x_mm
        oy_eff = (machine.origin_y_mm + machine.paper_start_y_mm) if origin_y_mm is None else origin_y_mm
        for stroke in page.strokes:
            if len(stroke.points) >= 2:
                mpt = paper_to_machine_point(
                    stroke.points[0].x,
                    stroke.points[0].y,
                    paper_width_mm=page.width_mm,
                    paper_height_mm=page.height_mm,
                    origin_x_mm=ox_eff,
                    origin_y_mm=oy_eff,
                    pen_offset_x_mm=machine.pen_offset_x_mm,
                    pen_offset_y_mm=machine.pen_offset_y_mm,
                    orientation=cfg.orientation,
                )
                return (mpt.x, mpt.y)
        return None

    @staticmethod
    def _build_transition_sequence(
        *,
        label: str,
        completed_label: str,
        next_label: str,
        z_safe_lift: float,
        next_z_safe: float,
        next_surface_z: float,
        machine: MachineProfile,
        travel_f: float,
        z_f: float,
        dp: int,
        wait_s: float = 3.0,
        allow_manual_pause_cmd: bool = True,
        extra_notes: list[str] | None = None,
        next_book_mm: float | None = None,
        next_start_xy: tuple[float, float] | None = None,
    ) -> list[str]:
        max_safe = max(z_safe_lift, next_z_safe)
        assess = evaluate_homing_safety(
            machine,
            book_thickness_mm=next_book_mm,
            z_lift_mm=max_safe,
            next_target_xy=None,
        )
        if not assess.is_safe:
            raise GCodeGenerationError(
                f"Cannot safely home XY between {completed_label} and {next_label} "
                f"[{assess.reason_code}]: {'; '.join(assess.block_reasons)} "
                f"Decision required: {assess.required_user_decision}"
            )
        if next_start_xy is not None:
            coord_assess = evaluate_homing_safety(
                machine,
                book_thickness_mm=next_book_mm,
                z_lift_mm=max_safe,
                next_target_xy=next_start_xy,
            )
            if not coord_assess.is_safe and machine.paper_surface.is_calibrated:
                raise GCodeGenerationError(
                    f"Post-homing coordinate check failed between {completed_label} and {next_label} "
                    f"[{coord_assess.reason_code}]: {'; '.join(coord_assess.block_reasons)} "
                    f"Decision required: {coord_assess.required_user_decision}"
                )
        wait_ms = max(0, int(round(wait_s * 1000.0)))
        lines = [
            f"G0 Z{z_safe_lift:.{dp}f} F{z_f:.0f} ; Step 2: Lift pen off paper after {completed_label}",
            "M400 ; Wait for pen lift before homing",
            f"{assess.homing_command} ; Step 3: Return to actual XY home after {completed_label} (calibrated Z preserved)",
            "M400 ; Wait for homing to complete before waiting",
            f"; {label}: {completed_label} complete -> {next_label} (expected surface Z={next_surface_z:.2f} mm).",
            f"M117 Next: {next_label} ({wait_s:.0f}s wait)",
            f"G4 P{wait_ms} ; Step 4: Wait {wait_s:.1f}s before {next_label} (adjust book/page now)",
        ]
        if extra_notes:
            lines.extend(extra_notes)
        if (
            allow_manual_pause_cmd
            and machine.pause_firmware_verified
            and machine.pause_command in {"M0", "M25"}
        ):
            lines.append(
                f"{machine.pause_command} ; Optional verified firmware pause before {next_label}"
            )
        lines.extend(
            [
                "G21 ; Re-assert millimeter units",
                "G90 ; Re-assert absolute positioning (coordinates preserved; NO G92/G28 Z/M84)",
                f"G0 Z{max_safe:.{dp}f} F{z_f:.0f} ; Maintain safe Z travel clearance before {next_label}",
            ]
        )
        return lines

    @classmethod
    def _build_page_pause_commands(
        cls,
        *,
        completed_page_num: int,
        next_page_num: int,
        z_safe_park: float,
        next_z_safe: float,
        next_surface_z: float,
        machine: MachineProfile,
        travel_f: float,
        z_f: float,
        dp: int,
        wait_s: float = 3.0,
        next_book_mm: float | None = None,
        next_start_xy: tuple[float, float] | None = None,
    ) -> list[str]:
        return cls._build_transition_sequence(
            label="PAGE TURN CHECKPOINT",
            completed_label=f"Page {completed_page_num}",
            next_label=f"Page {next_page_num}",
            z_safe_lift=z_safe_park,
            next_z_safe=next_z_safe,
            next_surface_z=next_surface_z,
            machine=machine,
            travel_f=travel_f,
            z_f=z_f,
            dp=dp,
            wait_s=wait_s,
            allow_manual_pause_cmd=True,
            next_book_mm=next_book_mm,
            next_start_xy=next_start_xy,
        )

    def generate(
        self,
        trajectories: DocumentTrajectories,
        machine: MachineProfile,
        config: GCodeGenerationConfig | None = None,
    ) -> GeneratedGCode:
        cfg = config or GCodeGenerationConfig()
        if not trajectories.pages:
            raise GCodeGenerationError("Cannot generate G-code from empty document trajectories.")

        if not math.isfinite(machine.pen_offset_x_mm) or not math.isfinite(machine.pen_offset_y_mm) or not math.isfinite(machine.pen_offset_z_mm):
            raise GCodeGenerationError("Pen XY/Z offset configuration contains non-finite values.")
        if machine.pen_offset_z_mm >= 0.0:
            raise GCodeGenerationError(
                f"Unsafe pen Z offset ({machine.pen_offset_z_mm:+.2f} mm): pen tip must extend below nozzle tip (negative Z offset)."
            )

        ps = machine.paper_surface
        if ps.coordinate_reference_lost:
            raise GCodeGenerationError(
                ps.reference_lost_reason or "Machine coordinate reference lost. Re-verify reference before running."
            )

        z_profiles = self._resolve_page_z_profiles(trajectories, machine, cfg)
        z0 = z_profiles[0]
        z_down, z_up, z_safe = z0.pen_down_z_mm, z0.pen_up_z_mm, z0.safe_travel_z_mm
        max_book_mm = max(zp.book_thickness_mm for zp in z_profiles)

        write_f = cfg.writing_speed_mm_min or machine.writing_speed_mm_min
        travel_f = cfg.travel_speed_mm_min or machine.travel_speed_mm_min
        z_f = cfg.z_speed_mm_min or machine.z_speed_mm_min
        if write_f <= 0 or write_f > machine.max_xy_speed_mm_min:
            raise GCodeGenerationError(
                f"Writing speed {write_f} mm/min exceeds machine limit {machine.max_xy_speed_mm_min} mm/min."
            )
        if travel_f <= 0 or travel_f > machine.max_xy_speed_mm_min:
            raise GCodeGenerationError(
                f"Travel speed {travel_f} mm/min exceeds machine limit {machine.max_xy_speed_mm_min} mm/min."
            )
        if z_f <= 0 or z_f > machine.max_z_speed_mm_min:
            raise GCodeGenerationError(
                f"Z speed {z_f} mm/min exceeds machine limit {machine.max_z_speed_mm_min} mm/min."
            )
        dp = cfg.decimal_places

        startup_lines = machine.startup_sequence_for_job(decimal_places=dp, book_thickness_mm=max_book_mm)
        end_lines = machine.end_sequence_for_job(decimal_places=dp, book_thickness_mm=max_book_mm)

        mp_plan = (
            build_multipass_plan(trajectories, machine, orientation=cfg.orientation)
            if cfg.enable_multipass
            else None
        )

        per_page_gcode: list[str] = []
        per_pass_gcode: list[str] = []
        per_pass_book_mm: list[float] = []
        effective_pause_mode = (
            machine.pause_command
            if (machine.pause_firmware_verified and machine.pause_command in {"M0", "M25"})
            else "SINGLE_FILE (Auto Home + 3s Dwell)"
        )
        combined_lines: list[str] = [
            "; HandWrite Studio - Validated Native Pen Plotting G-Code",
            f"; Target Machine: {machine.model_name} ({machine.name})",
            f"; Offset Verified: {'YES' if (machine.is_calibrated or machine.vertical_offset_verified) else 'NO (INITIAL 10MM ESTIMATE - VERIFY ONCE)'}",
            "; Heater Commands: DISABLED (Nozzle & Bed remain 0C ambient; zero heater commands)",
            f"; Offset Convention ({OFFSET_CONVENTION}): X={machine.pen_offset_x_mm:+.2f} mm, Y={machine.pen_offset_y_mm:+.2f} mm, Z={machine.pen_offset_z_mm:+.2f} mm",
            f"; Book Thickness (mm): {z0.book_thickness_mm:.2f} | Page-Turn Delta: {cfg.page_turn_thickness_delta_mm:+.3f} mm/page",
            f"; Tool Geometry (mm): Pen-below-Nozzle={abs(machine.pen_offset_z_mm):.2f}, Nozzle Clearance={z0.nozzle_clearance_mm:.2f}, Mount Clearance={z0.mount_clearance_mm:.2f}",
            f"; Derived Carriage Z (mm): Down={z_down:.3f}, Up={z_up:.3f}, SafeTravel={z_safe:.3f} | SurfaceZ={z0.surface_z_mm:.3f}",
            f"; Profile: {trajectories.profile_name} | Seed: {trajectories.seed} | Pages: {len(trajectories.pages)} | Orientation: {cfg.orientation}",
            f"; Transition Mode: {effective_pause_mode} | Output: SINGLE_COMBINED_FILE",
            f"; Multi-Pass Mode: {'ACTIVE' if (mp_plan and mp_plan.requires_multipass) else 'SINGLE-PASS'}",
            "; Units: Millimeters (G21) | Positioning: Absolute (G90) | XYZ Only | Heating/Extrusion/Probing: DISABLED",
        ]

        if cfg.emit_accel_limits:
            write_accel = min(machine.max_accel_xy_mm_s2, 1500.0)
            travel_accel = min(machine.max_accel_xy_mm_s2, 2200.0)
            combined_lines.append(
                f"M204 P{write_accel:.0f} T{travel_accel:.0f} ; Plotting and travel acceleration limits"
            )

        combined_lines.extend(startup_lines)

        total_writing_mm = 0.0
        total_travel_mm = 0.0
        total_pen_lifts = 0
        total_z_travel_mm = 0.0
        pause_count = 0
        warnings: list[str] = list(trajectories.warnings)

        if not machine.is_calibrated and not machine.vertical_offset_verified:
            warnings.append(
                f"Using initial pen-to-nozzle vertical offset ({machine.pen_offset_z_mm:+.1f} mm); "
                "run the one-time verification procedure in Hardware Setup before unattended physical plotting."
            )

        ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()

        if mp_plan is not None and mp_plan.requires_multipass:
            warnings.extend(mp_plan.warnings)
            if machine.paper_surface.xy_homing_obstructed:
                warnings.append(
                    "XY homing is marked obstructed on this machine profile; transitions fall back to safe park position."
                )

            passes_by_page: dict[int, list] = {}
            for pp in mp_plan.passes:
                passes_by_page.setdefault(pp.page_index, []).append(pp)

            for idx, page in enumerate(trajectories.pages):
                zp = z_profiles[idx]
                p_down, p_up, p_safe = zp.pen_down_z_mm, zp.pen_up_z_mm, zp.safe_travel_z_mm
                p_start = machine.startup_sequence_for_job(decimal_places=dp, book_thickness_mm=zp.book_thickness_mm)
                p_end = machine.end_sequence_for_job(decimal_places=dp, book_thickness_mm=zp.book_thickness_mm)
                page_passes = passes_by_page.get(idx, [])
                page_combined_body: list[str] = []
                for p_idx, pp in enumerate(page_passes):
                    origin_x = (
                        pp.local_origin_x_mm
                        if pp.total_passes_on_page > 1
                        else (machine.origin_x_mm + machine.paper_start_x_mm)
                    )
                    origin_y = (
                        pp.local_origin_y_mm
                        if pp.total_passes_on_page > 1
                        else (machine.origin_y_mm + machine.paper_start_y_mm)
                    )
                    is_after_transition = (p_idx > 0) or (idx > 0 and cfg.include_page_pause)
                    pass_body, p_w, p_t, p_l, p_z = self._build_page_commands(
                        page=pp.local_page,
                        machine=machine,
                        cfg=cfg,
                        z_up=p_up,
                        z_down=p_down,
                        z_safe=p_safe,
                        surface_z_mm=zp.surface_z_mm,
                        write_f=write_f,
                        travel_f=travel_f,
                        z_f=z_f,
                        dp=dp,
                        origin_x_mm=origin_x,
                        origin_y_mm=origin_y,
                        start_with_positioning_dot=is_after_transition,
                        start_from_home=is_after_transition,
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
                        f"; Book Thickness (mm): {zp.book_thickness_mm:.2f} | SurfaceZ={zp.surface_z_mm:.3f}",
                        f"; Doc Y Region: {pp.doc_y_start_mm:.1f}..{pp.doc_y_end_mm:.1f} mm | Shift Upward: {pp.paper_to_plate_shift_y_mm:.1f} mm",
                        f"; Machine: {machine.model_name} | Derived Carriage Z (mm): Down={p_down:.3f}, Up={p_up:.3f}, SafeTravel={p_safe:.3f}",
                        *p_start,
                        pass_header,
                        *pass_body,
                        pass_footer,
                        *p_end,
                    ]
                    per_pass_gcode.append("\n".join(standalone_pass) + "\n")
                    per_pass_book_mm.append(zp.book_thickness_mm)

                    page_combined_body.append(pass_header)
                    page_combined_body.extend(pass_body)
                    page_combined_body.append(pass_footer)

                    if p_idx < len(page_passes) - 1:
                        pause_count += 1
                        nxt_pp = page_passes[p_idx + 1]
                        nxt_ox = (
                            nxt_pp.local_origin_x_mm
                            if nxt_pp.total_passes_on_page > 1
                            else (machine.origin_x_mm + machine.paper_start_x_mm)
                        )
                        nxt_oy = (
                            nxt_pp.local_origin_y_mm
                            if nxt_pp.total_passes_on_page > 1
                            else (machine.origin_y_mm + machine.paper_start_y_mm)
                        )
                        nxt_xy = self._first_stroke_machine_xy(
                            nxt_pp.local_page,
                            machine,
                            cfg,
                            origin_x_mm=nxt_ox,
                            origin_y_mm=nxt_oy,
                        )
                        page_combined_body.extend(
                            self._build_transition_sequence(
                                label="REPOSITION CHECKPOINT",
                                completed_label=f"Page {idx + 1} Section {p_idx + 1}",
                                next_label=f"Page {idx + 1} Section {p_idx + 2}",
                                z_safe_lift=p_safe,
                                next_z_safe=p_safe,
                                next_surface_z=zp.surface_z_mm,
                                machine=machine,
                                travel_f=travel_f,
                                z_f=z_f,
                                dp=dp,
                                wait_s=cfg.transition_wait_s,
                                allow_manual_pause_cmd=True,
                                extra_notes=[
                                    "; Y-axis writing section completed; printer homed XY for 3.0s adjustment window."
                                ],
                                next_book_mm=zp.book_thickness_mm,
                                next_start_xy=nxt_xy,
                            )
                        )

                standalone_page = [
                    f"; HandWrite Studio - Page {idx + 1} of {len(trajectories.pages)}",
                    f"; Book Thickness (mm): {zp.book_thickness_mm:.2f} | SurfaceZ={zp.surface_z_mm:.3f}",
                    f"; Machine: {machine.model_name} | Derived Carriage Z (mm): Down={p_down:.3f}, Up={p_up:.3f}, SafeTravel={p_safe:.3f}",
                    *p_start,
                    *page_combined_body,
                    *p_end,
                ]
                per_page_gcode.append("\n".join(standalone_page) + "\n")
                combined_lines.append(
                    f"; --- BEGIN PAGE {idx + 1} (Book={zp.book_thickness_mm:.2f}mm, SurfaceZ={zp.surface_z_mm:.2f}mm) ---"
                )
                combined_lines.extend(page_combined_body)
                combined_lines.append(f"; --- END PAGE {idx + 1} ---")
                if idx < len(trajectories.pages) - 1 and cfg.include_page_pause:
                    pause_count += 1
                    next_zp = z_profiles[idx + 1]
                    next_page_passes = passes_by_page.get(idx + 1, [])
                    if next_page_passes:
                        np0 = next_page_passes[0]
                        nox = (
                            np0.local_origin_x_mm
                            if np0.total_passes_on_page > 1
                            else (machine.origin_x_mm + machine.paper_start_x_mm)
                        )
                        noy = (
                            np0.local_origin_y_mm
                            if np0.total_passes_on_page > 1
                            else (machine.origin_y_mm + machine.paper_start_y_mm)
                        )
                        nxt_pg_xy = self._first_stroke_machine_xy(
                            np0.local_page,
                            machine,
                            cfg,
                            origin_x_mm=nox,
                            origin_y_mm=noy,
                        )
                    else:
                        nxt_pg_xy = None
                    combined_lines.extend(
                        self._build_page_pause_commands(
                            completed_page_num=idx + 1,
                            next_page_num=idx + 2,
                            z_safe_park=p_safe,
                            next_z_safe=next_zp.safe_travel_z_mm,
                            next_surface_z=next_zp.surface_z_mm,
                            machine=machine,
                            travel_f=travel_f,
                            z_f=z_f,
                            dp=dp,
                            wait_s=cfg.transition_wait_s,
                            next_book_mm=next_zp.book_thickness_mm,
                            next_start_xy=nxt_pg_xy,
                        )
                    )
        else:
            for idx, page in enumerate(trajectories.pages):
                fits, fit_msg = machine.paper_fits_usable_area(
                    orientation=cfg.orientation,
                    paper_width_mm=page.width_mm,
                    paper_height_mm=page.height_mm,
                )
                if not fits:
                    warnings.append(fit_msg)

                zp = z_profiles[idx]
                p_down, p_up, p_safe = zp.pen_down_z_mm, zp.pen_up_z_mm, zp.safe_travel_z_mm
                p_start = machine.startup_sequence_for_job(decimal_places=dp, book_thickness_mm=zp.book_thickness_mm)
                p_end = machine.end_sequence_for_job(decimal_places=dp, book_thickness_mm=zp.book_thickness_mm)

                is_after_transition = idx > 0 and cfg.include_page_pause
                page_body, p_write_mm, p_travel_mm, p_lifts, p_z_mm = self._build_page_commands(
                    page=page,
                    machine=machine,
                    cfg=cfg,
                    z_up=p_up,
                    z_down=p_down,
                    z_safe=p_safe,
                    surface_z_mm=zp.surface_z_mm,
                    write_f=write_f,
                    travel_f=travel_f,
                    z_f=z_f,
                    dp=dp,
                    start_with_positioning_dot=is_after_transition,
                    start_from_home=is_after_transition,
                )
                total_writing_mm += p_write_mm
                total_travel_mm += p_travel_mm
                total_pen_lifts += p_lifts
                total_z_travel_mm += p_z_mm

                standalone = [
                    f"; HandWrite Studio - Page {idx + 1} of {len(trajectories.pages)}",
                    f"; Book Thickness (mm): {zp.book_thickness_mm:.2f} | SurfaceZ={zp.surface_z_mm:.3f}",
                    f"; Machine: {machine.model_name} | Derived Carriage Z (mm): Down={p_down:.3f}, Up={p_up:.3f}, SafeTravel={p_safe:.3f}",
                    *p_start,
                    *page_body,
                    *p_end,
                ]
                standalone_txt = "\n".join(standalone) + "\n"
                per_page_gcode.append(standalone_txt)
                per_pass_gcode.append(standalone_txt)
                per_pass_book_mm.append(zp.book_thickness_mm)

                combined_lines.append(
                    f"; --- BEGIN PAGE {idx + 1} (Book={zp.book_thickness_mm:.2f}mm, SurfaceZ={zp.surface_z_mm:.2f}mm) ---"
                )
                combined_lines.extend(page_body)
                combined_lines.append(f"; --- END PAGE {idx + 1} ---")
                if idx < len(trajectories.pages) - 1 and cfg.include_page_pause:
                    pause_count += 1
                    next_zp = z_profiles[idx + 1]
                    nxt_pg_xy = self._first_stroke_machine_xy(trajectories.pages[idx + 1], machine, cfg)
                    combined_lines.extend(
                        self._build_page_pause_commands(
                            completed_page_num=idx + 1,
                            next_page_num=idx + 2,
                            z_safe_park=p_safe,
                            next_z_safe=next_zp.safe_travel_z_mm,
                            next_surface_z=next_zp.surface_z_mm,
                            machine=machine,
                            travel_f=travel_f,
                            z_f=z_f,
                            dp=dp,
                            wait_s=cfg.transition_wait_s,
                            next_book_mm=next_zp.book_thickness_mm,
                            next_start_xy=nxt_pg_xy,
                        )
                    )

        if len(trajectories.pages) > 1 and cfg.include_page_pause and machine.paper_surface.xy_homing_obstructed:
            warnings.append(
                "XY homing is marked obstructed on this machine profile; page transition homing is blocked until cleared."
            )

        combined_lines.extend(end_lines)
        combined_text = "\n".join(combined_lines) + "\n"

        min_book_mm = min(zp.book_thickness_mm for zp in z_profiles)
        distinct_thicknesses = {round(zp.book_thickness_mm, 3) for zp in z_profiles}
        report = self._validator.validate(
            combined_text,
            machine,
            book_thickness_mm=None if len(distinct_thicknesses) > 1 else min_book_mm,
        )
        for p_idx, p_code in enumerate(per_page_gcode):
            p_rep = self._validator.validate(p_code, machine, book_thickness_mm=z_profiles[p_idx].book_thickness_mm)
            if not p_rep.is_valid:
                for err in p_rep.errors:
                    report.errors.append(
                        err.model_copy(update={"message": f"[Page {p_idx + 1}] {err.message}"})
                    )
                report.is_valid = False
        for pass_i, pass_code in enumerate(per_pass_gcode):
            p_book_mm = per_pass_book_mm[pass_i] if pass_i < len(per_pass_book_mm) else min_book_mm
            pp_rep = self._validator.validate(pass_code, machine, book_thickness_mm=p_book_mm)
            if not pp_rep.is_valid:
                for err in pp_rep.errors:
                    report.errors.append(
                        err.model_copy(update={"message": f"[Pass {pass_i + 1}] {err.message}"})
                    )
                report.is_valid = False

        xy_write_s = total_writing_mm / (write_f / 60.0)
        xy_travel_s = total_travel_mm / (travel_f / 60.0)
        z_s = total_z_travel_mm / (z_f / 60.0)
        transition_overhead_s = pause_count * (cfg.transition_wait_s + 3.0)
        est_duration_s = round((xy_write_s + xy_travel_s + z_s) * 1.15 + transition_overhead_s, 1)

        logger.info(
            "Generated G-code: pages=%d, passes=%d, pauses=%d, pause_cmd=%s, book_mm=%.2f, valid=%s, write_mm=%.1f",
            len(trajectories.pages),
            max(len(per_pass_gcode), len(trajectories.pages)),
            pause_count,
            machine.pause_command,
            z0.book_thickness_mm,
            report.is_valid,
            total_writing_mm,
        )

        return GeneratedGCode(
            combined_gcode=combined_text,
            per_page_gcode=per_page_gcode,
            per_pass_gcode=per_pass_gcode,
            multipass_plan=mp_plan.model_dump(mode="json") if mp_plan is not None else {},
            z_profiles_by_page=[
                {
                    "book_thickness_mm": zp.book_thickness_mm,
                    "surface_z_mm": zp.surface_z_mm,
                    "pen_down_z_mm": zp.pen_down_z_mm,
                    "pen_up_z_mm": zp.pen_up_z_mm,
                    "safe_travel_z_mm": zp.safe_travel_z_mm,
                    "nozzle_clearance_mm": zp.nozzle_clearance_mm,
                }
                for zp in z_profiles
            ],
            pause_command_used=machine.pause_command,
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
        z_safe: float,
        surface_z_mm: float,
        write_f: float,
        travel_f: float,
        z_f: float,
        dp: int,
        origin_x_mm: float | None = None,
        origin_y_mm: float | None = None,
        start_with_positioning_dot: bool = False,
        start_from_home: bool = False,
    ) -> tuple[list[str], float, float, int, float]:
        ox_eff = (machine.origin_x_mm + machine.paper_start_x_mm) if origin_x_mm is None else origin_x_mm
        oy_eff = (machine.origin_y_mm + machine.paper_start_y_mm) if origin_y_mm is None else origin_y_mm
        cmds: list[str] = [
            f"G0 Z{z_safe:.{dp}f} F{z_f:.0f} ; Ensure safe travel Z before first page move",
        ]
        writing_len = 0.0
        travel_len = 0.0
        pen_lifts = 0
        z_travel = 0.0
        if start_from_home:
            hx, hy = machine.expected_home_xy()
            last_xy = Point2D(x=hx, y=hy)
        else:
            last_xy = Point2D(x=ox_eff, y=oy_eff)
        ps = machine.paper_surface
        first_stroke = True

        valid_strokes = [s for s in page.strokes if len(s.points) >= 2]
        prev_word_id: str | None = None
        pen_is_down = False

        for s_idx, stroke in enumerate(valid_strokes):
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
            for idx_pt, m_pt in enumerate(mapped_pts):
                z_chk = z_up if (idx_pt == 0 and not pen_is_down) else z_down
                env_ok, env_msg = ps.check_tool_collision_envelope(
                    m_pt.x,
                    m_pt.y,
                    z_chk,
                    pen_offset_x_mm=machine.pen_offset_x_mm,
                    pen_offset_y_mm=machine.pen_offset_y_mm,
                    pen_offset_z_mm=machine.pen_offset_z_mm,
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

                if z_chk - surface_z_mm < 0.5:
                    raise GCodeGenerationError(
                        f"Unsafe nozzle Z ({z_chk:.2f} mm) relative to book surface ({surface_z_mm:.2f} mm)."
                    )

            cur_wid = stroke.word_id if not stroke.is_diagram else None
            next_stroke = valid_strokes[s_idx + 1] if (s_idx + 1) < len(valid_strokes) else None
            next_wid = (
                next_stroke.word_id
                if (next_stroke is not None and not next_stroke.is_diagram)
                else None
            )
            continue_same_word = (
                pen_is_down
                and cur_wid is not None
                and cur_wid == prev_word_id
            )
            keep_down_for_next = (
                cur_wid is not None
                and cur_wid == next_wid
            )

            start_pt = mapped_pts[0]
            emitted_write_f = False
            if continue_same_word:
                # Word-level continuous pen contact: move directly to next stroke
                # inside the same word with the pen kept DOWN (no G0, no Z lift).
                seg_len = last_xy.distance_to(start_pt)
                if seg_len >= cfg.min_segment_length_mm and math.isfinite(start_pt.x) and math.isfinite(start_pt.y):
                    cmds.append(f"G1 X{start_pt.x:.{dp}f} Y{start_pt.y:.{dp}f} F{write_f:.0f}")
                    writing_len += seg_len
                    emitted_write_f = True
            else:
                # Rapid travel while pen is UP (first stroke approaches at z_safe, then lowers to z_up)
                travel_len += last_xy.distance_to(start_pt)
                cmds.append(f"G0 X{start_pt.x:.{dp}f} Y{start_pt.y:.{dp}f} F{travel_f:.0f}")
                if first_stroke:
                    cmds.append(f"G0 Z{z_up:.{dp}f} F{z_f:.0f}")
                    z_travel += abs(z_safe - z_up)
                    if start_with_positioning_dot:
                        cmds.append(
                            f"G1 Z{z_down:.{dp}f} F{z_f:.0f} ; Step 6: Brief pen-down positioning dot at starting XY"
                        )
                        cmds.append("G4 P40 ; Brief dwell (40ms) for tiny positioning indication")
                        cmds.append(
                            f"G0 Z{z_up:.{dp}f} F{z_f:.0f} ; Step 7: Lift pen after positioning indication"
                        )
                        z_travel += 2.0 * abs(z_up - z_down)
                        pen_lifts += 1
                    down_comment = " ; Step 8: Lower pen once more to start handwriting" if start_with_positioning_dot else ""
                    first_stroke = False
                else:
                    down_comment = ""

                # Lower pen to paper once for the entire word
                cmds.append(f"G1 Z{z_down:.{dp}f} F{z_f:.0f}{down_comment}")
                z_travel += abs(z_up - z_down)
                pen_is_down = True

            prev = start_pt
            for idx_out, pt in enumerate(mapped_pts[1:], start=1):
                seg_len = prev.distance_to(pt)
                is_last = idx_out == len(mapped_pts) - 1
                if seg_len < cfg.min_segment_length_mm and not is_last:
                    continue
                if math.isfinite(pt.x) and math.isfinite(pt.y):
                    if not emitted_write_f:
                        cmds.append(f"G1 X{pt.x:.{dp}f} Y{pt.y:.{dp}f} F{write_f:.0f}")
                        emitted_write_f = True
                    else:
                        cmds.append(f"G1 X{pt.x:.{dp}f} Y{pt.y:.{dp}f}")
                    writing_len += seg_len
                    prev = pt

            last_xy = prev
            prev_word_id = cur_wid

            if not keep_down_for_next:
                # Lift pen only after completing the entire word (or at page/line end)
                cmds.append(f"G0 Z{z_up:.{dp}f} F{z_f:.0f}")
                z_travel += abs(z_up - z_down)
                pen_lifts += 1
                pen_is_down = False

        return cmds, writing_len, travel_len, pen_lifts, z_travel
