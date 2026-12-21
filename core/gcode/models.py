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
    book_thickness_mm: float | None = Field(default=None, ge=0.0, le=80.0)
    page_turn_thickness_delta_mm: float = Field(default=0.0, ge=-5.0, le=5.0)
    per_page_thickness_mm: dict[int, float] = Field(default_factory=dict)
    include_page_pause: bool = True
    transition_wait_s: float = Field(default=3.0, ge=0.0, le=30.0)
    enable_multipass: bool = True
    emit_accel_limits: bool = True
    decimal_places: int = Field(default=3, ge=2, le=4)
    min_segment_length_mm: float = Field(default=0.06, ge=0.0, le=1.0)

    def book_thickness_for_page(self, page_index: int, *, fallback_mm: float = 0.0) -> float:
        """Resolve effective book/page thickness (mm) for a 0-based page index."""
        if page_index in self.per_page_thickness_mm:
            return round(max(0.0, float(self.per_page_thickness_mm[page_index])), 3)
        base = fallback_mm if self.book_thickness_mm is None else float(self.book_thickness_mm)
        return round(max(0.0, base + max(0, page_index) * float(self.page_turn_thickness_delta_mm)), 3)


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
    z_profiles_by_page: list[dict[str, float]] = Field(default_factory=list)
    pause_command_used: str = "SEPARATE_FILES"
    validation_report: ValidationReport
    page_count: int = 1
    pass_count: int = 1
    pause_count: int = 0
    total_writing_length_mm: float = 0.0
    total_travel_length_mm: float = 0.0
    pen_lifts: int = 0
    estimated_duration_s: float = 0.0
    warnings: list[str] = Field(default_factory=list)
