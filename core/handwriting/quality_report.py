"""Handwriting synthesis quality evaluation using measurable geometric & coverage metrics."""

from __future__ import annotations

import math

import numpy as np
from pydantic import BaseModel, Field

from core.geometry.strokes import PageTrajectories
from core.handwriting.features import HandwritingFeatures


class HandwritingQualityReport(BaseModel):
    """Transparent quality evaluation of synthesized trajectories vs learned handwriting profile."""

    character_shape_similarity: float = Field(default=0.0, ge=0.0, le=1.0)
    slant_consistency: float = Field(default=0.0, ge=0.0, le=1.0)
    character_width_consistency: float = Field(default=0.0, ge=0.0, le=1.0)
    letter_connection_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    word_spacing_consistency: float = Field(default=0.0, ge=0.0, le=1.0)
    baseline_consistency: float = Field(default=0.0, ge=0.0, le=1.0)
    curve_smoothness: float = Field(default=0.0, ge=0.0, le=1.0)

    extracted_glyph_count: int = 0
    inferred_glyph_count: int = 0
    missing_characters: list[str] = Field(default_factory=list)
    measurement_methodology: str = (
        "Measured feature-space geometric consistency between synthesized strokes and profile statistics "
        "(human visual review still recommended)."
    )
    warnings: list[str] = Field(default_factory=list)


def evaluate_synthesis_quality(
    *,
    pages: list[PageTrajectories],
    profile_features: HandwritingFeatures,
    extracted_glyph_count: int,
    inferred_glyph_count: int,
    missing_characters: list[str],
    connected_pairs: int,
    total_within_word_pairs: int,
    char_widths_mm: list[float],
    word_gaps_mm: list[float],
    baseline_jitters_mm: list[float],
    target_slant_deg: float,
    eff_writing_size_mm: float,
) -> HandwritingQualityReport:
    """Compute quantitative consistency & coverage metrics from synthesized trajectories."""
    slant_samples: list[float] = []
    turning_changes: list[float] = []

    for page in pages:
        for stroke in page.strokes:
            if getattr(stroke, "is_diagram", False):
                continue
            pts = stroke.points
            for i in range(len(pts) - 1):
                dx = pts[i + 1].x - pts[i].x
                dy = pts[i + 1].y - pts[i].y
                if math.hypot(dx, dy) > 0.15 and abs(dy) > abs(dx) * 0.65:
                    ang = math.degrees(math.atan2(-dx, dy)) if dy > 0 else math.degrees(math.atan2(dx, -dy))
                    if -40.0 <= ang <= 40.0:
                        slant_samples.append(ang)
            for i in range(1, len(pts) - 1):
                v1x, v1y = pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y
                v2x, v2y = pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y
                n1, n2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
                if n1 > 1e-4 and n2 > 1e-4:
                    cos_a = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (n1 * n2)))
                    turning_changes.append(math.acos(cos_a))

    if slant_samples:
        slant_err = float(np.mean(np.abs(np.asarray(slant_samples) - target_slant_deg)))
        slant_consistency = float(np.clip(1.0 - slant_err / 18.0, 0.25, 0.99))
    else:
        slant_consistency = 0.75

    if len(char_widths_mm) >= 2:
        w_arr = np.asarray(char_widths_mm, dtype=np.float64)
        w_cv = float(np.std(w_arr) / max(np.mean(w_arr), 0.1))
        width_consistency = float(np.clip(1.0 - max(0.0, w_cv - 0.12) / 0.85, 0.30, 0.98))
    else:
        width_consistency = 0.80

    if len(word_gaps_mm) >= 2:
        g_arr = np.asarray(word_gaps_mm, dtype=np.float64)
        g_cv = float(np.std(g_arr) / max(np.mean(g_arr), 0.1))
        word_spacing_consistency = float(np.clip(1.0 - g_cv, 0.30, 0.98))
    else:
        word_spacing_consistency = 0.88

    if baseline_jitters_mm:
        b_std = float(np.std(np.asarray(baseline_jitters_mm, dtype=np.float64)))
        baseline_consistency = float(np.clip(1.0 - b_std / max(eff_writing_size_mm * 0.28, 0.5), 0.35, 0.99))
    else:
        baseline_consistency = 0.95

    if turning_changes:
        mean_turn = float(np.mean(turning_changes))
        curve_smoothness = float(np.clip(1.0 - mean_turn / 1.4, 0.25, 0.98))
    else:
        curve_smoothness = 0.75

    conn_pct = (
        round(100.0 * connected_pairs / max(1, total_within_word_pairs), 1)
        if total_within_word_pairs > 0
        else 0.0
    )

    total_glyphs = max(1, extracted_glyph_count + inferred_glyph_count)
    extracted_ratio = extracted_glyph_count / total_glyphs
    # Shape similarity reflects both measured feature alignment and real sample glyph coverage
    feature_alignment = 0.45 * slant_consistency + 0.30 * width_consistency + 0.25 * curve_smoothness
    shape_similarity = float(np.clip(0.55 * feature_alignment + 0.45 * (0.35 + 0.65 * extracted_ratio), 0.20, 0.98))

    warnings: list[str] = []
    if extracted_glyph_count == 0:
        warnings.append(
            "0 sample-extracted glyphs used (100% style-adapted parametric fallback). "
            "Upload sample transcripts in Sample Analysis to match individual letter shapes."
        )
    elif extracted_ratio < 0.5:
        warnings.append(
            f"High fallback ratio ({inferred_glyph_count}/{total_glyphs} glyphs synthesized via style-adapted fallback). "
            f"Missing characters include: {', '.join(repr(c) for c in missing_characters[:12])}."
        )

    return HandwritingQualityReport(
        character_shape_similarity=round(shape_similarity, 3),
        slant_consistency=round(slant_consistency, 3),
        character_width_consistency=round(width_consistency, 3),
        letter_connection_pct=conn_pct,
        word_spacing_consistency=round(word_spacing_consistency, 3),
        baseline_consistency=round(baseline_consistency, 3),
        curve_smoothness=round(curve_smoothness, 3),
        extracted_glyph_count=extracted_glyph_count,
        inferred_glyph_count=inferred_glyph_count,
        missing_characters=sorted(set(missing_characters)),
        warnings=warnings,
    )
