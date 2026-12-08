"""Data models for G-code generation and validation."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class GCodeGenerationConfig(BaseModel):
    """Configurable parameters for G-code export."""

    orientation: Literal["portrait", "landscape"] = "portrait"
    writing_speed_mm_min: float | None = Field(default=None, gt=0.0)
    travel_speed_mm_min: float | None = Field(default=None, gt=0.0)
    z_speed_mm_min: float | None = Field(default=None, gt=0.0)
    include_page_pause: bool = True
    enable_multipass: bool = True
    emit_accel_limits: bool = False
    decimal_places: int = Field(default=3, ge=2, le=4)
    min_segment_length_mm: float = Field(default=0.02, ge=0.0, le=1.0)


class ValidationIssue(BaseModel):
    """Single error or warning discovered during G-code validation."""

    severity: Literal["ERROR", "WARNING"]
    line_number: int = Field(ge=0)
    code: str
    message: str
    raw_line: str = ""


class ValidationReport(BaseModel):
    """Structured report produced by GCodeValidator."""

    is_valid: bool
    errors: list[ValidationIssue] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)
    line_count: int = 0
    command_count: int = 0
    pen_down_moves: int = 0
    pen_up_moves: int = 0
    min_x_seen: float | None = None
    max_x_seen: float | None = None
    min_y_seen: float | None = None
    max_y_seen: float | None = None
    min_z_seen: float | None = None
    max_z_seen: float | None = None

    @property
    def error_count(self) -> int:
        return len(self.errors)

    @property
    def warning_count(self) -> int:
        return len(self.warnings)


class GeneratedGCode(BaseModel):
    """Complete G-code generation output including per-page files and validation report."""

    combined_gcode: str
    per_page_gcode: list[str] = Field(default_factory=list)
    per_pass_gcode: list[str] = Field(default_factory=list)
    multipass_plan: dict[str, Any] = Field(default_factory=dict)
    validation_report: ValidationReport
    page_count: int = 1
    pass_count: int = 1
    pause_count: int = 0
    total_writing_length_mm: float = 0.0
    total_travel_length_mm: float = 0.0
    pen_lifts: int = 0
    estimated_duration_s: float = 0.0
    warnings: list[str] = Field(default_factory=list)
