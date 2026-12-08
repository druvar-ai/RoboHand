"""Machine profile schema and safety validation for 3D printer pen-plotting."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from core.exceptions import MachineConfigError
from core.printer.paper_surface_calibration import PaperSurfaceCalibration
from core.security import atomic_write_text


class MachineProfile(BaseModel):
    """Configurable machine geometry, motion limits, and pen-mount calibration settings.

    Note: Default values represent uncalibrated nominal starting points and MUST be
    measured and verified on the physical printer before running a plotting job.
    """

    name: str = Field(min_length=1, max_length=120)
    model_name: str = "Anycubic Kobra 2 Neo"
    profile_version: str = "2.1"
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
    paper_start_x_mm: float = Field(default=0.0, ge=-100.0, le=500.0)
    paper_start_y_mm: float = Field(default=0.0, ge=-100.0, le=500.0)
    calibrated_travel_x_mm: float | None = Field(default=None, gt=10.0, le=1000.0)
    calibrated_travel_y_mm: float | None = Field(default=None, gt=10.0, le=1000.0)
    safety_margin_mm: float = Field(default=0.0, ge=0.0, le=50.0)

    # Paper corner origin on bed/plate (mm) and paper dimensions (mm)
    origin_x_mm: float = Field(default=15.0, ge=0.0)
    origin_y_mm: float = Field(default=10.0, ge=0.0)
    paper_width_mm: float = Field(default=148.0, gt=10.0, le=600.0)
    paper_height_mm: float = Field(default=200.0, gt=10.0, le=800.0)
    paper_thickness_mm: float = Field(default=0.10, ge=0.0, le=5.0)

    # Pen mount coordinate offsets relative to nozzle reference (mm)
    pen_offset_x_mm: float = Field(default=0.0, ge=-150.0, le=150.0)
    pen_offset_y_mm: float = Field(default=0.0, ge=-150.0, le=150.0)

    # Multi-pass notebook repositioning & safe pause settings
    pause_firmware_verified: bool = False
    pause_command: Literal["SEPARATE_FILES", "M0", "M25"] = "SEPARATE_FILES"
    pause_settling_delay_s: float = Field(default=2.0, ge=0.0, le=30.0)
    multipass_overlap_mm: float = Field(default=6.0, ge=0.0, le=40.0)
    repositioning_offset_y_mm: float = Field(default=0.0, ge=-100.0, le=100.0)
    top_edge_alignment_y_mm: float = Field(default=0.0, ge=-50.0, le=50.0)
    bottom_edge_alignment_y_mm: float = Field(default=0.0, ge=-50.0, le=50.0)

    # Z-axis pen control heights (mm)
    safe_z_mm: float = Field(default=15.0, ge=2.0, le=200.0)
    z_pen_up_mm: float = Field(default=6.0, ge=0.5, le=100.0)
    z_pen_down_mm: float = Field(default=1.5, ge=0.0, le=100.0)
    min_allowed_z_mm: float = Field(default=0.0, ge=-5.0, le=50.0)
    z_offset_adjustment_mm: float = Field(default=0.0, ge=-10.0, le=10.0)
    preserve_coordinate_reference_on_end: bool = True
    paper_surface: PaperSurfaceCalibration = Field(default_factory=PaperSurfaceCalibration)

    # Speeds (mm/min for G-code F parameter) and acceleration limits (mm/s^2)
    writing_speed_mm_min: float = Field(default=1500.0, gt=60.0, le=12000.0)
    travel_speed_mm_min: float = Field(default=3600.0, gt=60.0, le=18000.0)
    z_speed_mm_min: float = Field(default=600.0, gt=30.0, le=3000.0)
    max_xy_speed_mm_min: float = Field(default=9000.0, gt=100.0, le=24000.0)
    max_z_speed_mm_min: float = Field(default=1800.0, gt=60.0, le=6000.0)
    max_accel_xy_mm_s2: float = Field(default=1500.0, gt=50.0, le=10000.0)
    max_accel_z_mm_s2: float = Field(default=200.0, gt=10.0, le=2000.0)

    # Configurable start/end G-code (no heating, no extrusion, no firmware Z-offset writes)
    start_gcode_lines: list[str] = Field(
        default_factory=lambda: [
            "G21 ; Set units to millimeters",
            "G90 ; Absolute positioning",
            "G28 X Y Z ; Home axes (ensure pen mount clears bed clips)",
            "G0 Z15.000 F600 ; Move to safe Z travel height",
        ]
    )
    end_gcode_lines: list[str] = Field(
        default_factory=lambda: [
            "G0 Z15.000 F600 ; Raise pen to safe Z",
            "G0 X0.000 Y200.000 F3000 ; Present paper forward",
            "M84 ; Disable stepper motors",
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
        if self.writing_speed_mm_min > self.max_xy_speed_mm_min:
            raise ValueError("writing_speed_mm_min exceeds max_xy_speed_mm_min")
        if self.travel_speed_mm_min > self.max_xy_speed_mm_min:
            raise ValueError("travel_speed_mm_min exceeds max_xy_speed_mm_min")
        if self.z_speed_mm_min > self.max_z_speed_mm_min:
            raise ValueError("z_speed_mm_min exceeds max_z_speed_mm_min")
        return self

    def effective_z_pen_down(self) -> float:
        """Compute effective pen-down Z coordinate using PaperSurfaceCalibration when active."""
        if self.paper_surface.is_calibrated:
            z_val = self.paper_surface.effective_pen_down_z()
            if z_val < self.min_allowed_z_mm or z_val > self.max_z_mm:
                raise MachineConfigError(
                    f"Calibrated pen-down Z ({z_val:.3f} mm) is outside machine limits [{self.min_allowed_z_mm}, {self.max_z_mm}]."
                )
            return round(z_val, 3)

        z_val = self.z_pen_down_mm + self.paper_thickness_mm + self.z_offset_adjustment_mm
        if z_val < self.min_allowed_z_mm or z_val >= self.z_pen_up_mm:
            raise MachineConfigError(
                f"Computed effective pen-down Z ({z_val:.3f} mm) is unsafe or >= pen-up Z ({self.z_pen_up_mm:.3f} mm)."
            )
        return round(z_val, 3)

    def effective_z_pen_up(self) -> float:
        """Compute effective pen-up clearance Z coordinate."""
        if self.paper_surface.is_calibrated:
            return round(self.paper_surface.effective_pen_up_z(), 3)
        return round(self.z_pen_up_mm, 3)

    def effective_safe_z(self) -> float:
        """Compute effective safe rapid travel Z height clearing paper, notebook, and clips."""
        if self.paper_surface.is_calibrated:
            return round(self.paper_surface.effective_safe_travel_z(), 3)
        return round(max(self.safe_z_mm, self.z_pen_up_mm), 3)

    def startup_sequence_for_job(self, *, decimal_places: int = 3) -> list[str]:
        """Return safe job startup G-code: heaters OFF (0C), bare-bed home only when empty, NO G28 Z with notebook."""
        dp = decimal_places
        z_safe = self.effective_safe_z()
        ps = self.paper_surface
        heaters_off = [
            "M104 S0 ; Ensure nozzle heater OFF (0C)",
            "M140 S0 ; Ensure heated bed OFF (0C)",
        ]
        if ps.is_raised_surface_active() or ps.is_calibrated:
            lines = [
                *heaters_off,
                "G21 ; Set units to millimeters",
                "G90 ; Absolute positioning",
                f"G0 Z{z_safe:.{dp}f} F{self.z_speed_mm_min:.0f} ; Lift to calibrated safe travel Z (NO G28 Z)",
            ]
            if not ps.notebook_installed and not ps.is_raised_surface_active():
                lines.append("G28 X Y Z ; Bare-bed home axes (verified bed clear)")
                lines.append(f"G0 Z{z_safe:.{dp}f} F{self.z_speed_mm_min:.0f} ; Re-establish safe Z clearance")
            elif ps.allow_xy_homing_with_notebook and not ps.xy_homing_obstructed:
                lines.append("G28 X Y ; Safe XY-only home after verified pen-mount & notebook clearance (Z untouched)")
            return lines
        # Ensure heaters remain off even on legacy flat-sheet simulation startup
        filtered_start = [
            ln for ln in self.start_gcode_lines
            if not ln.strip().upper().startswith(("M104", "M140", "M109", "M190"))
        ]
        return [*heaters_off, *filtered_start]

    def end_sequence_for_job(self, *, decimal_places: int = 3) -> list[str]:
        """Return safe shutdown G-code: lift pen to calibrated safe Z, heaters OFF (0C), preserve reference."""
        dp = decimal_places
        z_safe = self.effective_safe_z()
        ux0, _, _, uy1 = self.effective_usable_bounds()
        lines = [
            f"G0 Z{z_safe:.{dp}f} F{self.z_speed_mm_min:.0f} ; Lift pen to calibrated safe travel Z height",
            f"G0 X{ux0:.{dp}f} Y{uy1:.{dp}f} F{min(3000.0, self.travel_speed_mm_min):.0f} ; Move to verified safe present position",
            "M400 ; Wait for buffered moves to complete",
            "M104 S0 ; Keep nozzle heater OFF (0C)",
            "M140 S0 ; Keep bed heater OFF (0C)",
        ]
        if not self.preserve_coordinate_reference_on_end and not self.paper_surface.is_raised_surface_active():
            lines.append("M84 ; Disable stepper motors (re-verify coordinate reference next run)")
        else:
            lines.append("; Steppers held / coordinate reference preserved (no G28 Z during shutdown)")
        return lines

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

    def paper_fits_usable_area(self) -> tuple[bool, str]:
        """Check whether the configured paper + origin + pen offset fits in usable area."""
        min_x = self.origin_x_mm + self.paper_start_x_mm + self.pen_offset_x_mm
        max_x = min_x + self.paper_width_mm
        min_y = self.origin_y_mm + self.paper_start_y_mm + self.pen_offset_y_mm
        max_y = min_y + self.paper_height_mm
        ux0, uy0, ux1, uy1 = self.effective_usable_bounds()
        if min_x < ux0 or max_x > ux1 or min_y < uy0 or max_y > uy1:
            return (
                False,
                f"Paper footprint X[{min_x:.1f}, {max_x:.1f}] Y[{min_y:.1f}, {max_y:.1f}] exceeds "
                f"effective usable area X[{ux0:.1f}, {ux1:.1f}] Y[{uy0:.1f}, {uy1:.1f}] "
                f"(Plate: {self.plate_x_mm:.0f}×{self.plate_y_mm:.0f} mm).",
            )
        return (True, f"Paper fits inside single-pass effective usable area ({ux1 - ux0:.1f} × {uy1 - uy0:.1f} mm).")

    def save_json(self, path: Path) -> Path:
        return atomic_write_text(path, self.model_dump_json(indent=2))

    @classmethod
    def load_json(cls, path: Path) -> "MachineProfile":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.model_validate(raw)
