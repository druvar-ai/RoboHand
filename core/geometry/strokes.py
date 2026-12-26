"""Vector stroke, character template, and document trajectory data structures."""

from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class Point2D(BaseModel):
    """2D coordinate point in normalized glyph space or millimeter paper/bed space."""

    x: float
    y: float

    @field_validator("x", "y")
    @classmethod
    def _validate_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError(f"Coordinate must be finite, got {value}")
        return float(value)

    def distance_to(self, other: "Point2D") -> float:
        return math.hypot(self.x - other.x, self.y - other.y)


class VectorStroke(BaseModel):
    """An ordered sequence of XY points representing a single continuous pen stroke."""

    points: list[Point2D] = Field(default_factory=list)
    is_pen_down: bool = True
    is_inferred: bool = True
    is_diagram: bool = False
    word_id: str | None = None
    source: Literal[
        "extracted",
        "synthesized",
        "parametric_fallback",
        "ml_refined",
        "diagram",
        "connection",
    ] = "extracted"

    def length(self) -> float:
        if len(self.points) < 2:
            return 0.0
        total = 0.0
        for a, b in zip(self.points, self.points[1:]):
            total += a.distance_to(b)
        return total

    def bounding_box(self) -> tuple[float, float, float, float]:
        """Return (min_x, min_y, max_x, max_y). Returns zeros if empty."""
        if not self.points:
            return (0.0, 0.0, 0.0, 0.0)
        xs = [p.x for p in self.points]
        ys = [p.y for p in self.points]
        return (min(xs), min(ys), max(xs), max(ys))

    def is_valid(self, min_points: int = 2) -> bool:
        return len(self.points) >= min_points


class CharacterTemplate(BaseModel):
    """Reusable vector stroke representation for a single character variant.

    Coordinates are normalized so baseline sits at y=0.0, ascender reaches ~ -1.0
    (in page-down Y coordinates where negative Y is up from baseline) or [0..1]
    depending on space; we standardize glyph template coordinates as:
      - x in [0.0, width_norm] left-to-right
      - y: baseline = 0.0, upward (cap/ascender) = negative up to -1.0,
        descender = positive up to +0.35 (matches page-down Y convention!).
    """

    character: str = Field(min_length=1, max_length=16)
    variant_index: int = Field(default=0, ge=0)
    strokes: list[VectorStroke] = Field(default_factory=list)
    width_norm: float = Field(default=0.55, gt=0.0, le=5.0)
    height_norm: float = Field(default=1.0, gt=0.0, le=5.0)
    advance_width: float = Field(default=0.65, gt=0.0, le=5.0)
    baseline_offset: float = 0.0
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    is_inferred: bool = True
    source: str = "extracted"
    source_sample_id: str | None = None
    entry_point: Point2D | None = None
    exit_point: Point2D | None = None
    entry_tangent: tuple[float, float] = (1.0, 0.0)
    exit_tangent: tuple[float, float] = (1.0, 0.0)
    entry_compatible: bool = True
    exit_compatible: bool = True
    loop_roundness: float = Field(default=0.5, ge=0.0, le=1.0)


class PageTrajectories(BaseModel):
    """All pen-down strokes laid out onto a single physical page in paper mm coordinates."""

    page_index: int = Field(ge=0)
    width_mm: float = Field(gt=0.0)
    height_mm: float = Field(gt=0.0)
    margin_left_mm: float = Field(ge=0.0)
    margin_top_mm: float = Field(ge=0.0)
    margin_right_mm: float = Field(ge=0.0)
    margin_bottom_mm: float = Field(ge=0.0)
    strokes: list[VectorStroke] = Field(default_factory=list)
    reserved_regions_mm: list[tuple[float, float, float, float]] = Field(default_factory=list)
    ruled_baselines_mm: list[float] = Field(default_factory=list)
    paper_type: Literal["ruled", "unruled"] = "unruled"
    text_content: str = ""
    text_blocks_data: list[dict[str, Any]] = Field(default_factory=list)

    def total_writing_length_mm(self) -> float:
        return sum(s.length() for s in self.strokes)

    def pen_lift_count(self) -> int:
        return len(self.strokes)


class DocumentTrajectories(BaseModel):
    """Complete multi-page vector trajectory output ready for preview and G-code generation."""

    pages: list[PageTrajectories] = Field(default_factory=list)
    seed: int = 42
    profile_name: str = "Default"
    ml_used: bool = False
    warnings: list[str] = Field(default_factory=list)
    quality_report: dict[str, Any] = Field(default_factory=dict)

    @property
    def total_pages(self) -> int:
        return len(self.pages)

    def total_writing_length_mm(self) -> float:
        return sum(page.total_writing_length_mm() for page in self.pages)

    def total_pen_lifts(self) -> int:
        return sum(page.pen_lift_count() for page in self.pages)
