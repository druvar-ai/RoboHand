"""Machine profile schema and safety validation for 3D printer pen-plotting."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from core.exceptions import MachineConfigError
from core.geometry.transforms import (
    NOMINAL_PEN_OFFSET_X_MM,
    NOMINAL_PEN_OFFSET_Y_MM,
    NOMINAL_PEN_OFFSET_Z_MM,
    ZCompensationProfile,
    compute_height_compensation_z,
    paper_footprint_nozzle_bounds,
    printable_area_in_page_coords,
)
from core.printer.paper_surface_calibration import PaperSurfaceCalibration
from core.security import atomic_write_text


class MachineProfile(BaseModel):
    """Configurable machine geometry, motion limits, and pen-mount calibration settings.

    Note: Default values represent uncalibrated nominal starting points and MUST be
    measured and verified on the physical printer before running a plotting job.
    """

    name: str = Field(min_length=1, max_length=120)
    model_name: str = "Anycubic Kobra 2 Neo"
    profile_version: str = "2.3"
    firmware_flavor: Literal["Marlin", "Klipper-Compatible"] = "Marlin"
    is_calibrated: bool = False
    calibration_warning: str = (
        "Uncalibrated template. Verify pen mount offsets, bed bounds, paper placement, "
        "and Z pen-up/pen-down heights before physical plotting."
    )

    # Physical bed dimensions (mm)
    bed_width_mm: float = Field(default=220.0, gt=20.0, le=1000.0)
    bed_depth_mm: float = Field(default=220.0, gt=20.0, le=1000.0)
    max_z_mm: float = Field(default=250.0, gt=10.0, le=1000.0)

    # Usable writing bounds inside the bed (accounting for clips/pen mount clearance)
    usable_min_x_mm: float = Field(default=10.0, ge=0.0)
    usable_min_y_mm: float = Field(default=10.0, ge=0.0)
    usable_max_x_mm: float = Field(default=210.0, gt=10.0)
    usable_max_y_mm: float = Field(default=210.0, gt=10.0)

    # Physical writing / wing plate dimensions & calibrated printer travel limits (mm)
    plate_x_mm: float = Field(default=230.0, gt=20.0, le=1000.0)
    plate_y_mm: float = Field(default=230.0, gt=20.0, le=1000.0)
    plate_origin_x_mm: float = Field(default=0.0, ge=-100.0, le=500.0)
    plate_origin_y_mm: float = Field(default=0.0, ge=-100.0, le=500.0)
    home_x_mm: float = Field(default=0.0, ge=-100.0, le=500.0)
    home_y_mm: float = Field(default=0.0, ge=-100.0, le=500.0)
    home_offset_x_mm: float = Field(default=0.0, ge=-100.0, le=100.0)
    home_offset_y_mm: float = Field(default=0.0, ge=-100.0, le=100.0)
    home_coordinate_reference_confirmed: bool = True
    paper_start_x_mm: float = Field(default=0.0, ge=-100.0, le=500.0)
    paper_start_y_mm: float = Field(default=0.0, ge=-100.0, le=500.0)
    calibrated_travel_x_mm: float | None = Field(default=None, gt=10.0, le=1000.0)
    calibrated_travel_y_mm: float | None = Field(default=None, gt=10.0, le=1000.0)
    safety_margin_mm: float = Field(default=0.0, ge=0.0, le=50.0)

    # Paper corner origin on bed/plate (mm) and paper dimensions (mm)
    # Default origin_x_mm=75.0 aligns paper left edge with usable_min_x(10.0) + nominal pen offset(+65.0)
    origin_x_mm: float = Field(default=75.0, ge=0.0)
    origin_y_mm: float = Field(default=10.0, ge=0.0)
    paper_width_mm: float = Field(default=148.0, gt=10.0, le=600.0)
    paper_height_mm: float = Field(default=200.0, gt=10.0, le=800.0)
    paper_thickness_mm: float = Field(default=0.10, ge=0.0, le=5.0)
    paper_surface_reference_mm: float = Field(default=0.0, ge=-5.0, le=150.0)

    # Signed pen-tip offsets relative to nozzle tip (mm): pen_world = nozzle_world + offset
    pen_mounting_orientation: str = "Right of Nozzle (+X Side Clamp)"
    pen_offset_x_mm: float = Field(default=NOMINAL_PEN_OFFSET_X_MM, ge=-150.0, le=150.0)
    pen_offset_y_mm: float = Field(default=NOMINAL_PEN_OFFSET_Y_MM, ge=-150.0, le=150.0)
    pen_offset_z_mm: float = Field(default=NOMINAL_PEN_OFFSET_Z_MM, ge=-60.0, le=60.0)

    # Multi-pass notebook repositioning & single-file transition settings
    # Legacy "SEPARATE_FILES" values are kept schema-compatible on load only and always export as ONE combined file.
    pause_firmware_verified: bool = False
    pause_command: Literal["SINGLE_FILE", "M0", "M25", "SEPARATE_FILES"] = "SINGLE_FILE"
    pause_settling_delay_s: float = Field(default=3.0, ge=0.0, le=30.0)
    multipass_overlap_mm: float = Field(default=6.0, ge=0.0, le=40.0)
    repositioning_offset_y_mm: float = Field(default=0.0, ge=-100.0, le=100.0)
    top_edge_alignment_y_mm: float = Field(default=0.0, ge=-50.0, le=50.0)
    bottom_edge_alignment_y_mm: float = Field(default=0.0, ge=-50.0, le=50.0)

    # Z-axis pen control heights & persistent offset verification (mm)
    pen_lift_height_mm: float = Field(default=5.0, ge=1.5, le=80.0)
    safe_travel_lift_mm: float = Field(default=12.0, ge=2.0, le=120.0)
    writing_pressure_offset_mm: float = Field(default=0.0, ge=-3.0, le=5.0)
    vertical_offset_verified: bool = False
    verified_at: str | None = None
    verification_notes: str = ""

    safe_z_mm: float = Field(default=15.0, ge=2.0, le=200.0)
    z_pen_up_mm: float = Field(default=6.0, ge=0.5, le=100.0)
    z_pen_down_mm: float = Field(default=1.5, ge=0.0, le=100.0)
    min_allowed_z_mm: float = Field(default=0.0, ge=-5.0, le=50.0)
    z_offset_adjustment_mm: float = Field(default=0.0, ge=-10.0, le=10.0)
    preserve_coordinate_reference_on_end: bool = True
    paper_surface: PaperSurfaceCalibration = Field(default_factory=PaperSurfaceCalibration)

    # Speeds (mm/min for G-code F parameter) and acceleration limits (mm/s^2)
    writing_speed_mm_min: float = Field(default=3600.0, gt=60.0, le=12000.0)
    travel_speed_mm_min: float = Field(default=9000.0, gt=60.0, le=18000.0)
    z_speed_mm_min: float = Field(default=1200.0, gt=30.0, le=3000.0)
    max_xy_speed_mm_min: float = Field(default=9000.0, gt=100.0, le=24000.0)
    max_z_speed_mm_min: float = Field(default=1800.0, gt=60.0, le=6000.0)
    max_accel_xy_mm_s2: float = Field(default=1800.0, gt=50.0, le=10000.0)
    max_accel_z_mm_s2: float = Field(default=200.0, gt=10.0, le=2000.0)

    # Configurable start/end G-code (XYZ only: NO heating M104/M109/M140/M190, NO auto-probe G29, NO extrusion E)
    start_gcode_lines: list[str] = Field(
        default_factory=lambda: [
            "G21 ; Set units to millimeters",
            "G90 ; Absolute positioning",
            "G0 Z15.000 F1200 ; Lift to safe Z travel height before XY rapid",
        ]
    )
    end_gcode_lines: list[str] = Field(
        default_factory=lambda: [
            "G0 Z15.000 F1200 ; Raise pen to safe Z",
            "M400 ; Wait for buffered moves to complete before homing",
            "G28 X Y ; Return XY carriage to actual home position safely (Z untouched)",
            "M400 ; Wait for homing to complete",
        ]
    )

    @model_validator(mode="after")
    def _validate_geometry(self) -> "MachineProfile":
        if self.usable_max_x_mm <= self.usable_min_x_mm:
            raise ValueError("usable_max_x_mm must be greater than usable_min_x_mm")
        if self.usable_max_y_mm <= self.usable_min_y_mm:
            raise ValueError("usable_max_y_mm must be greater than usable_min_y_mm")
        if self.usable_max_x_mm > self.bed_width_mm or self.usable_max_y_mm > self.bed_depth_mm:
            raise ValueError("Usable writing area cannot exceed physical bed dimensions")
        if self.z_pen_up_mm <= self.z_pen_down_mm:
            raise ValueError("z_pen_up_mm must be strictly greater than z_pen_down_mm")
        if self.safe_z_mm < self.z_pen_up_mm:
            raise ValueError("safe_z_mm must be >= z_pen_up_mm")
        if self.z_pen_down_mm < self.min_allowed_z_mm:
            raise ValueError("z_pen_down_mm cannot be lower than min_allowed_z_mm")
        if self.safe_travel_lift_mm < self.pen_lift_height_mm:
            raise ValueError("safe_travel_lift_mm must be >= pen_lift_height_mm")
        if self.writing_speed_mm_min > self.max_xy_speed_mm_min:
            raise ValueError("writing_speed_mm_min exceeds max_xy_speed_mm_min")
        if self.travel_speed_mm_min > self.max_xy_speed_mm_min:
            raise ValueError("travel_speed_mm_min exceeds max_xy_speed_mm_min")
        if self.z_speed_mm_min > self.max_z_speed_mm_min:
            raise ValueError("z_speed_mm_min exceeds max_z_speed_mm_min")
        return self

    def effective_pen_lift_height_mm(self) -> float:
        """Return configured pen lift height above writing contact (mm)."""
        if self.paper_surface.is_calibrated:
            return round(max(self.pen_lift_height_mm, self.paper_surface.pen_up_clearance_mm), 3)
        return round(self.pen_lift_height_mm, 3)

    def effective_safe_travel_lift_mm(self) -> float:
        """Return configured safe travel clearance above writing contact (mm)."""
        if self.paper_surface.is_calibrated:
            return round(max(self.safe_travel_lift_mm, self.paper_surface.safe_travel_clearance_mm, self.effective_pen_lift_height_mm()), 3)
        return round(max(self.safe_travel_lift_mm, self.effective_pen_lift_height_mm()), 3)

    def effective_writing_pressure_offset_mm(self) -> float:
        """Return configured writing height/pressure fine offset (mm)."""
        if self.paper_surface.is_calibrated and abs(self.paper_surface.pen_down_contact_offset_mm) > 1e-6:
            return round(self.paper_surface.pen_down_contact_offset_mm, 3)
        if abs(self.writing_pressure_offset_mm) > 1e-6:
            return round(self.writing_pressure_offset_mm, 3)
        return round(self.z_offset_adjustment_mm, 3)

    def resolve_z_profile(self, book_thickness_mm: float | None = None) -> ZCompensationProfile:
        """Authoritatively compute surface Z, pen-down Z, pen-up Z, and safe travel Z for a book thickness.

        Uses the persistent printer profile's pen-to-nozzle vertical offset and mounting geometry
        without requiring hardware recalibration when book/page thickness changes.
        """
        ps = self.paper_surface
        if not math.isfinite(self.pen_offset_z_mm) or self.pen_offset_z_mm >= 0.0:
            raise MachineConfigError(
                f"Invalid pen vertical offset ({self.pen_offset_z_mm:+.2f} mm): "
                "pen tip must extend below nozzle tip (negative Z)."
            )

        plate_stack = ps.plate_thickness_mm + ps.spacer_thickness_mm + ps.additional_mounting_height_mm
        if book_thickness_mm is not None:
            eff_book = float(book_thickness_mm)
        elif ps.is_calibrated or ps.is_raised_surface_active():
            eff_book = float(ps.notebook_thickness_mm if (ps.notebook_installed or ps.surface_mode == "raised_notebook") else 0.0)
        else:
            eff_book = float(self.paper_thickness_mm)

        if not math.isfinite(eff_book) or eff_book < 0.0:
            raise MachineConfigError(f"Invalid book/page thickness ({eff_book} mm): must be >= 0.0 mm.")

        if ps.is_calibrated:
            if ps.coordinate_reference_lost:
                raise MachineConfigError(
                    ps.reference_lost_reason or "Machine coordinate reference lost. Re-verify reference before running."
                )
            if ps.calibrated_stack_total_mm <= 0.0 and not ps.notebook_installed and ps.surface_mode == "flat_sheet":
                base_surface = ps.measured_paper_surface_z_mm
                delta = eff_book - base_surface if book_thickness_mm is not None else 0.0
            else:
                delta = (plate_stack + eff_book) - ps.calibrated_stack_total_mm

            surface_z = round(max(0.0, ps.bare_bed_z_reference_mm + ps.measured_paper_surface_z_mm + delta), 3)
            pen_down_z = round(ps.pen_contact_z_mm + ps.pen_down_contact_offset_mm + delta, 3)
            lift_h = max(self.pen_lift_height_mm, ps.pen_up_clearance_mm)
            safe_h = max(lift_h, self.safe_travel_lift_mm, ps.safe_travel_clearance_mm)
            pen_up_z = round(max(ps.pen_up_z_mm + delta, pen_down_z + lift_h), 3)
            safe_z = round(max(ps.safe_travel_z_mm + delta, pen_up_z, pen_down_z + safe_h), 3)
            nozzle_clr = round(pen_down_z - surface_z, 3)
            mount_clr = round(nozzle_clr - ps.mount_lowest_body_below_nozzle_mm, 3)

            if ps.enforce_nozzle_clearance and nozzle_clr < ps.min_nozzle_clearance_mm - 0.05:
                raise MachineConfigError(
                    f"Nozzle-to-paper clearance ({nozzle_clr:.2f} mm) is below required "
                    f"{ps.min_nozzle_clearance_mm:.1f} mm."
                )
            if pen_down_z < self.min_allowed_z_mm or safe_z > self.max_z_mm:
                raise MachineConfigError(
                    f"Computed Z range [{pen_down_z:.2f}, {safe_z:.2f}] for book thickness {eff_book:.1f} mm "
                    f"falls outside printer limits [{self.min_allowed_z_mm:.1f}, {self.max_z_mm:.1f}] mm."
                )
            return ZCompensationProfile(
                book_thickness_mm=round(eff_book, 3),
                surface_z_mm=surface_z,
                pen_offset_z_mm=round(self.pen_offset_z_mm, 3),
                writing_pressure_offset_mm=round(ps.pen_down_contact_offset_mm, 3),
                pen_down_z_mm=pen_down_z,
                pen_up_z_mm=pen_up_z,
                safe_travel_z_mm=safe_z,
                nozzle_clearance_mm=nozzle_clr,
                mount_clearance_mm=mount_clr,
            )

        min_clr = (
            min(ps.min_nozzle_clearance_mm, abs(self.pen_offset_z_mm))
            if (ps.enforce_nozzle_clearance and self.vertical_offset_verified)
            else 2.5
        )
        try:
            return compute_height_compensation_z(
                reference_z_mm=self.paper_surface_reference_mm,
                plate_stack_mm=plate_stack,
                book_thickness_mm=eff_book,
                pen_offset_z_mm=self.pen_offset_z_mm,
                writing_pressure_offset_mm=self.effective_writing_pressure_offset_mm(),
                pen_lift_height_mm=self.effective_pen_lift_height_mm(),
                safe_travel_lift_mm=self.effective_safe_travel_lift_mm(),
                mount_lowest_body_below_nozzle_mm=ps.mount_lowest_body_below_nozzle_mm,
                min_nozzle_clearance_mm=min_clr,
                min_z_mm=self.min_allowed_z_mm,
                max_z_mm=self.max_z_mm,
            )
        except ValueError as exc:
            raise MachineConfigError(str(exc)) from exc

    def effective_z_pen_down(self, book_thickness_mm: float | None = None) -> float:
        """Compute effective pen-down Z coordinate using PaperSurfaceCalibration or configured offset transform."""
        return self.resolve_z_profile(book_thickness_mm).pen_down_z_mm

    def effective_z_pen_up(self, book_thickness_mm: float | None = None) -> float:
        """Compute effective pen-up clearance Z coordinate."""
        return self.resolve_z_profile(book_thickness_mm).pen_up_z_mm

    def effective_safe_z(self, book_thickness_mm: float | None = None) -> float:
        """Compute effective safe rapid travel Z height clearing paper, notebook, and clips."""
        return max(self.safe_z_mm, self.resolve_z_profile(book_thickness_mm).safe_travel_z_mm)

    def expected_home_xy(self) -> tuple[float, float]:
        """Return confirmed machine carriage (X, Y) coordinates after XY homing, including home offsets."""
        if not self.home_coordinate_reference_confirmed:
            raise MachineConfigError(
                "Machine home coordinate reference is unconfirmed; cannot assume (0, 0) home coordinates."
            )
        hx = float(self.home_x_mm) + float(self.home_offset_x_mm)
        hy = float(self.home_y_mm) + float(self.home_offset_y_mm)
        if not (math.isfinite(hx) and math.isfinite(hy)):
            raise MachineConfigError("Configured machine home coordinates contain non-finite values.")
        if hx < 0.0 or hx > self.bed_width_mm or hy < 0.0 or hy > self.bed_depth_mm:
            raise MachineConfigError(
                f"Configured home XY ({hx:.2f}, {hy:.2f}) falls outside bed limits "
                f"[0..{self.bed_width_mm:.1f}, 0..{self.bed_depth_mm:.1f}]."
            )
        return (round(hx, 3), round(hy, 3))

    def startup_sequence_for_job(
        self,
        *,
        decimal_places: int = 3,
        book_thickness_mm: float | None = None,
    ) -> list[str]:
        """Return safe native pen-plotter startup G-code: XYZ only, ZERO heating commands, ZERO G29 auto-level."""
        dp = decimal_places
        z_safe = self.effective_safe_z(book_thickness_mm=book_thickness_mm)
        ps = self.paper_surface
        has_book = book_thickness_mm is not None and book_thickness_mm > 1.0
        header_notes = [
            "; Native Pen-Plotter Startup (Anycubic Kobra 2 Neo)",
            "; Heaters DISABLED (0C ambient; zero heater commands); Extrusion DISABLED; Auto-level DISABLED",
        ]
        if ps.is_raised_surface_active() or ps.is_calibrated or has_book or self.vertical_offset_verified:
            lines = [
                *header_notes,
                "G21 ; Set units to millimeters",
                "G90 ; Absolute positioning",
                f"G0 Z{z_safe:.{dp}f} F{self.z_speed_mm_min:.0f} ; Lift to safe travel Z",
            ]
            if not ps.notebook_installed and not ps.is_raised_surface_active() and not has_book:
                lines.append("G28 X Y Z ; Bare-bed home axes (verified bed clear)")
                lines.append(f"G0 Z{z_safe:.{dp}f} F{self.z_speed_mm_min:.0f} ; Re-establish safe Z clearance")
            elif ps.allow_xy_homing_with_notebook and not ps.xy_homing_obstructed:
                lines.append("G28 X Y ; Safe XY-only home after verified pen-mount & notebook clearance (Z untouched)")
            return lines

        # Filter out any heating, probing, or unsafe bare-bed Z homing commands on non-calibrated template startup
        filtered_start = [
            ln for ln in self.start_gcode_lines
            if not ln.strip().upper().startswith(("M104", "M140", "M109", "M190", "G29", "M420", "G28"))
        ]
        if not any(ln.strip().upper().startswith("G21") for ln in filtered_start):
            filtered_start.insert(0, "G21 ; Set units to millimeters")
        if not any(ln.strip().upper().startswith("G90") for ln in filtered_start):
            filtered_start.insert(1, "G90 ; Absolute positioning")
        filtered_start = [
            ln for ln in filtered_start if "Z" not in ln.upper().split(";")[0]
        ]
        filtered_start.append(f"G0 Z{z_safe:.{dp}f} F{self.z_speed_mm_min:.0f} ; Lift to safe travel Z")
        return [*header_notes, *filtered_start]

    def end_sequence_for_job(
        self,
        *,
        decimal_places: int = 3,
        book_thickness_mm: float | None = None,
    ) -> list[str]:
        """Return safe shutdown G-code: lift pen to safe Z, run genuine XY homing only when verified safe."""
        from core.printer.homing_safety import evaluate_homing_safety

        dp = decimal_places
        z_safe = self.effective_safe_z(book_thickness_mm=book_thickness_mm)
        lines = [
            f"G0 Z{z_safe:.{dp}f} F{self.z_speed_mm_min:.0f} ; Lift pen to safe travel Z height",
            "M400 ; Wait for buffered moves to complete before homing",
        ]
        assess = evaluate_homing_safety(
            self,
            book_thickness_mm=book_thickness_mm,
            z_lift_mm=z_safe,
        )
        if assess.is_safe:
            lines.append("G28 X Y ; Return XY carriage to actual home position safely (Z untouched)")
            lines.append("M400 ; Wait for homing to complete")
        else:
            lines.append(
                f"; SAFETY HOLD: Automatic XY homing skipped ({assess.reason_code}) — {'; '.join(assess.block_reasons)}"
            )
            lines.append("; Inspect physical carriage/book clearance manually before moving XY.")
        has_book = book_thickness_mm is not None and book_thickness_mm > 1.0
        if not self.preserve_coordinate_reference_on_end and not self.paper_surface.is_raised_surface_active() and not has_book:
            lines.append("M84 ; Disable stepper motors (re-verify coordinate reference next run)")
        else:
            lines.append("; Steppers held / coordinate reference preserved (no heaters, no Z homing during shutdown)")
        return lines

    def with_upgraded_speed_defaults(self) -> "MachineProfile":
        """Upgrade uncustomized legacy defaults (speeds < v2.5, single-file export v2.4) preserving calibration."""
        ver_parts = []
        for part in str(self.profile_version or "0").split("."):
            digits = "".join(ch for ch in part if ch.isdigit())
            ver_parts.append(int(digits) if digits else 0)
        ver_tuple = tuple((ver_parts + [0, 0])[:2])
        if ver_tuple >= (2, 5):
            return self
        updates: dict[str, object] = {"profile_version": "2.5"}
        if ver_tuple < (2, 3):
            if abs(self.writing_speed_mm_min - 1500.0) < 1e-6 and 3600.0 <= self.max_xy_speed_mm_min:
                updates["writing_speed_mm_min"] = 3600.0
            if abs(self.travel_speed_mm_min - 3600.0) < 1e-6 and 9000.0 <= self.max_xy_speed_mm_min:
                updates["travel_speed_mm_min"] = 9000.0
            if abs(self.z_speed_mm_min - 600.0) < 1e-6:
                updates["z_speed_mm_min"] = 1200.0
            if abs(self.max_accel_xy_mm_s2 - 1500.0) < 1e-6:
                updates["max_accel_xy_mm_s2"] = 1800.0
            if abs(self.pause_settling_delay_s - 2.0) < 1e-6:
                updates["pause_settling_delay_s"] = 3.0
        else:
            if abs(self.writing_speed_mm_min - 3000.0) < 1e-6 and 3600.0 <= self.max_xy_speed_mm_min:
                updates["writing_speed_mm_min"] = 3600.0
            if abs(self.travel_speed_mm_min - 7200.0) < 1e-6 and 9000.0 <= self.max_xy_speed_mm_min:
                updates["travel_speed_mm_min"] = 9000.0
        if self.pause_command == "SEPARATE_FILES":
            updates["pause_command"] = "SINGLE_FILE"
        return self.model_copy(update=updates)

    def effective_usable_bounds(self) -> tuple[float, float, float, float]:
        """Compute effective usable printer writing bounds (x0, y0, x1, y1) in bed mm coordinates.

        Combines physical bed limits, configured usable bounds, calibrated XY travel spans,
        and safety margin without ever assuming the full physical plate is reachable.
        """
        raw_x0 = max(0.0, float(self.usable_min_x_mm))
        raw_y0 = max(0.0, float(self.usable_min_y_mm))
        raw_x1 = min(float(self.bed_width_mm), float(self.usable_max_x_mm))
        raw_y1 = min(float(self.bed_depth_mm), float(self.usable_max_y_mm))

        if self.calibrated_travel_x_mm is not None:
            raw_x1 = min(raw_x1, raw_x0 + float(self.calibrated_travel_x_mm))
        if self.calibrated_travel_y_mm is not None:
            raw_y1 = min(raw_y1, raw_y0 + float(self.calibrated_travel_y_mm))

        margin = max(0.0, float(self.safety_margin_mm))
        if raw_x1 - raw_x0 > 2.0 * margin + 10.0:
            x0, x1 = raw_x0 + margin, raw_x1 - margin
        else:
            x0, x1 = raw_x0, raw_x1

        if raw_y1 - raw_y0 > 2.0 * margin + 10.0:
            y0, y1 = raw_y0 + margin, raw_y1 - margin
        else:
            y0, y1 = raw_y0, raw_y1

        return (round(x0, 2), round(y0, 2), round(max(x0 + 1.0, x1), 2), round(max(y0 + 1.0, y1), 2))

    def effective_travel_span(self) -> tuple[float, float]:
        """Return (usable_span_x_mm, usable_span_y_mm) available within calibrated bounds."""
        x0, y0, x1, y1 = self.effective_usable_bounds()
        return (round(max(1.0, x1 - x0), 2), round(max(1.0, y1 - y0), 2))

    def requires_multipass(
        self,
        paper_width_mm: float,
        paper_height_mm: float,
        orientation: Literal["portrait", "landscape"] = "portrait",
    ) -> tuple[bool, int, str]:
        """Determine whether paper/notebook dimensions exceed single-pass Y travel and compute pass count."""
        span_x, span_y = self.effective_travel_span()
        # In landscape G-code mapping, paper_y maps along bed_x and paper_x maps along bed_y
        if orientation == "landscape":
            bed_span_needed_x = float(paper_height_mm)
            bed_span_needed_y = float(paper_width_mm)
        else:
            bed_span_needed_x = float(paper_width_mm)
            bed_span_needed_y = float(paper_height_mm)

        overlap = min(float(self.multipass_overlap_mm), span_y * 0.25)
        step_y = max(25.0, span_y - overlap)
        needs_y = bed_span_needed_y > span_y + 0.2
        pass_count = 1 if not needs_y else max(2, math.ceil((bed_span_needed_y - overlap) / step_y))

        cal_prefix = "Calibrated" if self.is_calibrated else "Uncalibrated nominal"
        if needs_y:
            return (
                True,
                pass_count,
                f"{cal_prefix} Y travel ({span_y:.1f} mm) < sheet Y height ({bed_span_needed_y:.1f} mm). "
                f"Requires {pass_count} Y-axis pass(es) with notebook repositioning.",
            )
        if bed_span_needed_x > span_x + 0.2:
            return (
                False,
                1,
                f"{cal_prefix} X travel ({span_x:.1f} mm) is narrower than sheet X width ({bed_span_needed_x:.1f} mm); "
                "ensure margins keep handwriting inside X limits.",
            )
        return (
            False,
            1,
            f"Fits single pass within {cal_prefix.lower()} travel ({span_x:.1f} × {span_y:.1f} mm).",
        )

    def is_point_within_usable_bounds(self, x_mm: float, y_mm: float) -> bool:
        return (
            self.usable_min_x_mm <= x_mm <= self.usable_max_x_mm
            and self.usable_min_y_mm <= y_mm <= self.usable_max_y_mm
        )

    def is_point_within_effective_bounds(self, x_mm: float, y_mm: float) -> bool:
        ux0, uy0, ux1, uy1 = self.effective_usable_bounds()
        return ux0 - 1e-6 <= x_mm <= ux1 + 1e-6 and uy0 - 1e-6 <= y_mm <= uy1 + 1e-6

    def printable_area_in_page_coords(
        self,
        *,
        paper_width_mm: float,
        paper_height_mm: float,
        orientation: Literal["portrait", "landscape"] = "portrait",
    ) -> tuple[float, float, float, float]:
        """Map the printer's effective usable nozzle bounds into page coordinates (px0, py0, px1, py1)."""
        return printable_area_in_page_coords(
            usable_bounds=self.effective_usable_bounds(),
            paper_width_mm=paper_width_mm,
            paper_height_mm=paper_height_mm,
            origin_x_mm=self.origin_x_mm + self.paper_start_x_mm,
            origin_y_mm=self.origin_y_mm + self.paper_start_y_mm,
            pen_offset_x_mm=self.pen_offset_x_mm,
            pen_offset_y_mm=self.pen_offset_y_mm,
            orientation=orientation,
        )

    def nominal_vs_calibrated_deltas(self) -> dict[str, tuple[float, float, float]]:
        """Return (nominal, current, delta) comparison for pen offsets and primary Z/reference fields."""
        return {
            "offset_x_mm": (
                NOMINAL_PEN_OFFSET_X_MM,
                round(self.pen_offset_x_mm, 3),
                round(self.pen_offset_x_mm - NOMINAL_PEN_OFFSET_X_MM, 3),
            ),
            "offset_y_mm": (
                NOMINAL_PEN_OFFSET_Y_MM,
                round(self.pen_offset_y_mm, 3),
                round(self.pen_offset_y_mm - NOMINAL_PEN_OFFSET_Y_MM, 3),
            ),
            "offset_z_mm": (
                NOMINAL_PEN_OFFSET_Z_MM,
                round(self.pen_offset_z_mm, 3),
                round(self.pen_offset_z_mm - NOMINAL_PEN_OFFSET_Z_MM, 3),
            ),
            "paper_surface_reference_mm": (
                0.0,
                round(self.paper_surface_reference_mm, 3),
                round(self.paper_surface_reference_mm, 3),
            ),
            "notebook_thickness_mm": (
                14.0,
                round(self.paper_surface.notebook_thickness_mm, 3),
                round(self.paper_surface.notebook_thickness_mm - 14.0, 3),
            ),
            "pen_down_z_mm": (
                round(abs(NOMINAL_PEN_OFFSET_Z_MM), 3),
                round(self.effective_z_pen_down(), 3),
                round(self.effective_z_pen_down() - abs(NOMINAL_PEN_OFFSET_Z_MM), 3),
            ),
            "pen_up_z_mm": (
                round(abs(NOMINAL_PEN_OFFSET_Z_MM) + 5.0, 3),
                round(self.effective_z_pen_up(), 3),
                round(self.effective_z_pen_up() - (abs(NOMINAL_PEN_OFFSET_Z_MM) + 5.0), 3),
            ),
        }

    def paper_fits_usable_area(
        self,
        orientation: Literal["portrait", "landscape"] = "portrait",
        *,
        paper_width_mm: float | None = None,
        paper_height_mm: float | None = None,
    ) -> tuple[bool, str]:
        """Check whether required nozzle-carriage travel (after signed pen XY offsets) fits usable area."""
        if paper_width_mm is not None and paper_height_mm is not None:
            eff_w, eff_h = float(paper_width_mm), float(paper_height_mm)
        elif orientation == "landscape":
            eff_w, eff_h = float(self.paper_height_mm), float(self.paper_width_mm)
        else:
            eff_w, eff_h = float(self.paper_width_mm), float(self.paper_height_mm)

        nx0, ny0, nx1, ny1 = paper_footprint_nozzle_bounds(
            paper_width_mm=eff_w,
            paper_height_mm=eff_h,
            origin_x_mm=self.origin_x_mm + self.paper_start_x_mm,
            origin_y_mm=self.origin_y_mm + self.paper_start_y_mm,
            pen_offset_x_mm=self.pen_offset_x_mm,
            pen_offset_y_mm=self.pen_offset_y_mm,
            orientation=orientation,
        )
        ux0, uy0, ux1, uy1 = self.effective_usable_bounds()
        if nx0 < ux0 - 1e-6 or nx1 > ux1 + 1e-6 or ny0 < uy0 - 1e-6 or ny1 > uy1 + 1e-6:
            return (
                False,
                f"Transformed nozzle carriage travel X[{nx0:.1f}, {nx1:.1f}] Y[{ny0:.1f}, {ny1:.1f}] "
                f"(pen offset X={self.pen_offset_x_mm:+.1f}, Y={self.pen_offset_y_mm:+.1f}) exceeds "
                f"effective usable travel X[{ux0:.1f}, {ux1:.1f}] Y[{uy0:.1f}, {uy1:.1f}] "
                f"(Plate: {self.plate_x_mm:.0f}×{self.plate_y_mm:.0f} mm).",
            )
        return (
            True,
            f"Paper fits single pass within effective usable nozzle travel ({ux1 - ux0:.1f} × {uy1 - uy0:.1f} mm).",
        )

    def save_json(self, path: Path) -> Path:
        return atomic_write_text(path, self.model_dump_json(indent=2))

    @classmethod
    def load_json(cls, path: Path) -> "MachineProfile":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.model_validate(raw)
