"""Page configuration model, standard paper presets, and ruled/unruled paper geometry."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

PaperPreset = Literal[
    "Record Notebook",
    "Assignment Notebook",
    "Compact Notebook (170x300)",
    "A4",
    "A5",
    "A3",
    "Letter",
    "Legal",
    "Custom",
]
PaperType = Literal["ruled", "unruled"]
Orientation = Literal["portrait", "landscape"]

PAPER_PRESETS: dict[str, tuple[float, float]] = {
    "Record Notebook": (173.0, 210.0),
    "Assignment Notebook": (185.0, 310.0),
    "Compact Notebook (170x300)": (170.0, 300.0),
    "A4": (210.0, 297.0),
    "A5": (148.0, 210.0),
    "A3": (297.0, 420.0),
    "Letter": (215.9, 279.4),
    "Legal": (215.9, 355.6),
}

RECORD_BOOK_RULE_SPACING_MM = 7.5

RULE_SPACING_PRESETS_MM: dict[str, float] = {
    "7 mm (Narrow)": 7.0,
    "7.5 mm (Record Book)": 7.5,
    "8 mm (College)": 8.0,
    "9 mm (Wide)": 9.0,
    "10 mm (Large)": 10.0,
}


class PageConfig(BaseModel):
    """Validated physical page dimensions, margins, ruled/unruled settings, and handwriting scale."""

    preset: PaperPreset = "A5"
    page_width_mm: float = Field(default=148.0, gt=20.0, le=600.0)
    page_height_mm: float = Field(default=210.0, gt=20.0, le=800.0)
    orientation: Orientation = "portrait"

    margin_top_mm: float = Field(default=14.0, ge=0.0, le=120.0)
    margin_bottom_mm: float = Field(default=14.0, ge=0.0, le=120.0)
    margin_left_mm: float = Field(default=12.0, ge=0.0, le=120.0)
    margin_right_mm: float = Field(default=12.0, ge=0.0, le=120.0)

    paper_type: PaperType = "unruled"
    rule_spacing_mm: float = Field(default=8.0, ge=4.0, le=40.0)
    first_baseline_mm: float = Field(default=22.0, ge=5.0, le=200.0)
    baseline_alignment_offset_mm: float = Field(default=0.0, ge=-10.0, le=10.0)
    draw_ruled_lines: bool = False
    allow_ruled_overflow: bool = False

    unruled_line_spacing_mm: float = Field(default=10.0, ge=4.0, le=40.0)
    base_writing_size_mm: float = Field(default=5.8, ge=2.0, le=25.0)
    handwriting_scale_pct: int = Field(default=100, ge=50, le=200)
    notebook_thickness_mm: float = Field(default=14.0, ge=0.0, le=80.0)
    page_turn_thickness_delta_mm: float = Field(default=0.0, ge=-5.0, le=5.0)
    per_page_thickness_mm: dict[int, float] = Field(default_factory=dict)
    per_preset_margins: dict[str, dict[str, float]] = Field(default_factory=dict)
    per_preset_thickness_mm: dict[str, float] = Field(
        default_factory=lambda: {
            "Record Notebook": 14.0,
            "Assignment Notebook": 10.0,
            "Compact Notebook (170x300)": 12.0,
            "Custom": 14.0,
        }
    )

    is_confirmed: bool = False

    @property
    def book_thickness_mm(self) -> float:
        """User-supplied book/page thickness (mm) above bed reference."""
        return self.notebook_thickness_mm

    def book_thickness_for_page(self, page_index: int) -> float:
        """Return effective writing surface book thickness (mm) for a specific 0-based page index."""
        if page_index in self.per_page_thickness_mm:
            return round(max(0.0, float(self.per_page_thickness_mm[page_index])), 3)
        return round(max(0.0, self.notebook_thickness_mm + max(0, page_index) * self.page_turn_thickness_delta_mm), 3)

    @model_validator(mode="after")
    def _validate_dimensions_and_margins(self) -> "PageConfig":
        import math

        if not math.isfinite(self.notebook_thickness_mm) or self.notebook_thickness_mm < 0.0:
            raise ValueError("Book thickness must be a finite non-negative number in millimeters.")
        if not math.isfinite(self.page_turn_thickness_delta_mm):
            raise ValueError("Per-page thickness change must be finite.")
        for pg_idx, th in self.per_page_thickness_mm.items():
            if not math.isfinite(th) or th < 0.0 or th > 80.0:
                raise ValueError(f"Per-page thickness for page {pg_idx + 1} must be between 0.0 and 80.0 mm.")

        if self.preset in PAPER_PRESETS:
            pw, ph = PAPER_PRESETS[self.preset]
            self.page_width_mm = pw
            self.page_height_mm = ph
        if self.preset == "Record Notebook" and "rule_spacing_mm" not in self.model_fields_set:
            self.rule_spacing_mm = RECORD_BOOK_RULE_SPACING_MM

        eff_w, eff_h = self.effective_dimensions()
        usable_w = eff_w - self.margin_left_mm - self.margin_right_mm
        usable_h = eff_h - self.margin_top_mm - self.margin_bottom_mm
        if usable_w < 15.0 or usable_h < 15.0:
            raise ValueError(
                f"Margins leave insufficient usable writing area ({usable_w:.1f} x {usable_h:.1f} mm; minimum 15 x 15 mm)."
            )
        if self.first_baseline_mm >= eff_h - self.margin_bottom_mm:
            raise ValueError("First baseline cannot sit below the bottom margin.")
        return self

    def effective_dimensions(self) -> tuple[float, float]:
        """Return (width_mm, height_mm) after applying portrait/landscape orientation."""
        if self.orientation == "landscape":
            return (self.page_height_mm, self.page_width_mm)
        return (self.page_width_mm, self.page_height_mm)

    def usable_writing_area(self) -> tuple[float, float]:
        """Return (usable_width_mm, usable_height_mm) inside margins."""
        eff_w, eff_h = self.effective_dimensions()
        return (
            round(eff_w - self.margin_left_mm - self.margin_right_mm, 2),
            round(eff_h - self.margin_top_mm - self.margin_bottom_mm, 2),
        )

    def usable_box(self) -> tuple[float, float, float, float]:
        """Return (x0, y0, x1, y1) inside page coordinates."""
        eff_w, eff_h = self.effective_dimensions()
        return (
            self.margin_left_mm,
            self.margin_top_mm,
            eff_w - self.margin_right_mm,
            eff_h - self.margin_bottom_mm,
        )

    def ruled_baseline_positions(self) -> list[float]:
        """Compute Y coordinates (mm from top) of ruled lines within the usable writing box."""
        if self.paper_type != "ruled":
            return []
        _, y_min, _, y_max = self.usable_box()
        y = max(y_min + 2.0, self.first_baseline_mm + self.baseline_alignment_offset_mm)
        lines: list[float] = []
        while y <= y_max - 1.5:
            lines.append(round(y, 3))
            y += self.rule_spacing_mm
        return lines

    def scaled_writing_size_mm(self) -> float:
        return round(self.base_writing_size_mm * (self.handwriting_scale_pct / 100.0), 3)

    def max_safe_writing_size_for_ruled(self) -> float:
        """Maximum cap-height (mm) that fits ascenders (-1.0) and descenders (+0.34) inside rule spacing."""
        return round(self.rule_spacing_mm / 1.38, 3)

    def check_ruled_overflow(self) -> tuple[bool, str]:
        """Return (overflows, message) when ruled paper is active."""
        if self.paper_type != "ruled":
            return (False, "")
        scaled_h = self.scaled_writing_size_mm()
        max_h = self.max_safe_writing_size_for_ruled()
        if scaled_h > max_h + 0.05 and not self.allow_ruled_overflow:
            return (
                True,
                f"Scaled handwriting cap height ({scaled_h:.1f} mm at {self.handwriting_scale_pct}%) "
                f"exceeds ruled line capacity ({max_h:.1f} mm for {self.rule_spacing_mm:.1f} mm spacing).",
            )
        return (False, "")
