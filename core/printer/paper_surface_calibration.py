"""Pen, nozzle, and paper-surface Z calibration, 10 mm nozzle clearance, and collision envelope engine."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, model_validator

from core.exceptions import MachineConfigError
from core.geometry.transforms import (
    DEFAULT_REQUIRED_NOZZLE_CLEARANCE_MM,
    NOMINAL_PEN_OFFSET_Z_MM,
    nozzle_to_pen_tip_xy,
)

if TYPE_CHECKING:
    from core.gcode.models import ValidationReport
    from core.printer.machine_profile import MachineProfile


CalibrationStatusLabel = Literal[
    "Not calibrated",
    "Calibration required",
    "Ready for simulation",
    "Ready for G-code export",
    "Ready for hardware preflight",
    "Hardware execution blocked",
]


@dataclass(frozen=True)
class PreflightCheckItem:
    """Single mandatory hardware preflight checklist entry."""

    key: str
    label: str
    passed: bool
    detail: str
    mandatory: bool = True


class RaisedObstacle(BaseModel):
    """Physical raised obstacle on bed/notebook (clips, spiral spine, clamps) in bed mm coordinates."""

    name: str = "Obstacle"
    x0_mm: float
    y0_mm: float
    x1_mm: float
    y1_mm: float
    top_z_mm: float = Field(ge=0.0, le=250.0)


class PenNozzleCalibration(BaseModel):
    """Single authoritative Pen, Nozzle, and Paper-Surface calibration for Anycubic Kobra 2 Neo (+Z up).

    Coordinate convention on Anycubic Kobra 2 Neo:
    - Shared carriage Z moves both nozzle and pen mount together (+Z moves upward away from bed).
    - Pen tip sits lower than the nozzle tip by `nozzle_to_pen_z_offset_mm` (~10.0 mm default target).
    - When pen touches paper (`Z_carriage = pen_contact_z`), the nozzle sits at
      `Z_nozzle = Z_carriage`, giving nozzle-to-paper clearance = `Z_carriage - measured_paper_surface_z_mm`.
    - `to_machine_z(paper_relative_z)` converts paper-relative coordinates (0.0 = calibrated pen contact)
      authoritatively into shared carriage machine Z coordinates while enforcing 10 mm nozzle clearance.
    """

    surface_mode: Literal["flat_sheet", "raised_notebook"] = "flat_sheet"
    notebook_installed: bool = False
    notebook_preset_name: str = "Custom"

    # Heater safety requirements (ALWAYS 0°C for pen plotting)
    target_nozzle_temp_c: int = Field(default=0, ge=0, le=0)
    target_bed_temp_c: int = Field(default=0, ge=0, le=0)

    # Reference & calibration method ("manual" is primary; "bare_bed_assisted" is optional legacy path)
    calibration_method: Literal["manual", "bare_bed_assisted"] = "manual"
    paper_surface_reference_mm: float = Field(default=0.0, ge=-5.0, le=150.0)
    bare_bed_z_reference_mm: float = Field(default=0.0, ge=-5.0, le=50.0)
    bare_bed_reference_valid: bool = False
    coordinate_reference_lost: bool = False
    reference_lost_reason: str = ""

    # Variable stack thickness components (mm) — configurable per project/notebook
    notebook_thickness_mm: float = Field(default=14.0, ge=0.0, le=80.0)
    plate_thickness_mm: float = Field(default=0.0, ge=0.0, le=40.0)
    spacer_thickness_mm: float = Field(default=0.0, ge=0.0, le=40.0)
    additional_mounting_height_mm: float = Field(default=0.0, ge=0.0, le=40.0)

    # Measured physical surface & Pen/Nozzle carriage offsets (mm)
    measured_paper_surface_z_mm: float = Field(default=0.0, ge=-2.0, le=150.0)
    nozzle_to_pen_z_offset_mm: float = Field(default=10.0, ge=0.0, le=60.0)
    min_nozzle_clearance_mm: float = Field(default=10.0, ge=0.0, le=50.0)
    enforce_nozzle_clearance: bool = True

    pen_mount_z_offset_mm: float = Field(default=0.0, ge=-50.0, le=50.0)
    pen_tip_offset_mm: float = Field(default=0.0, ge=-50.0, le=50.0)
    pen_mount_type: Literal["spring_loaded", "rigid"] = "spring_loaded"
    max_pen_compression_mm: float = Field(default=1.5, ge=0.0, le=5.0)
    pen_down_contact_offset_mm: float = Field(default=0.0, ge=-3.0, le=5.0)

    # Horizontal & mount collision envelopes (mm)
    nozzle_envelope_radius_mm: float = Field(default=12.0, ge=2.0, le=60.0)
    pen_mount_envelope_radius_mm: float = Field(default=14.0, ge=2.0, le=60.0)
    mount_lowest_body_below_nozzle_mm: float = Field(default=2.0, ge=-20.0, le=40.0)
    raised_obstacles: list[RaisedObstacle] = Field(default_factory=list)

    # Calibrated shared-carriage machine Z coordinates (mm)
    pen_contact_z_mm: float = Field(default=1.5, ge=0.0, le=200.0)
    pen_up_clearance_mm: float = Field(default=5.0, ge=1.0, le=80.0)
    pen_up_z_mm: float = Field(default=6.0, ge=0.5, le=220.0)
    safe_travel_clearance_mm: float = Field(default=12.0, ge=2.0, le=120.0)
    safe_travel_z_mm: float = Field(default=15.0, ge=2.0, le=240.0)

    # Homing path restrictions while notebook / mount are installed
    allow_xy_homing_with_notebook: bool = False
    xy_homing_obstructed: bool = False

    # Saved calibration provenance
    calibrated_stack_total_mm: float = Field(default=0.0, ge=0.0, le=150.0)
    is_calibrated: bool = False
    calibration_confirmed: bool = False
    calibrated_at: str | None = None
    machine_profile_version: str = "2.1"
    notes: str = ""

    @model_validator(mode="after")
    def _check_internal_consistency(self) -> "PenNozzleCalibration":
        if self.pen_mount_type == "rigid" and self.pen_down_contact_offset_mm < -0.25:
            raise ValueError(
                "Rigid pen mount cannot plunge > 0.25 mm below calibrated contact surface."
            )
        if self.pen_up_z_mm <= self.pen_contact_z_mm:
            raise ValueError("pen_up_z_mm must be strictly greater than pen_contact_z_mm")
        if self.safe_travel_z_mm < self.pen_up_z_mm:
            raise ValueError("safe_travel_z_mm must be >= pen_up_z_mm")
        return self

    def estimated_stack_height_mm(self) -> float:
        """Sum configured plate + spacer + extra mount + notebook thickness (estimate until measured)."""
        nb = (
            self.notebook_thickness_mm
            if (self.notebook_installed or self.surface_mode == "raised_notebook")
            else 0.0
        )
        return round(
            self.plate_thickness_mm
            + self.spacer_thickness_mm
            + self.additional_mounting_height_mm
            + nb,
            3,
        )

    def is_raised_surface_active(self) -> bool:
        """True whenever a raised notebook, thick plate/spacer stack, or raised mode is active."""
        if self.notebook_installed or self.surface_mode == "raised_notebook":
            return True
        if (self.plate_thickness_mm + self.spacer_thickness_mm + self.additional_mounting_height_mm) > 1.0:
            return True
        if self.measured_paper_surface_z_mm > 1.0:
            return True
        return False

    def book_thickness_delta_mm(self) -> float:
        """Height offset (mm) between current book/stack thickness and the stack measured during one-time calibration."""
        if not self.is_calibrated:
            return 0.0
        # When flat-sheet calibrated with calibrated_stack_total_mm == 0, compare against measured_paper_surface_z_mm
        if self.calibrated_stack_total_mm <= 0.0 and not self.notebook_installed and self.surface_mode == "flat_sheet":
            return 0.0
        return round(self.estimated_stack_height_mm() - self.calibrated_stack_total_mm, 3)

    def effective_surface_z_mm(self) -> float:
        """Current writing surface height relative to bare-bed reference, adjusted for current book thickness."""
        if self.is_calibrated:
            return round(max(0.0, self.measured_paper_surface_z_mm + self.book_thickness_delta_mm()), 3)
        return round(self.estimated_stack_height_mm(), 3)

    def effective_pen_extension_below_nozzle_mm(self) -> float:
        """Vertical distance the pen tip protrudes below the nozzle tip."""
        return round(max(0.0, self.nozzle_to_pen_z_offset_mm + self.pen_tip_offset_mm + self.pen_mount_z_offset_mm), 3)

    def effective_pen_down_z(self) -> float:
        """Calibrated carriage machine Z coordinate for pen-down writing contact (dynamically adjusted for book thickness)."""
        return round(self.pen_contact_z_mm + self.pen_down_contact_offset_mm + self.book_thickness_delta_mm(), 3)

    def effective_pen_up_z(self) -> float:
        """Calibrated carriage machine Z coordinate for pen-up travel clearing paper surface."""
        delta = self.book_thickness_delta_mm()
        derived = round(self.effective_pen_down_z() + self.pen_up_clearance_mm, 3)
        return round(max(self.pen_up_z_mm + delta, derived), 3)

    def effective_safe_travel_z(self) -> float:
        """Calibrated carriage machine Z coordinate for high safe travel clearing notebook and clips."""
        delta = self.book_thickness_delta_mm()
        derived = round(self.effective_pen_down_z() + self.safe_travel_clearance_mm, 3)
        return round(max(self.safe_travel_z_mm + delta, self.effective_pen_up_z(), derived), 3)

    def nozzle_z_at_carriage(self, carriage_z_mm: float) -> float:
        """Return physical nozzle tip Z above bare bed for a given carriage Z command."""
        return round(float(carriage_z_mm) - self.bare_bed_z_reference_mm, 3)

    def pen_tip_z_at_carriage(self, carriage_z_mm: float) -> float:
        """Return physical pen tip Z above bare bed for a given carriage Z command."""
        return round(self.nozzle_z_at_carriage(carriage_z_mm) - self.effective_pen_extension_below_nozzle_mm(), 3)

    def nozzle_clearance_over_paper_at_pen_down_mm(self) -> float:
        """Vertical clearance (mm) between nozzle tip and paper surface while pen touches paper."""
        if not self.is_calibrated:
            return round(self.effective_pen_extension_below_nozzle_mm() + self.pen_down_contact_offset_mm, 3)
        nozzle_height = self.nozzle_z_at_carriage(self.effective_pen_down_z())
        return round(nozzle_height - self.effective_surface_z_mm(), 3)

    def mount_clearance_over_paper_at_pen_down_mm(self) -> float:
        """Vertical clearance (mm) between lowest pen-mount body and paper surface during writing."""
        return round(self.nozzle_clearance_over_paper_at_pen_down_mm() - self.mount_lowest_body_below_nozzle_mm, 3)

    def min_safe_contact_z(self) -> float:
        """Lowest permitted carriage Z before crashing pen mount/nozzle or forcing rigid pen into paper."""
        allowance = 0.25 if self.pen_mount_type == "rigid" else self.max_pen_compression_mm
        surf_z = self.effective_surface_z_mm()
        nozzle_floor = self.bare_bed_z_reference_mm + surf_z + (
            self.min_nozzle_clearance_mm if (self.is_calibrated and self.enforce_nozzle_clearance) else 0.0
        )
        if self.is_calibrated:
            pen_floor = self.pen_contact_z_mm + self.book_thickness_delta_mm() - allowance
            return round(max(self.bare_bed_z_reference_mm, pen_floor, nozzle_floor - 0.05), 3)
        est_surface = self.bare_bed_z_reference_mm + self.estimated_stack_height_mm()
        return round(max(self.bare_bed_z_reference_mm, est_surface + self.effective_pen_extension_below_nozzle_mm() - allowance), 3)

    def min_required_pen_up_z(self) -> float:
        """Lowest acceptable carriage Z for pen-up travel moves."""
        if self.is_calibrated:
            return round(self.pen_contact_z_mm + self.book_thickness_delta_mm() + min(2.0, self.pen_up_clearance_mm * 0.5), 3)
        est_surface = self.bare_bed_z_reference_mm + self.estimated_stack_height_mm() + self.effective_pen_extension_below_nozzle_mm()
        return round(est_surface + 2.0, 3)

    def min_required_safe_travel_z(self) -> float:
        """Lowest acceptable carriage Z for startup/shutdown/repositioning clearance."""
        if self.is_calibrated:
            return round(self.effective_pen_up_z(), 3)
        return round(self.min_required_pen_up_z() + 4.0, 3)

    def check_tool_collision_envelope(
        self,
        carriage_x_mm: float,
        carriage_y_mm: float,
        carriage_z_mm: float,
        *,
        pen_offset_x_mm: float = 0.0,
        pen_offset_y_mm: float = 0.0,
        pen_offset_z_mm: float | None = None,
        bed_width_mm: float = 220.0,
        bed_depth_mm: float = 220.0,
    ) -> tuple[bool, str]:
        """Verify nozzle-carriage and pen-tip XY+Z collision envelope against bed limits and raised obstacles."""
        if not (0.0 <= carriage_x_mm <= bed_width_mm and 0.0 <= carriage_y_mm <= bed_depth_mm):
            return (
                False,
                f"Carriage/Nozzle XY ({carriage_x_mm:.2f}, {carriage_y_mm:.2f}) leaves printer bed "
                f"[0..{bed_width_mm:.0f}, 0..{bed_depth_mm:.0f}].",
            )
        # Signed convention: pen_tip = nozzle_carriage + offset
        pen_xy = nozzle_to_pen_tip_xy(
            carriage_x_mm,
            carriage_y_mm,
            offset_x_mm=pen_offset_x_mm,
            offset_y_mm=pen_offset_y_mm,
        )
        pen_x_mm = pen_xy.x
        pen_y_mm = pen_xy.y
        nozzle_x = carriage_x_mm
        nozzle_y = carriage_y_mm

        nozzle_z = self.nozzle_z_at_carriage(carriage_z_mm)
        if pen_offset_z_mm is not None:
            pen_z = round(nozzle_z + float(pen_offset_z_mm), 3)
        else:
            pen_z = self.pen_tip_z_at_carriage(carriage_z_mm)

        if pen_offset_z_mm is not None and pen_offset_z_mm > 0.0:
            return (
                False,
                f"Unsafe Z offset ({pen_offset_z_mm:+.2f} mm): nozzle would extend BELOW pen tip and collide with notebook.",
            )

        if self.is_calibrated and self.is_raised_surface_active() and self.enforce_nozzle_clearance:
            clr = nozzle_z - self.effective_surface_z_mm()
            if clr < self.min_nozzle_clearance_mm - 0.05:
                return (
                    False,
                    f"Nozzle clearance over paper ({clr:.2f} mm) is below required {self.min_nozzle_clearance_mm:.1f} mm.",
                )

        mount_z = nozzle_z - self.mount_lowest_body_below_nozzle_mm
        for obs in self.raised_obstacles:
            # Check nozzle/mount shroud collision envelope over raised obstacles
            if (
                nozzle_x + self.nozzle_envelope_radius_mm >= obs.x0_mm
                and nozzle_x - self.nozzle_envelope_radius_mm <= obs.x1_mm
                and nozzle_y + self.nozzle_envelope_radius_mm >= obs.y0_mm
                and nozzle_y - self.nozzle_envelope_radius_mm <= obs.y1_mm
                and min(nozzle_z, mount_z) <= obs.top_z_mm
            ):
                return (
                    False,
                    f"Nozzle/mount envelope at ({nozzle_x:.1f}, {nozzle_y:.1f}, Z={nozzle_z:.1f}) collides with '{obs.name}' (top Z={obs.top_z_mm:.1f} mm).",
                )
            # Check pen holder collision against raised obstacles
            if (
                pen_x_mm + self.pen_mount_envelope_radius_mm >= obs.x0_mm
                and pen_x_mm - self.pen_mount_envelope_radius_mm <= obs.x1_mm
                and pen_y_mm + self.pen_mount_envelope_radius_mm >= obs.y0_mm
                and pen_y_mm - self.pen_mount_envelope_radius_mm <= obs.y1_mm
                and pen_z <= obs.top_z_mm
            ):
                return (
                    False,
                    f"Pen assembly at ({pen_x_mm:.1f}, {pen_y_mm:.1f}, tip Z={pen_z:.1f}) collides with '{obs.name}' (top Z={obs.top_z_mm:.1f} mm).",
                )
        return (True, "")

    def to_machine_z(
        self,
        paper_relative_z_mm: float,
        *,
        max_z_mm: float = 250.0,
        min_z_mm: float = 0.0,
    ) -> float:
        """Authoritative conversion from paper-relative Z (+ up from paper contact) to machine carriage Z."""
        if not math.isfinite(paper_relative_z_mm):
            raise MachineConfigError(f"Non-finite paper-relative Z: {paper_relative_z_mm}")
        if self.is_raised_surface_active() or self.is_calibrated:
            ok, errs = self.validate_calibration_state(max_z_mm=max_z_mm, min_z_mm=min_z_mm)
            if not ok:
                raise MachineConfigError("; ".join(errs))

        machine_z = round(self.effective_pen_down_z() + float(paper_relative_z_mm), 3)
        if machine_z < min_z_mm or machine_z > max_z_mm:
            raise MachineConfigError(
                f"Converted machine Z ({machine_z:.3f} mm) outside machine limits [{min_z_mm:.2f}, {max_z_mm:.2f}]."
            )
        if (self.is_raised_surface_active() or self.is_calibrated) and machine_z < self.min_safe_contact_z() - 1e-6:
            raise MachineConfigError(
                f"Converted machine Z ({machine_z:.3f} mm) penetrates below safe paper/nozzle contact floor "
                f"({self.min_safe_contact_z():.3f} mm)."
            )
        return machine_z

    def invalidate_coordinate_reference(self, reason: str = "Coordinate reference lost or hardware reset.") -> None:
        """Invalidate bare-bed reference and require safe recalibration recovery before writing."""
        self.bare_bed_reference_valid = False
        self.coordinate_reference_lost = True
        self.reference_lost_reason = reason
        self.is_calibrated = False
        self.calibration_confirmed = False

    def save_manual_calibration(
        self,
        *,
        paper_surface_reference_mm: float,
        notebook_thickness_mm: float,
        pen_offset_z_mm: float = NOMINAL_PEN_OFFSET_Z_MM,
        pen_contact_z_mm: float,
        pen_up_z_mm: float,
        safe_travel_z_mm: float,
        plate_thickness_mm: float = 0.0,
        spacer_thickness_mm: float = 0.0,
        additional_mounting_height_mm: float = 0.0,
        notebook_installed: bool = True,
        min_nozzle_clearance_mm: float = DEFAULT_REQUIRED_NOZZLE_CLEARANCE_MM,
        enforce_nozzle_clearance: bool = True,
        pen_mount_type: Literal["spring_loaded", "rigid"] = "spring_loaded",
        notebook_preset_name: str = "Custom",
        notes: str = "",
    ) -> "PenNozzleCalibration":
        """Validate and save user-verified manual calibration without requiring inductive auto-probing."""
        for label, val in (
            ("paper_surface_reference_mm", paper_surface_reference_mm),
            ("notebook_thickness_mm", notebook_thickness_mm),
            ("pen_offset_z_mm", pen_offset_z_mm),
            ("pen_contact_z_mm", pen_contact_z_mm),
            ("pen_up_z_mm", pen_up_z_mm),
            ("safe_travel_z_mm", safe_travel_z_mm),
        ):
            if not math.isfinite(val):
                raise MachineConfigError(f"Non-finite calibration value for '{label}'.")

        if pen_offset_z_mm >= 0.0:
            raise MachineConfigError(
                f"Unsafe Pen Z Offset ({pen_offset_z_mm:+.2f} mm): pen tip must extend BELOW nozzle tip "
                "(negative offset, e.g. -10.0 mm) so nozzle clears paper."
            )
        nozzle_to_pen_sep = abs(float(pen_offset_z_mm))
        if enforce_nozzle_clearance and nozzle_to_pen_sep < min_nozzle_clearance_mm - 0.05:
            raise MachineConfigError(
                f"Nozzle-to-pen Z separation ({nozzle_to_pen_sep:.2f} mm from offset_z={pen_offset_z_mm:+.2f}) "
                f"is below required nozzle clearance ({min_nozzle_clearance_mm:.1f} mm)."
            )

        stack_total = round(
            plate_thickness_mm
            + spacer_thickness_mm
            + additional_mounting_height_mm
            + (notebook_thickness_mm if notebook_installed else 0.0),
            3,
        )
        eff_surface_z = round(float(paper_surface_reference_mm) + stack_total, 3)
        # Validate pen-down contact leaves >= min_nozzle_clearance above total surface height
        actual_nozzle_clr = float(pen_contact_z_mm) - eff_surface_z
        if enforce_nozzle_clearance and actual_nozzle_clr < min_nozzle_clearance_mm - 0.05:
            raise MachineConfigError(
                f"Manual Pen-Down Z ({pen_contact_z_mm:.2f} mm) leaves only {actual_nozzle_clr:.2f} mm "
                f"nozzle clearance above paper surface ({eff_surface_z:.2f} mm); minimum {min_nozzle_clearance_mm:.1f} mm required."
            )
        if pen_up_z_mm < pen_contact_z_mm + 2.0:
            raise MachineConfigError(
                f"Pen-Up Z ({pen_up_z_mm:.2f} mm) must clear Pen-Down Z ({pen_contact_z_mm:.2f} mm) by >= 2.0 mm."
            )
        if safe_travel_z_mm < pen_up_z_mm:
            raise MachineConfigError(
                f"Safe travel Z ({safe_travel_z_mm:.2f} mm) must be >= Pen-Up Z ({pen_up_z_mm:.2f} mm)."
            )

        return self.model_copy(
            update={
                "calibration_method": "manual",
                "surface_mode": "raised_notebook" if (notebook_installed or stack_total > 1.0) else "flat_sheet",
                "notebook_installed": notebook_installed,
                "notebook_preset_name": notebook_preset_name,
                "target_nozzle_temp_c": 0,
                "target_bed_temp_c": 0,
                "paper_surface_reference_mm": float(paper_surface_reference_mm),
                "bare_bed_z_reference_mm": float(paper_surface_reference_mm),
                "bare_bed_reference_valid": True,
                "coordinate_reference_lost": False,
                "reference_lost_reason": "",
                "plate_thickness_mm": float(plate_thickness_mm),
                "spacer_thickness_mm": float(spacer_thickness_mm),
                "additional_mounting_height_mm": float(additional_mounting_height_mm),
                "notebook_thickness_mm": float(notebook_thickness_mm),
                # measured_paper_surface_z_mm stores height above bare_bed_z_reference_mm so clearance = (Z - ref) - measured
                "measured_paper_surface_z_mm": stack_total,
                "nozzle_to_pen_z_offset_mm": round(nozzle_to_pen_sep, 3),
                "min_nozzle_clearance_mm": float(min_nozzle_clearance_mm),
                "enforce_nozzle_clearance": enforce_nozzle_clearance,
                "pen_tip_offset_mm": 0.0,
                "pen_mount_z_offset_mm": 0.0,
                "pen_mount_type": pen_mount_type,
                "pen_down_contact_offset_mm": 0.0,
                "pen_contact_z_mm": round(float(pen_contact_z_mm), 3),
                "pen_up_clearance_mm": round(float(pen_up_z_mm) - float(pen_contact_z_mm), 3),
                "pen_up_z_mm": round(float(pen_up_z_mm), 3),
                "safe_travel_clearance_mm": round(float(safe_travel_z_mm) - float(pen_contact_z_mm), 3),
                "safe_travel_z_mm": round(float(safe_travel_z_mm), 3),
                "calibrated_stack_total_mm": stack_total,
                "is_calibrated": True,
                "calibration_confirmed": True,
                "calibrated_at": datetime.now(timezone.utc).isoformat(),
                "machine_profile_version": "2.2",
                "notes": notes,
            }
        )

    def save_verified_calibration(
        self,
        *,
        bare_bed_z_reference_mm: float,
        plate_thickness_mm: float,
        spacer_thickness_mm: float,
        additional_mounting_height_mm: float,
        notebook_thickness_mm: float,
        notebook_installed: bool,
        measured_paper_surface_z_mm: float,
        nozzle_to_pen_z_offset_mm: float = 10.0,
        pen_tip_offset_mm: float = 0.0,
        pen_mount_z_offset_mm: float = 0.0,
        pen_contact_z_mm: float,
        pen_down_contact_offset_mm: float,
        pen_up_z_mm: float,
        safe_travel_z_mm: float,
        min_nozzle_clearance_mm: float = 10.0,
        enforce_nozzle_clearance: bool = True,
        pen_mount_type: Literal["spring_loaded", "rigid"] = "spring_loaded",
        allow_xy_homing_with_notebook: bool = False,
        notebook_preset_name: str = "Custom",
        notes: str = "",
    ) -> "PenNozzleCalibration":
        """Create a validated, timestamped Pen & Nozzle calibration snapshot."""
        if not self.bare_bed_reference_valid or self.coordinate_reference_lost:
            raise MachineConfigError(
                "Bare-bed Z reference must be established with the notebook removed before saving calibration."
            )
        max_comp = 0.25 if pen_mount_type == "rigid" else self.max_pen_compression_mm
        if pen_down_contact_offset_mm < -max_comp:
            raise MachineConfigError(
                f"Pen-down offset ({pen_down_contact_offset_mm:.2f} mm) exceeds safe mount limit (-{max_comp:.2f} mm)."
            )

        eff_down = pen_contact_z_mm + pen_down_contact_offset_mm
        actual_nozzle_clr = (eff_down - bare_bed_z_reference_mm) - measured_paper_surface_z_mm
        if enforce_nozzle_clearance and actual_nozzle_clr < min_nozzle_clearance_mm - 0.05:
            raise MachineConfigError(
                f"Nozzle-to-paper clearance at pen contact ({actual_nozzle_clr:.2f} mm) is below required "
                f"{min_nozzle_clearance_mm:.1f} mm. Adjust pen extension below nozzle before saving."
            )

        clearance_up = pen_up_z_mm - eff_down
        clearance_safe = safe_travel_z_mm - eff_down
        if clearance_up < 2.0:
            raise MachineConfigError(
                f"Pen-Up Z ({pen_up_z_mm:.2f} mm) must clear Pen-Down contact ({eff_down:.2f} mm) by at least 2.0 mm."
            )
        if safe_travel_z_mm < pen_up_z_mm:
            raise MachineConfigError("Safe travel Z must be >= Pen-Up Z.")

        stack_total = round(
            plate_thickness_mm
            + spacer_thickness_mm
            + additional_mounting_height_mm
            + (notebook_thickness_mm if notebook_installed else 0.0),
            3,
        )
        return self.model_copy(
            update={
                "surface_mode": "raised_notebook" if (notebook_installed or stack_total > 1.0) else "flat_sheet",
                "notebook_installed": notebook_installed,
                "notebook_preset_name": notebook_preset_name,
                "target_nozzle_temp_c": 0,
                "target_bed_temp_c": 0,
                "bare_bed_z_reference_mm": bare_bed_z_reference_mm,
                "bare_bed_reference_valid": True,
                "coordinate_reference_lost": False,
                "reference_lost_reason": "",
                "plate_thickness_mm": plate_thickness_mm,
                "spacer_thickness_mm": spacer_thickness_mm,
                "additional_mounting_height_mm": additional_mounting_height_mm,
                "notebook_thickness_mm": notebook_thickness_mm,
                "measured_paper_surface_z_mm": measured_paper_surface_z_mm,
                "nozzle_to_pen_z_offset_mm": nozzle_to_pen_z_offset_mm,
                "min_nozzle_clearance_mm": min_nozzle_clearance_mm,
                "enforce_nozzle_clearance": enforce_nozzle_clearance,
                "pen_tip_offset_mm": pen_tip_offset_mm,
                "pen_mount_z_offset_mm": pen_mount_z_offset_mm,
                "pen_mount_type": pen_mount_type,
                "pen_down_contact_offset_mm": pen_down_contact_offset_mm,
                "pen_contact_z_mm": pen_contact_z_mm,
                "pen_up_clearance_mm": round(clearance_up, 3),
                "pen_up_z_mm": pen_up_z_mm,
                "safe_travel_clearance_mm": round(clearance_safe, 3),
                "safe_travel_z_mm": safe_travel_z_mm,
                "allow_xy_homing_with_notebook": allow_xy_homing_with_notebook,
                "calibrated_stack_total_mm": stack_total,
                "is_calibrated": True,
                "calibration_confirmed": True,
                "calibrated_at": datetime.now(timezone.utc).isoformat(),
                "machine_profile_version": "2.1",
                "notes": notes,
            }
        )

    def validate_calibration_state(
        self,
        *,
        max_z_mm: float = 250.0,
        min_z_mm: float = 0.0,
    ) -> tuple[bool, list[str]]:
        """Validate paper surface calibration, coordinate integrity, heater=0°C, and 10mm nozzle clearance."""
        errors: list[str] = []
        if self.target_nozzle_temp_c != 0 or self.target_bed_temp_c != 0:
            errors.append("Heater targets MUST remain 0°C (nozzle and bed OFF) for pen plotting.")
        if self.coordinate_reference_lost or (
            self.calibration_method == "bare_bed_assisted"
            and (self.is_raised_surface_active() or self.is_calibrated)
            and not self.bare_bed_reference_valid
        ):
            errors.append(
                self.reference_lost_reason
                or "Machine coordinate reference is invalid or lost. Re-verify manual calibration before running."
            )
        if not self.is_calibrated or not self.calibration_confirmed:
            errors.append("Manual Pen and Nozzle calibration is missing or unconfirmed.")

        eff_down = self.effective_pen_down_z()
        eff_up = self.effective_pen_up_z()
        eff_safe = self.effective_safe_travel_z()

        if eff_down < min_z_mm or eff_safe > max_z_mm:
            errors.append(
                f"Calibrated Z range [{eff_down:.2f}, {eff_safe:.2f}] falls outside firmware limits [{min_z_mm:.2f}, {max_z_mm:.2f}]."
            )

        if self.is_calibrated and self.enforce_nozzle_clearance:
            clr = self.nozzle_clearance_over_paper_at_pen_down_mm()
            if clr < self.min_nozzle_clearance_mm - 0.05:
                errors.append(
                    f"Nozzle-to-paper clearance ({clr:.2f} mm) is below mandatory minimum "
                    f"{self.min_nozzle_clearance_mm:.1f} mm. Nozzle could collide with notebook."
                )

        if self.is_calibrated and self.is_raised_surface_active():
            expected_min = self.effective_surface_z_mm() - (
                0.25 if self.pen_mount_type == "rigid" else self.max_pen_compression_mm
            )
            if eff_down < expected_min - 0.1:
                errors.append(
                    f"Pen-down Z ({eff_down:.2f} mm) falls below safe paper surface limit ({expected_min:.2f} mm)."
                )
        if eff_up < eff_down + 2.0:
            errors.append(
                f"Pen-up Z ({eff_up:.2f} mm) does not clear pen-down Z ({eff_down:.2f} mm) by >= 2.0 mm."
            )
        if eff_safe < eff_up:
            errors.append(f"Safe travel Z ({eff_safe:.2f} mm) must be >= Pen-up Z ({eff_up:.2f} mm).")

        return len(errors) == 0, errors

    def status_summary(
        self, *, gcode_valid: bool | None = None, gcode_outdated: bool = False
    ) -> tuple[CalibrationStatusLabel, str]:
        """Return unambiguous UI safety status label and detailed reason."""
        if self.coordinate_reference_lost:
            return (
                "Hardware execution blocked",
                self.reference_lost_reason or "Machine coordinate reference was lost. Re-home bare bed and recalibrate.",
            )
        if self.is_raised_surface_active():
            ok, errs = self.validate_calibration_state()
            if not ok:
                if self.is_calibrated:
                    return ("Hardware execution blocked", "; ".join(errs))
                return ("Calibration required", "; ".join(errs))
            if gcode_valid is True and not gcode_outdated:
                return ("Ready for G-code export", "Paper surface, nozzle clearance (>=10 mm), and G-code safety verified.")
            return ("Ready for hardware preflight", "Pen/Nozzle & Paper Surface calibrated; generate & validate G-code for export.")

        if not self.is_calibrated:
            if gcode_valid is True and not gcode_outdated:
                return ("Ready for simulation", "Flat-sheet profile ready for software simulation (uncalibrated for hardware).")
            return ("Not calibrated", "Uncalibrated template. Run Pen & Nozzle Calibration before physical execution.")

        ok, errs = self.validate_calibration_state()
        if not ok:
            return ("Hardware execution blocked", "; ".join(errs))
        if gcode_valid is True and not gcode_outdated:
            return ("Ready for G-code export", "Calibration, 10 mm nozzle clearance, and Z safety verified.")
        return ("Ready for hardware preflight", "Calibration verified; generate & validate G-code before export.")


# Backward-compatible class alias
PaperSurfaceCalibration = PenNozzleCalibration


def build_preflight_checklist(
    machine: "MachineProfile | None",
    *,
    validation_report: "ValidationReport | None" = None,
    gcode_outdated: bool = False,
) -> list[PreflightCheckItem]:
    """Build complete mandatory hardware preflight checklist prior to G-code export or running."""
    if machine is None:
        return [
            PreflightCheckItem("printer", "Correct printer selected", False, "No MachineProfile loaded.")
        ]

    ps = machine.paper_surface
    raised = ps.is_raised_surface_active()
    cal_ok, cal_errs = ps.validate_calibration_state(max_z_mm=machine.max_z_mm, min_z_mm=machine.min_allowed_z_mm)
    nozzle_clr = ps.nozzle_clearance_over_paper_at_pen_down_mm()
    nozzle_ok = bool(ps.is_calibrated and (not ps.enforce_nozzle_clearance or nozzle_clr >= ps.min_nozzle_clearance_mm - 0.05))
    z_ok = bool(validation_report is not None and validation_report.is_valid and not gcode_outdated)
    z_err_detail = (
        "Validation passed and up to date."
        if z_ok
        else ("G-code outdated after edit." if gcode_outdated else "G-code safety validation not passed.")
    )

    from core.printer.homing_safety import evaluate_homing_safety

    h_assess = evaluate_homing_safety(machine)
    items = [
        PreflightCheckItem(
            "printer",
            "Correct printer selected",
            bool(machine.model_name.strip()),
            f"{machine.model_name} ({machine.name})",
        ),
        PreflightCheckItem(
            "heaters_off",
            "Heaters uncommanded (0°C ambient)",
            bool(ps.target_nozzle_temp_c == 0 and ps.target_bed_temp_c == 0),
            f"Nozzle={ps.target_nozzle_temp_c}°C, Bed={ps.target_bed_temp_c}°C (zero heating commands emitted)",
        ),
        PreflightCheckItem(
            "paper_calibrated",
            "Manual Pen & Nozzle calibration complete",
            bool(ps.is_calibrated and machine.is_calibrated and cal_ok),
            "Calibrated & confirmed" if (ps.is_calibrated and machine.is_calibrated and cal_ok) else (cal_errs[0] if cal_errs else "Calibration required"),
        ),
        PreflightCheckItem(
            "nozzle_clearance",
            f"Nozzle clearance >= {ps.min_nozzle_clearance_mm:.1f} mm",
            nozzle_ok,
            f"Measured nozzle clearance at pen contact: {nozzle_clr:.2f} mm",
        ),
        PreflightCheckItem(
            "notebook_thickness",
            "Notebook thickness recorded",
            bool(not raised or (ps.notebook_thickness_mm >= 0.0 and ps.is_calibrated and cal_ok)),
            f"{ps.notebook_thickness_mm:.2f} mm ({ps.notebook_preset_name}, {'installed' if ps.notebook_installed else 'flat'})",
        ),
        PreflightCheckItem(
            "plate_thickness",
            "Plate & spacer thickness recorded",
            bool(ps.plate_thickness_mm >= 0.0 and (not raised or ps.is_calibrated)),
            f"Plate {ps.plate_thickness_mm:.2f} mm + Spacer {ps.spacer_thickness_mm:.2f} mm + Extra {ps.additional_mounting_height_mm:.2f} mm",
        ),
        PreflightCheckItem(
            "pen_offset",
            "Signed Pen XY/Z offsets configured",
            bool(
                math.isfinite(machine.pen_offset_x_mm)
                and math.isfinite(machine.pen_offset_y_mm)
                and math.isfinite(machine.pen_offset_z_mm)
                and machine.pen_offset_z_mm < 0.0
            ),
            f"X={machine.pen_offset_x_mm:+.1f}, Y={machine.pen_offset_y_mm:+.1f}, Z={machine.pen_offset_z_mm:+.1f} mm (pen relative to nozzle)",
        ),
        PreflightCheckItem(
            "pen_up",
            "Pen-up position verified",
            bool(ps.is_calibrated and ps.effective_pen_up_z() >= ps.min_required_pen_up_z()),
            f"Z_up = {machine.effective_z_pen_up():.3f} mm",
        ),
        PreflightCheckItem(
            "pen_down",
            "Pen-down contact verified",
            bool(ps.is_calibrated and cal_ok),
            f"Z_down = {machine.effective_z_pen_down():.3f} mm",
        ),
        PreflightCheckItem(
            "safe_travel",
            "Safe travel clearance verified",
            bool(ps.is_calibrated and machine.effective_safe_z() >= machine.effective_z_pen_up()),
            f"Z_safe = {machine.effective_safe_z():.3f} mm",
        ),
        PreflightCheckItem(
            "bed_probe",
            "Coordinate reference valid (manual ref)",
            bool(not ps.coordinate_reference_lost and (ps.calibration_method == "manual" or ps.bare_bed_reference_valid)),
            ps.reference_lost_reason if ps.coordinate_reference_lost else f"Valid ({ps.calibration_method}, surface ref={machine.paper_surface_reference_mm:.2f} mm)",
        ),
        PreflightCheckItem(
            "gcode_z_valid",
            "G-code Z & collision validation passed",
            z_ok,
            z_err_detail,
        ),
        PreflightCheckItem(
            "homing_safety",
            "Safe XY homing clearance & limits verified",
            h_assess.is_safe,
            (
                f"Safe ({h_assess.homing_command} at Z>={h_assess.z_lift_required_mm:.2f} mm; Z homing blocked over book)"
                if h_assess.is_safe
                else f"BLOCKED [{h_assess.reason_code}]: {'; '.join(h_assess.block_reasons)}"
            ),
        ),
    ]
    return items
