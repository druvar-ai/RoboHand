"""Word-level natural cursive handwriting engine, ligature library, and humanization controls."""

from __future__ import annotations

import math
import random
from typing import Literal

from pydantic import BaseModel, Field

from core.geometry.curves import clean_stroke, evaluate_cubic_bezier, smooth_stroke_bezier
from core.geometry.strokes import CharacterTemplate, Point2D, VectorStroke

PresetName = Literal["Faithful to Sample", "Natural Cursive", "More Expressive", "Custom"]


class HumanizationSettings(BaseModel):
    """Interactive synthesis humanization and cursive parameters."""

    active_preset: PresetName = "Natural Cursive"

    cursive_connection_pct: int = Field(default=60, ge=0, le=100)
    curve_smoothness_pct: int = Field(default=60, ge=0, le=100)
    letter_curvature_pct: int = Field(default=55, ge=0, le=100)
    natural_variation_pct: int = Field(default=35, ge=0, le=100)
    slant_adjustment_deg: float = Field(default=0.0, ge=-20.0, le=20.0)
    baseline_variation_pct: int = Field(default=25, ge=0, le=100)
    letter_spacing_pct: int = Field(default=100, ge=50, le=200)
    word_spacing_pct: int = Field(default=100, ge=50, le=200)
    loop_style_pct: int = Field(default=50, ge=0, le=100)
    entry_exit_length_pct: int = Field(default=100, ge=0, le=200)
    stroke_thickness_pct: int = Field(default=100, ge=50, le=150)
    handwriting_scale_pct: int = Field(default=100, ge=50, le=200)
    omit_secondary_strokes: bool = True

    def apply_preset(self, preset: PresetName) -> "HumanizationSettings":
        """Return a new HumanizationSettings configured with the chosen starting preset."""
        if preset == "Faithful to Sample":
            return self.model_copy(
                update={
                    "active_preset": preset,
                    "cursive_connection_pct": 40,
                    "curve_smoothness_pct": 45,
                    "letter_curvature_pct": 45,
                    "natural_variation_pct": 15,
                    "slant_adjustment_deg": 0.0,
                    "baseline_variation_pct": 12,
                    "letter_spacing_pct": 100,
                    "word_spacing_pct": 100,
                    "loop_style_pct": 50,
                    "entry_exit_length_pct": 100,
                }
            )
        if preset == "Natural Cursive":
            return self.model_copy(
                update={
                    "active_preset": preset,
                    "cursive_connection_pct": 72,
                    "curve_smoothness_pct": 68,
                    "letter_curvature_pct": 58,
                    "natural_variation_pct": 35,
                    "slant_adjustment_deg": 0.0,
                    "baseline_variation_pct": 25,
                    "letter_spacing_pct": 94,
                    "word_spacing_pct": 100,
                    "loop_style_pct": 55,
                    "entry_exit_length_pct": 105,
                }
            )
        if preset == "More Expressive":
            return self.model_copy(
                update={
                    "active_preset": preset,
                    "cursive_connection_pct": 85,
                    "curve_smoothness_pct": 75,
                    "letter_curvature_pct": 72,
                    "natural_variation_pct": 60,
                    "slant_adjustment_deg": 2.0,
                    "baseline_variation_pct": 48,
                    "letter_spacing_pct": 98,
                    "word_spacing_pct": 106,
                    "loop_style_pct": 68,
                    "entry_exit_length_pct": 120,
                }
            )
        return self.model_copy(update={"active_preset": "Custom"})

    @classmethod
    def defaults(cls) -> "HumanizationSettings":
        return cls()


HUMANIZATION_PRESETS: list[str] = ["Faithful to Sample", "Natural Cursive", "More Expressive"]

COMMON_LIGATURE_PAIRS: tuple[str, ...] = (
    "th",
    "he",
    "ll",
    "ee",
    "oo",
    "in",
    "ing",
    "ch",
    "sh",
    "er",
    "an",
    "on",
)


class ConnectionPattern(BaseModel):
    """Learned or inferred transition pattern between a pair/sequence of characters."""

    sequence: str = Field(min_length=2, max_length=6)
    observed_count: int = Field(default=0, ge=0)
    connection_probability: float = Field(default=0.75, ge=0.0, le=1.0)
    avg_gap_norm: float = Field(default=0.10, ge=-0.3, le=1.0)
    bridge_dip_norm: float = Field(default=0.04, ge=-0.25, le=0.25)
    entry_y_norm: float = Field(default=-0.05, ge=-1.0, le=0.4)
    exit_y_norm: float = Field(default=-0.02, ge=-1.0, le=0.4)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    is_inferred: bool = True


_HARD_BREAK_AFTER: set[str] = set(".,;:!?\"'()-[]{}/\\+=*#%@&$<>~^|`_0123456789")
_HARD_BREAK_BEFORE: set[str] = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.,;:!?\"'()-[]{}/\\+=*#%@&$<>~^|`_")
_OPTIONAL_BREAK_AFTER: set[str] = set("bgjkpqsvxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")
_DIACRITIC_AFTER_STEM_CHARS: set[str] = set("fijt")


def default_ligature_map() -> dict[str, ConnectionPattern]:
    """Return baseline inferred English ligature behaviors when user sample lacks direct observation."""
    defaults = {
        "th": ConnectionPattern(sequence="th", connection_probability=0.88, avg_gap_norm=0.08, bridge_dip_norm=0.05, confidence=0.55, is_inferred=True),
        "he": ConnectionPattern(sequence="he", connection_probability=0.90, avg_gap_norm=0.07, bridge_dip_norm=0.06, confidence=0.55, is_inferred=True),
        "ll": ConnectionPattern(sequence="ll", connection_probability=0.92, avg_gap_norm=0.06, bridge_dip_norm=0.07, confidence=0.55, is_inferred=True),
        "ee": ConnectionPattern(sequence="ee", connection_probability=0.90, avg_gap_norm=0.07, bridge_dip_norm=0.05, confidence=0.55, is_inferred=True),
        "oo": ConnectionPattern(sequence="oo", connection_probability=0.82, avg_gap_norm=0.08, bridge_dip_norm=-0.03, confidence=0.50, is_inferred=True),
        "in": ConnectionPattern(sequence="in", connection_probability=0.88, avg_gap_norm=0.08, bridge_dip_norm=0.06, confidence=0.55, is_inferred=True),
        "ng": ConnectionPattern(sequence="ng", connection_probability=0.84, avg_gap_norm=0.08, bridge_dip_norm=0.04, confidence=0.52, is_inferred=True),
        "ing": ConnectionPattern(sequence="ing", connection_probability=0.86, avg_gap_norm=0.08, bridge_dip_norm=0.05, confidence=0.52, is_inferred=True),
        "ch": ConnectionPattern(sequence="ch", connection_probability=0.84, avg_gap_norm=0.09, bridge_dip_norm=0.05, confidence=0.52, is_inferred=True),
        "sh": ConnectionPattern(sequence="sh", connection_probability=0.72, avg_gap_norm=0.10, bridge_dip_norm=0.05, confidence=0.48, is_inferred=True),
        "er": ConnectionPattern(sequence="er", connection_probability=0.88, avg_gap_norm=0.07, bridge_dip_norm=0.05, confidence=0.55, is_inferred=True),
        "an": ConnectionPattern(sequence="an", connection_probability=0.88, avg_gap_norm=0.07, bridge_dip_norm=0.06, confidence=0.55, is_inferred=True),
        "on": ConnectionPattern(sequence="on", connection_probability=0.80, avg_gap_norm=0.08, bridge_dip_norm=-0.02, confidence=0.50, is_inferred=True),
    }
    return defaults


def resolve_connection_pattern(
    prev_ch: str,
    curr_ch: str,
    word: str,
    idx: int,
    observed_patterns: dict[str, ConnectionPattern],
) -> ConnectionPattern | None:
    """Look up user-observed trigram/bigram pattern first, then fallback inferred ligature."""
    if idx >= 2:
        tri = word[idx - 2 : idx + 1].lower()
        if tri in observed_patterns:
            return observed_patterns[tri]
    pair = (prev_ch + curr_ch).lower()
    if pair in observed_patterns:
        return observed_patterns[pair]
    defaults = default_ligature_map()
    if idx >= 2:
        tri = word[idx - 2 : idx + 1].lower()
        if tri in defaults:
            return defaults[tri]
    return defaults.get(pair)


def should_connect_pair(
    prev_ch: str,
    curr_ch: str,
    prev_tpl: CharacterTemplate,
    curr_tpl: CharacterTemplate,
    word: str,
    idx: int,
    *,
    cursive_pct: int,
    profile_conn_freq: float,
    observed_patterns: dict[str, ConnectionPattern],
    rng: random.Random,
) -> tuple[bool, ConnectionPattern | None]:
    """Decide whether `prev_ch` transitions into `curr_ch` with an ink connection stroke."""
    if cursive_pct <= 2:
        return (False, None)
    if prev_ch in _HARD_BREAK_AFTER or curr_ch in _HARD_BREAK_BEFORE:
        return (False, None)
    if not curr_tpl.entry_compatible:
        return (False, None)
    if not prev_tpl.exit_compatible and cursive_pct < 85:
        return (False, None)

    pat = resolve_connection_pattern(prev_ch, curr_ch, word, idx, observed_patterns)
    base_prob = pat.connection_probability if pat is not None else 0.72

    if prev_ch in _OPTIONAL_BREAK_AFTER:
        base_prob *= 0.45

    # Combine user cursive slider, profile baseline connectivity, and pair probability
    slider_weight = cursive_pct / 100.0
    style_blend = 0.65 * slider_weight + 0.35 * profile_conn_freq
    final_prob = min(0.98, max(0.0, base_prob * (style_blend / 0.65)))

    if cursive_pct >= 96 and prev_ch.islower() and curr_ch.islower() and prev_ch not in {"x", "z", "q"}:
        return (True, pat)
    return (rng.random() <= final_prob, pat)


def adjust_template_entry_exit_and_shape(
    strokes: list[VectorStroke],
    ch: str,
    *,
    entry_exit_scale: float,
    loop_style_pct: int,
    letter_curvature_pct: int,
    rng: random.Random,
    variation_ratio: float,
) -> list[VectorStroke]:
    """Apply normalized glyph-space shaping (entry/exit tail length, loop expansion, curvature)."""
    out: list[VectorStroke] = []
    loop_delta = (loop_style_pct - 50) / 50.0  # [-1.0, +1.0]
    curv_delta = (letter_curvature_pct - 50) / 50.0  # [-1.0, +1.0]

    for s_idx, stroke in enumerate(strokes):
        pts = [Point2D(x=p.x, y=p.y) for p in stroke.points]
        if len(pts) < 2:
            out.append(stroke)
            continue

        # Apply loop & curvature modulation softly around local stroke centroid for body arcs
        is_diacritic = ch in _DIACRITIC_AFTER_STEM_CHARS and s_idx > 0
        if not is_diacritic and len(pts) >= 4 and (abs(loop_delta) > 0.04 or abs(curv_delta) > 0.04):
            cx = sum(p.x for p in pts) / len(pts)
            cy = sum(p.y for p in pts) / len(pts)
            is_closed = pts[0].distance_to(pts[-1]) < 0.16 or ch in {"a", "b", "d", "e", "g", "o", "p", "q"}
            rx_boost = 1.0 + 0.12 * loop_delta if is_closed else 1.0 + 0.06 * curv_delta
            ry_boost = 1.0 + 0.08 * loop_delta
            pts = [
                Point2D(
                    x=cx + (p.x - cx) * rx_boost,
                    y=cy + (p.y - cy) * ry_boost,
                )
                for p in pts
            ]

        # Scale entry tail (on primary stroke start) and exit tail (on primary stroke end)
        if not is_diacritic and abs(entry_exit_scale - 1.0) > 0.04 and ch.isalpha():
            tail_factor = max(0.0, min(2.0, entry_exit_scale)) - 1.0
            if s_idx == 0 and tail_factor > 0.0 and ch.islower():
                dx = pts[1].x - pts[0].x
                dy = pts[1].y - pts[0].y
                norm = math.hypot(dx, dy) or 1.0
                ext = 0.08 * tail_factor
                lead_pt = Point2D(
                    x=pts[0].x - ext * (0.85 if dx >= 0 else 0.6),
                    y=min(0.05, pts[0].y + ext * 0.25),
                )
                pts = [lead_pt, *pts]
            elif s_idx == 0 and entry_exit_scale < 0.45 and len(pts) >= 4:
                pts = pts[1:]

            if ((ch in _DIACRITIC_AFTER_STEM_CHARS and s_idx == 0) or (ch not in _DIACRITIC_AFTER_STEM_CHARS and s_idx == len(strokes) - 1)):
                if tail_factor > 0.0 and ch.islower():
                    ext = 0.09 * tail_factor
                    exit_pt = Point2D(
                        x=pts[-1].x + ext,
                        y=pts[-1].y - 0.03 * tail_factor,
                    )
                    pts = [*pts, exit_pt]
                elif entry_exit_scale < 0.45 and len(pts) >= 4:
                    pts = pts[:-1]

        # Subtle within-tolerance glyph morphing so repeated letters look genuinely human
        if variation_ratio > 0.04 and len(pts) >= 4 and not is_diacritic:
            jitter = 0.018 * variation_ratio
            pts = [
                pts[0],
                *[
                    Point2D(x=p.x + rng.uniform(-jitter, jitter), y=p.y + rng.uniform(-jitter * 0.8, jitter * 0.8))
                    for p in pts[1:-1]
                ],
                pts[-1],
            ]

        out.append(
            VectorStroke(
                points=pts,
                is_pen_down=stroke.is_pen_down,
                is_inferred=stroke.is_inferred,
                source=stroke.source,
            )
        )
    return out


def build_bezier_connection_points(
    p_exit: Point2D,
    p_entry: Point2D,
    *,
    baseline_y: float,
    size_mm: float,
    curvature_pct: int,
    smoothness_pct: int,
    pattern: ConnectionPattern | None,
    rng: random.Random,
    variation_ratio: float,
) -> list[Point2D]:
    """Generate a smooth cubic Bézier cursive transition between exit and entry anchors.

    Avoids straight linear jumps by constructing natural garland/arcade Bezier tangents
    referencing baseline continuity and optional learned ligature sag.
    """
    dx = p_entry.x - p_exit.x
    dy = p_entry.y - p_exit.y
    dist = math.hypot(dx, dy)
    if dist < 0.08:
        return [p_exit, p_entry]

    curv = 0.45 + 0.90 * (curvature_pct / 100.0)
    dip = (pattern.bridge_dip_norm if pattern is not None else 0.045) * size_mm * curv
    # Bias midpoint toward baseline level for continuous garland flow
    mid_y_pull = (baseline_y - (p_exit.y + p_entry.y) * 0.5) * 0.32 * curv
    dip += rng.uniform(-0.08, 0.08) * size_mm * variation_ratio

    c1 = Point2D(
        x=p_exit.x + max(0.05 * size_mm, dx * 0.36),
        y=p_exit.y + dy * 0.15 + dip + mid_y_pull,
    )
    c2 = Point2D(
        x=p_entry.x - max(0.05 * size_mm, dx * 0.32),
        y=p_entry.y - dy * 0.15 + dip * 0.75 + mid_y_pull,
    )
    steps = max(4, min(12, 4 + int(smoothness_pct / 18)))
    return evaluate_cubic_bezier(p_exit, c1, c2, p_entry, steps=steps)


def smooth_or_sharpen_stroke(stroke: VectorStroke, curve_smoothness_pct: int) -> VectorStroke:
    """Apply curve smoothness control without erasing crisp endpoints/corners."""
    if len(stroke.points) < 3 or curve_smoothness_pct <= 22:
        # Low smoothness keeps crisper, slightly more angular handwritten corners
        cleaned = clean_stroke(stroke, min_distance=0.025)
        return cleaned if cleaned is not None else stroke
    tension = 0.18 + 0.48 * ((curve_smoothness_pct - 20) / 80.0)
    samples = 2 if curve_smoothness_pct < 60 else 3
    smoothed = smooth_stroke_bezier(stroke, samples_per_segment=samples, tension=tension)
    cleaned = clean_stroke(smoothed, min_distance=0.02)
    return cleaned if cleaned is not None else smoothed
