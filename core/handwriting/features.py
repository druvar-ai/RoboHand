"""Handwriting feature extraction and confidence scoring from segmented samples."""

from __future__ import annotations

import math

import cv2
import numpy as np
from pydantic import BaseModel, Field

from core.handwriting.segmentation import SegmentationResult


class FeatureConfidence(BaseModel):
    """Per-feature confidence values [0.0, 1.0]."""

    char_height: float = Field(default=0.5, ge=0.0, le=1.0)
    char_width: float = Field(default=0.5, ge=0.0, le=1.0)
    letter_spacing: float = Field(default=0.5, ge=0.0, le=1.0)
    word_spacing: float = Field(default=0.5, ge=0.0, le=1.0)
    slant_angle: float = Field(default=0.5, ge=0.0, le=1.0)
    baseline_variation: float = Field(default=0.5, ge=0.0, le=1.0)
    ascender_height: float = Field(default=0.5, ge=0.0, le=1.0)
    descender_depth: float = Field(default=0.5, ge=0.0, le=1.0)
    stroke_thickness: float = Field(default=0.5, ge=0.0, le=1.0)
    curve_characteristics: float = Field(default=0.5, ge=0.0, le=1.0)
    shape_variation: float = Field(default=0.5, ge=0.0, le=1.0)
    word_alignment: float = Field(default=0.5, ge=0.0, le=1.0)
    loop_roundness: float = Field(default=0.5, ge=0.0, le=1.0)
    connection_frequency: float = Field(default=0.5, ge=0.0, le=1.0)


class HandwritingFeatures(BaseModel):
    """Measurable stylistic geometry extracted from a handwriting sample."""

    char_height_px: float = Field(default=32.0, gt=1.0)
    char_width_px: float = Field(default=20.0, gt=1.0)
    aspect_ratio: float = Field(default=0.62, gt=0.1, le=3.0)
    letter_spacing_ratio: float = Field(default=0.14, ge=0.0, le=2.0)
    word_spacing_ratio: float = Field(default=0.55, ge=0.1, le=3.0)
    slant_angle_deg: float = Field(default=0.0, ge=-45.0, le=45.0)
    baseline_variation_ratio: float = Field(default=0.04, ge=0.0, le=0.5)
    ascender_height_ratio: float = Field(default=1.45, ge=1.0, le=3.0)
    descender_depth_ratio: float = Field(default=0.35, ge=0.05, le=1.2)
    stroke_thickness_px: float = Field(default=2.5, ge=0.5, le=30.0)
    curvature_index: float = Field(default=0.35, ge=0.0, le=2.0)
    shape_variation_index: float = Field(default=0.12, ge=0.0, le=1.0)
    word_alignment_slope_deg: float = Field(default=0.0, ge=-20.0, le=20.0)
    loop_roundness: float = Field(default=0.5, ge=0.0, le=1.0)
    entry_stroke_length_ratio: float = Field(default=0.16, ge=0.0, le=1.0)
    exit_stroke_length_ratio: float = Field(default=0.18, ge=0.0, le=1.0)
    connection_frequency: float = Field(default=0.45, ge=0.0, le=1.0)
    writing_rhythm_cv: float = Field(default=0.14, ge=0.0, le=1.0)

    sample_char_count: int = 0
    sample_word_count: int = 0
    sample_line_count: int = 0
    confidence: FeatureConfidence = Field(default_factory=FeatureConfidence)
    overall_confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    analysis_notes: list[str] = Field(default_factory=list)


class HandwritingFeatureExtractor:
    """Computes quantitative handwriting style features and confidence scores."""

    def extract(self, ink_mask: np.ndarray, seg: SegmentationResult) -> HandwritingFeatures:
        chars = seg.characters
        if not chars:
            return HandwritingFeatures(
                overall_confidence=0.1,
                analysis_notes=["No characters segmented; using neutral fallback feature defaults."],
            )

        heights = np.array([c.bbox[3] for c in chars], dtype=np.float64)
        widths = np.array([c.bbox[2] for c in chars], dtype=np.float64)

        median_h = float(np.median(heights))
        median_w = float(np.median(widths))
        aspect = float(np.clip(median_w / max(median_h, 1.0), 0.25, 2.0))

        # Ascender / x-height / descender estimation from height distribution
        p25_h = float(np.percentile(heights, 25))
        p85_h = float(np.percentile(heights, 85))
        x_height_est = max(4.0, p25_h * 0.95)
        ascender_ratio = float(np.clip(p85_h / x_height_est, 1.1, 2.4))

        # Descender depth relative to line baselines
        desc_depths: list[float] = []
        for ch in chars:
            if ch.line_index < len(seg.line_baselines_y):
                base_y = seg.line_baselines_y[ch.line_index]
                bottom_y = ch.bbox[1] + ch.bbox[3]
                if bottom_y > base_y:
                    desc_depths.append((bottom_y - base_y) / max(median_h, 1.0))
        descender_ratio = float(np.clip(np.percentile(desc_depths, 80) if desc_depths else 0.30, 0.10, 0.85))

        # Letter spacing, connection frequency & writing rhythm within words
        letter_gaps: list[float] = []
        rhythm_advances: list[float] = []
        connected_pairs = 0
        total_within_word_pairs = 0
        chars_by_word: dict[tuple[int, int], list] = {}
        for ch in chars:
            chars_by_word.setdefault((ch.line_index, ch.word_index), []).append(ch)
        for group in chars_by_word.values():
            group.sort(key=lambda c: c.bbox[0])
            for a, b in zip(group, group[1:]):
                gap = b.bbox[0] - (a.bbox[0] + a.bbox[2])
                adv = (b.bbox[0] + b.bbox[2] * 0.5) - (a.bbox[0] + a.bbox[2] * 0.5)
                if adv > 1.0:
                    rhythm_advances.append(adv)
                if -median_h * 0.2 <= gap <= median_h * 1.2:
                    letter_gaps.append(gap / max(median_h, 1.0))
                total_within_word_pairs += 1
                if gap <= max(1.5, median_h * 0.04):
                    connected_pairs += 1
        letter_spacing = float(np.clip(np.median(letter_gaps) if letter_gaps else 0.14, 0.02, 0.8))
        conn_freq = (
            float(np.clip(connected_pairs / max(1, total_within_word_pairs), 0.05, 0.98))
            if total_within_word_pairs > 0
            else 0.45
        )
        rhythm_cv = (
            float(np.clip(np.std(rhythm_advances) / max(np.mean(rhythm_advances), 1.0), 0.02, 0.65))
            if len(rhythm_advances) >= 3
            else 0.14
        )

        # Word spacing within lines
        word_gaps: list[float] = []
        words_by_line: dict[int, list[tuple[int, int, int, int]]] = {}
        for wb in seg.word_boxes:
            # Find nearest line index
            wy_mid = wb[1] + wb[3] * 0.5
            if seg.line_boxes:
                best_l = min(
                    range(len(seg.line_boxes)),
                    key=lambda i: abs((seg.line_boxes[i][1] + seg.line_boxes[i][3] * 0.5) - wy_mid),
                )
                words_by_line.setdefault(best_l, []).append(wb)
        for wlist in words_by_line.values():
            wlist.sort(key=lambda b: b[0])
            for a, b in zip(wlist, wlist[1:]):
                gap = b[0] - (a[0] + a[2])
                if gap > 0:
                    word_gaps.append(gap / max(median_h, 1.0))
        word_spacing = float(np.clip(np.median(word_gaps) if word_gaps else 0.55, 0.2, 1.8))

        # Slant angle from stroke segment tangents near vertical
        slant_angles: list[float] = []
        turning_angles: list[float] = []
        for ch in chars:
            for stroke in ch.strokes:
                pts = stroke.points
                for i in range(len(pts) - 1):
                    dx = pts[i + 1].x - pts[i].x
                    dy = pts[i + 1].y - pts[i].y
                    seg_len = math.hypot(dx, dy)
                    if seg_len > 0.03 and abs(dy) > abs(dx) * 0.8:
                        # In page-down Y, downward stroke going left has dx < 0, dy > 0 -> positive rightward slant
                        ang = math.degrees(math.atan2(-dx, dy)) if dy > 0 else math.degrees(math.atan2(dx, -dy))
                        if -35.0 <= ang <= 35.0:
                            slant_angles.append(ang)
                for i in range(1, len(pts) - 1):
                    v1x, v1y = pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y
                    v2x, v2y = pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y
                    n1, n2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
                    if n1 > 1e-4 and n2 > 1e-4:
                        dot = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (n1 * n2)))
                        turning_angles.append(math.acos(dot))

        slant_deg = float(np.clip(np.median(slant_angles) if slant_angles else 0.0, -35.0, 35.0))
        curvature_idx = float(np.clip(np.mean(turning_angles) if turning_angles else 0.35, 0.05, 1.8))

        # Baseline variation & word alignment slope across lines
        baseline_devs: list[float] = []
        line_slopes: list[float] = []
        chars_by_line: dict[int, list] = {}
        for ch in chars:
            chars_by_line.setdefault(ch.line_index, []).append(ch)
        for l_idx, group in chars_by_line.items():
            if len(group) < 3:
                continue
            xs = np.array([c.bbox[0] + c.bbox[2] * 0.5 for c in group], dtype=np.float64)
            ys = np.array([c.bbox[1] + c.bbox[3] for c in group], dtype=np.float64)
            slope, intercept = np.polyfit(xs, ys, 1)
            residuals = ys - (slope * xs + intercept)
            baseline_devs.append(float(np.std(residuals)) / max(median_h, 1.0))
            line_slopes.append(math.degrees(math.atan(slope)))
        baseline_var = float(np.clip(np.mean(baseline_devs) if baseline_devs else 0.04, 0.0, 0.35))
        word_align_deg = float(np.clip(np.median(line_slopes) if line_slopes else 0.0, -15.0, 15.0))

        # Stroke thickness via Euclidean distance transform on ink mask
        dist = cv2.distanceTransform((ink_mask > 0).astype(np.uint8), cv2.DIST_L2, 3)
        nonzero_dist = dist[dist > 0]
        stroke_thick = float(np.clip(np.percentile(nonzero_dist, 75) * 2.0 if nonzero_dist.size > 0 else 2.5, 1.0, 20.0))

        # Shape variation (coefficient of variation of char aspect ratios), loop roundness & entry/exit lengths
        aspects = widths / np.maximum(heights, 1.0)
        shape_var = float(np.clip(np.std(aspects) / max(np.mean(aspects), 0.1), 0.02, 0.75))

        loop_vals: list[float] = []
        entry_lens: list[float] = []
        exit_lens: list[float] = []
        for ch in chars:
            lr = getattr(ch, "loop_roundness", None)
            if lr is not None:
                loop_vals.append(float(lr))
            if ch.strokes:
                first_pts = ch.strokes[0].points
                last_pts = ch.strokes[-1].points
                w_norm = max(0.15, float(getattr(ch, "width_norm", 0.55)))
                if len(first_pts) >= 2:
                    entry_lens.append(min(0.6, first_pts[0].distance_to(first_pts[1]) / w_norm))
                if len(last_pts) >= 2:
                    exit_lens.append(min(0.6, last_pts[-1].distance_to(last_pts[-2]) / w_norm))

        loop_roundness = float(np.clip(np.median(loop_vals) if loop_vals else 0.5, 0.1, 0.95))
        entry_ratio = float(np.clip(np.median(entry_lens) if entry_lens else 0.16, 0.04, 0.5))
        exit_ratio = float(np.clip(np.median(exit_lens) if exit_lens else 0.18, 0.04, 0.5))

        # Confidence scoring based on sample size & measurement consistency
        n_c = len(chars)
        n_w = len(seg.word_boxes)
        n_l = len(seg.line_boxes)
        sample_conf = min(1.0, n_c / 40.0)
        line_conf = min(1.0, n_l / 3.0)
        conf = FeatureConfidence(
            char_height=round(0.35 + 0.60 * sample_conf, 2),
            char_width=round(0.35 + 0.60 * sample_conf, 2),
            letter_spacing=round(0.30 + 0.60 * min(1.0, len(letter_gaps) / 25.0), 2),
            word_spacing=round(0.25 + 0.65 * min(1.0, len(word_gaps) / 8.0), 2),
            slant_angle=round(0.30 + 0.60 * min(1.0, len(slant_angles) / 40.0), 2),
            baseline_variation=round(0.30 + 0.60 * line_conf, 2),
            ascender_height=round(0.30 + 0.55 * sample_conf, 2),
            descender_depth=round(0.25 + 0.55 * min(1.0, len(desc_depths) / 10.0), 2),
            stroke_thickness=round(0.45 + 0.50 * min(1.0, nonzero_dist.size / 1000.0), 2),
            curve_characteristics=round(0.35 + 0.55 * min(1.0, len(turning_angles) / 50.0), 2),
            shape_variation=round(0.30 + 0.60 * sample_conf, 2),
            word_alignment=round(0.30 + 0.60 * line_conf, 2),
            loop_roundness=round(0.30 + 0.60 * min(1.0, len(loop_vals) / 20.0), 2),
            connection_frequency=round(0.30 + 0.60 * min(1.0, total_within_word_pairs / 25.0), 2),
        )
        conf_vals = list(conf.model_dump().values())
        overall = round(float(sum(conf_vals) / len(conf_vals)), 3)

        notes = [
            f"Analyzed {n_c} segmented character region(s) across {n_w} word(s) and {n_l} line(s).",
            "Centerline strokes are geometrically inferred from static sample skeletons; original pen order is not directly observable.",
        ]
        if n_c < 15:
            notes.append("Small sample size (<15 characters); parametric style-adapted fallback will supplement missing glyphs.")

        return HandwritingFeatures(
            char_height_px=round(median_h, 2),
            char_width_px=round(median_w, 2),
            aspect_ratio=round(aspect, 3),
            letter_spacing_ratio=round(letter_spacing, 3),
            word_spacing_ratio=round(word_spacing, 3),
            slant_angle_deg=round(slant_deg, 2),
            baseline_variation_ratio=round(baseline_var, 3),
            ascender_height_ratio=round(ascender_ratio, 3),
            descender_depth_ratio=round(descender_ratio, 3),
            stroke_thickness_px=round(stroke_thick, 2),
            curvature_index=round(curvature_idx, 3),
            shape_variation_index=round(shape_var, 3),
            word_alignment_slope_deg=round(word_align_deg, 2),
            loop_roundness=round(loop_roundness, 3),
            entry_stroke_length_ratio=round(entry_ratio, 3),
            exit_stroke_length_ratio=round(exit_ratio, 3),
            connection_frequency=round(conn_freq, 3),
            writing_rhythm_cv=round(rhythm_cv, 3),
            sample_char_count=n_c,
            sample_word_count=n_w,
            sample_line_count=n_l,
            confidence=conf,
            overall_confidence=overall,
            analysis_notes=notes,
        )
