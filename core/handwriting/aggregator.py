"""Multi-sample handwriting profile aggregation, robust statistics, and coverage reporting."""

from __future__ import annotations

import math
from typing import Iterable

import numpy as np
from pydantic import BaseModel, Field

from core.geometry.strokes import CharacterTemplate
from core.handwriting.cursive import COMMON_LIGATURE_PAIRS, ConnectionPattern
from core.handwriting.features import FeatureConfidence, HandwritingFeatures
from core.handwriting.profile import HandwritingProfile
from core.handwriting.sample_collection import ProcessedSampleOutput

LOWERCASE_SET = tuple("abcdefghijklmnopqrstuvwxyz")
UPPERCASE_SET = tuple("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
DIGITS_SET = tuple("0123456789")
PUNCT_SET = tuple(".,;:!?'-()\"")


class FeatureMetricSpread(BaseModel):
    """Distribution breakdown distinguishing stable central value from spread."""

    weighted_value: float
    std_dev: float
    iqr: float
    min_val: float
    max_val: float
    stability: str = "stable"  # "stable", "natural_variation", or "noisy"


class CharacterCoverageReport(BaseModel):
    """Honest character, variant, and ligature coverage report for a consolidated profile."""

    lowercase_covered: list[str] = Field(default_factory=list)
    lowercase_missing: list[str] = Field(default_factory=list)
    uppercase_covered: list[str] = Field(default_factory=list)
    uppercase_missing: list[str] = Field(default_factory=list)
    digits_covered: list[str] = Field(default_factory=list)
    digits_missing: list[str] = Field(default_factory=list)
    punctuation_covered: list[str] = Field(default_factory=list)
    punctuation_missing: list[str] = Field(default_factory=list)
    ligatures_observed: list[str] = Field(default_factory=list)
    ligatures_missing: list[str] = Field(default_factory=list)
    variant_counts: dict[str, int] = Field(default_factory=dict)
    total_observed_chars: int = 0
    total_variants: int = 0
    coverage_pct: float = 0.0
    fallback_notice: str = ""


def _robust_weighted_stats(values: list[float], weights: list[float], *, noise_tol: float = 0.20) -> FeatureMetricSpread:
    """Compute MAD-trimmed confidence-weighted aggregate so outliers do not skew style."""
    if not values:
        return FeatureMetricSpread(weighted_value=0.0, std_dev=0.0, iqr=0.0, min_val=0.0, max_val=0.0)
    arr = np.asarray(values, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    w = np.maximum(w, 1e-3)

    if arr.size == 1:
        val = float(arr[0])
        return FeatureMetricSpread(
            weighted_value=round(val, 4),
            std_dev=0.0,
            iqr=0.0,
            min_val=round(val, 4),
            max_val=round(val, 4),
            stability="single_sample",
        )

    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med)))
    scale = max(mad * 1.4826, max(abs(med), 1.0) * 0.08)

    # Downweight extreme sample outliers beyond 2.5 robust deviations
    z = np.abs(arr - med) / scale
    outlier_penalty = np.where(z > 2.5, 0.20, 1.0)
    eff_w = w * outlier_penalty
    w_mean = float(np.sum(arr * eff_w) / np.sum(eff_w))

    std = float(np.sqrt(np.sum(eff_w * (arr - w_mean) ** 2) / np.sum(eff_w)))
    q25, q75 = np.percentile(arr, [25, 75])
    iqr = float(q75 - q25)
    rel_spread = std / max(abs(w_mean), 0.1)
    if rel_spread <= noise_tol * 0.65:
        stability = "stable"
    elif rel_spread <= noise_tol * 1.6:
        stability = "natural_variation"
    else:
        stability = "noisy"

    return FeatureMetricSpread(
        weighted_value=round(w_mean, 4),
        std_dev=round(std, 4),
        iqr=round(iqr, 4),
        min_val=round(float(arr.min()), 4),
        max_val=round(float(arr.max()), 4),
        stability=stability,
    )


def _template_signature_distance(a: CharacterTemplate, b: CharacterTemplate) -> float:
    """Measure quick structural difference between two templates for duplicate-variant pruning."""
    w_diff = abs(a.width_norm - b.width_norm)
    h_diff = abs(a.height_norm - b.height_norm)
    s_diff = abs(len(a.strokes) - len(b.strokes)) * 0.15
    len_a = sum(s.length() for s in a.strokes)
    len_b = sum(s.length() for s in b.strokes)
    l_diff = abs(len_a - len_b) * 0.25
    return w_diff + h_diff + s_diff + l_diff


def build_coverage_report(
    templates: dict[str, list[CharacterTemplate]],
    observed_pairs: Iterable[str],
) -> CharacterCoverageReport:
    """Summarize which character classes and ligatures were genuinely observed vs fallback."""
    present = {ch for ch, variants in templates.items() if variants}

    low_cov = [c for c in LOWERCASE_SET if c in present]
    low_miss = [c for c in LOWERCASE_SET if c not in present]
    up_cov = [c for c in UPPERCASE_SET if c in present]
    up_miss = [c for c in UPPERCASE_SET if c not in present]
    dig_cov = [c for c in DIGITS_SET if c in present]
    dig_miss = [c for c in DIGITS_SET if c not in present]
    punc_cov = [c for c in PUNCT_SET if c in present]
    punc_miss = [c for c in PUNCT_SET if c not in present]

    obs_set = {p.lower() for p in observed_pairs}
    lig_obs = [lig for lig in COMMON_LIGATURE_PAIRS if lig in obs_set or lig[:2] in obs_set]
    lig_miss = [lig for lig in COMMON_LIGATURE_PAIRS if lig not in lig_obs]

    all_target = len(LOWERCASE_SET) + len(UPPERCASE_SET) + len(DIGITS_SET) + len(PUNCT_SET)
    covered_target = len(low_cov) + len(up_cov) + len(dig_cov) + len(punc_cov)
    cov_pct = round(100.0 * covered_target / max(1, all_target), 1)
    var_counts = {ch: len(v) for ch, v in sorted(templates.items()) if v}
    total_variants = sum(var_counts.values())

    if covered_target == 0:
        notice = (
            "No sample character templates mapped (missing transcript or unmapped images). "
            "All synthesis glyphs will use style-adapted parametric templates marked as fallback."
        )
    elif low_miss or up_miss:
        sample_miss = "".join((low_miss + up_miss)[:16])
        notice = (
            f"Learned {len(present)} unique glyph character(s) ({total_variants} variant(s)). "
            f"Unobserved characters (e.g. '{sample_miss}'...) are not falsely claimed and will use style-adapted parametric fallback."
        )
    else:
        notice = f"Full core alphabet coverage observed across {total_variants} glyph variants."

    return CharacterCoverageReport(
        lowercase_covered=low_cov,
        lowercase_missing=low_miss,
        uppercase_covered=up_cov,
        uppercase_missing=up_miss,
        digits_covered=dig_cov,
        digits_missing=dig_miss,
        punctuation_covered=punc_cov,
        punctuation_missing=punc_miss,
        ligatures_observed=lig_obs,
        ligatures_missing=lig_miss,
        variant_counts=var_counts,
        total_observed_chars=len(present),
        total_variants=total_variants,
        coverage_pct=cov_pct,
        fallback_notice=notice,
    )


def aggregate_samples_into_profile(
    *,
    name: str,
    sample_outputs: list[ProcessedSampleOutput],
    description: str = "",
) -> tuple[HandwritingProfile, CharacterCoverageReport]:
    """Consolidate multiple processed samples into ONE weighted handwriting profile."""
    active_outputs = [
        out
        for out in sample_outputs
        if out.item.include_in_aggregation
        and out.item.status in {"processed", "low_quality"}
        and out.item.features is not None
    ]

    if not active_outputs:
        empty_cov = build_coverage_report({}, [])
        return (
            HandwritingProfile(
                name=name,
                description=description,
                profile_version=2,
                samples=[out.item.model_dump(mode="json") for out in sample_outputs],
                features=HandwritingFeatures(
                    overall_confidence=0.15,
                    analysis_notes=["No valid active samples available for multi-sample aggregation."],
                ),
                coverage_report=empty_cov.model_dump(mode="json"),
            ),
            empty_cov,
        )

    # Confidence * quality * normalized char-count weight (ignoring raw DPI pixel scale!)
    weights: list[float] = []
    feats_list: list[HandwritingFeatures] = []
    excluded_low_notes: list[str] = []

    for out in sample_outputs:
        if not out.item.include_in_aggregation:
            excluded_low_notes.append(f"Sample '{out.item.original_path}' excluded by user.")
        elif out.item.status == "low_quality":
            excluded_low_notes.append(
                f"Sample '{out.item.original_path}' flagged low_quality (score={out.item.quality_score:.2f}); downweighted."
            )

    for out in active_outputs:
        f = out.item.features
        assert f is not None
        feats_list.append(f)
        char_factor = min(1.5, max(0.25, f.sample_char_count / 30.0))
        q_factor = max(0.15, out.item.quality_score)
        qual_penalty = 0.45 if out.item.status == "low_quality" else 1.0
        weights.append(max(0.05, f.overall_confidence * q_factor * char_factor * qual_penalty))

    # Scale-invariant feature aggregation
    aspect_dist = _robust_weighted_stats([f.aspect_ratio for f in feats_list], weights)
    l_gap_dist = _robust_weighted_stats([f.letter_spacing_ratio for f in feats_list], weights)
    w_gap_dist = _robust_weighted_stats([f.word_spacing_ratio for f in feats_list], weights)
    slant_dist = _robust_weighted_stats([f.slant_angle_deg for f in feats_list], weights, noise_tol=0.35)
    base_var_dist = _robust_weighted_stats([f.baseline_variation_ratio for f in feats_list], weights)
    asc_dist = _robust_weighted_stats([f.ascender_height_ratio for f in feats_list], weights)
    desc_dist = _robust_weighted_stats([f.descender_depth_ratio for f in feats_list], weights)
    curv_dist = _robust_weighted_stats([f.curvature_index for f in feats_list], weights)
    shape_var_dist = _robust_weighted_stats([f.shape_variation_index for f in feats_list], weights)
    align_dist = _robust_weighted_stats([f.word_alignment_slope_deg for f in feats_list], weights)
    loop_dist = _robust_weighted_stats([f.loop_roundness for f in feats_list], weights)
    entry_dist = _robust_weighted_stats([f.entry_stroke_length_ratio for f in feats_list], weights)
    exit_dist = _robust_weighted_stats([f.exit_stroke_length_ratio for f in feats_list], weights)
    conn_dist = _robust_weighted_stats([f.connection_frequency for f in feats_list], weights)
    rhythm_dist = _robust_weighted_stats([f.writing_rhythm_cv for f in feats_list], weights)

    # Normalize stroke thickness proportionally to char_height_px before averaging across resolutions!
    thick_ratios = [f.stroke_thickness_px / max(f.char_height_px, 4.0) for f in feats_list]
    height_dist = _robust_weighted_stats([f.char_height_px for f in feats_list], weights)
    thick_ratio_dist = _robust_weighted_stats(thick_ratios, weights)
    norm_thick_px = float(np.clip(thick_ratio_dist.weighted_value * height_dist.weighted_value, 1.0, 20.0))

    total_chars = sum(f.sample_char_count for f in feats_list)
    total_words = sum(f.sample_word_count for f in feats_list)
    total_lines = sum(f.sample_line_count for f in feats_list)

    def _agg_conf(attr: str, spread: FeatureMetricSpread) -> float:
        base_c = sum(getattr(f.confidence, attr) * w for f, w in zip(feats_list, weights)) / sum(weights)
        sample_bonus = min(0.12, 0.03 * max(0, len(active_outputs) - 1))
        noise_pen = 0.08 if spread.stability == "noisy" else 0.0
        return round(float(np.clip(base_c + sample_bonus - noise_pen, 0.15, 0.99)), 2)

    conf = FeatureConfidence(
        char_height=_agg_conf("char_height", height_dist),
        char_width=_agg_conf("char_width", aspect_dist),
        letter_spacing=_agg_conf("letter_spacing", l_gap_dist),
        word_spacing=_agg_conf("word_spacing", w_gap_dist),
        slant_angle=_agg_conf("slant_angle", slant_dist),
        baseline_variation=_agg_conf("baseline_variation", base_var_dist),
        ascender_height=_agg_conf("ascender_height", asc_dist),
        descender_depth=_agg_conf("descender_depth", desc_dist),
        stroke_thickness=_agg_conf("stroke_thickness", thick_ratio_dist),
        curve_characteristics=_agg_conf("curve_characteristics", curv_dist),
        shape_variation=_agg_conf("shape_variation", shape_var_dist),
        word_alignment=_agg_conf("word_alignment", align_dist),
        loop_roundness=_agg_conf("loop_roundness", loop_dist),
        connection_frequency=_agg_conf("connection_frequency", conn_dist),
    )
    overall_conf = round(float(sum(conf.model_dump().values()) / len(conf.model_dump())), 3)

    distributions = {
        "aspect_ratio": aspect_dist.model_dump(),
        "slant_angle_deg": slant_dist.model_dump(),
        "letter_spacing_ratio": l_gap_dist.model_dump(),
        "word_spacing_ratio": w_gap_dist.model_dump(),
        "baseline_variation_ratio": base_var_dist.model_dump(),
        "ascender_height_ratio": asc_dist.model_dump(),
        "descender_depth_ratio": desc_dist.model_dump(),
        "curvature_index": curv_dist.model_dump(),
        "loop_roundness": loop_dist.model_dump(),
        "connection_frequency": conn_dist.model_dump(),
        "writing_rhythm_cv": rhythm_dist.model_dump(),
    }

    stable_traits = [k for k, v in distributions.items() if v["stability"] == "stable"]
    natural_var_traits = [k for k, v in distributions.items() if v["stability"] == "natural_variation"]
    noisy_traits = [k for k, v in distributions.items() if v["stability"] == "noisy"]

    notes = [
        f"Consolidated {len(active_outputs)} sample(s) ({total_chars} chars, {total_words} words, {total_lines} lines) via confidence-weighted robust aggregation.",
        f"Stable handwriting traits: {', '.join(stable_traits) if stable_traits else 'none yet'}."
        if stable_traits or len(active_outputs) > 1
        else "Single sample mode: inter-sample stability requires >= 2 images.",
    ]
    if natural_var_traits:
        notes.append(f"Natural variation across samples: {', '.join(natural_var_traits)}.")
    if noisy_traits:
        notes.append(f"Higher noise / inconsistency detected in: {', '.join(noisy_traits)}.")
    notes.extend(excluded_low_notes)

    consolidated_features = HandwritingFeatures(
        char_height_px=round(max(2.0, height_dist.weighted_value), 2),
        char_width_px=round(max(2.0, height_dist.weighted_value * aspect_dist.weighted_value), 2),
        aspect_ratio=round(float(np.clip(aspect_dist.weighted_value, 0.2, 2.5)), 3),
        letter_spacing_ratio=round(float(np.clip(l_gap_dist.weighted_value, 0.01, 1.5)), 3),
        word_spacing_ratio=round(float(np.clip(w_gap_dist.weighted_value, 0.15, 2.5)), 3),
        slant_angle_deg=round(float(np.clip(slant_dist.weighted_value, -40.0, 40.0)), 2),
        baseline_variation_ratio=round(float(np.clip(base_var_dist.weighted_value, 0.0, 0.4)), 3),
        ascender_height_ratio=round(float(np.clip(asc_dist.weighted_value, 1.05, 2.8)), 3),
        descender_depth_ratio=round(float(np.clip(desc_dist.weighted_value, 0.08, 1.0)), 3),
        stroke_thickness_px=round(norm_thick_px, 2),
        curvature_index=round(float(np.clip(curv_dist.weighted_value, 0.05, 1.9)), 3),
        shape_variation_index=round(float(np.clip(shape_var_dist.weighted_value, 0.02, 0.9)), 3),
        word_alignment_slope_deg=round(float(np.clip(align_dist.weighted_value, -18.0, 18.0)), 2),
        loop_roundness=round(float(np.clip(loop_dist.weighted_value, 0.1, 0.96)), 3),
        entry_stroke_length_ratio=round(float(np.clip(entry_dist.weighted_value, 0.04, 0.6)), 3),
        exit_stroke_length_ratio=round(float(np.clip(exit_dist.weighted_value, 0.04, 0.6)), 3),
        connection_frequency=round(float(np.clip(conn_dist.weighted_value, 0.05, 0.98)), 3),
        writing_rhythm_cv=round(float(np.clip(rhythm_dist.weighted_value, 0.02, 0.65)), 3),
        sample_char_count=total_chars,
        sample_word_count=total_words,
        sample_line_count=total_lines,
        confidence=conf,
        overall_confidence=overall_conf,
        analysis_notes=notes,
    )

    # Merge templates across all included samples while preserving genuine stylistic variants
    merged_templates: dict[str, list[CharacterTemplate]] = {}
    for out in active_outputs:
        for ch, variants in out.templates.items():
            bucket = merged_templates.setdefault(ch, [])
            for tpl in variants:
                # Keep genuine variants even from different samples up to 8 per char
                if len(bucket) >= 8:
                    continue
                if bucket and len(bucket) >= 5 and min(_template_signature_distance(tpl, ex) for ex in bucket) < 0.03:
                    continue
                bucket.append(
                    tpl.model_copy(
                        update={
                            "variant_index": len(bucket),
                            "source_sample_id": out.item.sample_id,
                        }
                    )
                )

    # Merge observed connection patterns across all included samples
    pair_buckets: dict[str, list[ConnectionPattern]] = {}
    for out in active_outputs:
        for pat in out.connection_patterns:
            pair_buckets.setdefault(pat.sequence.lower(), []).append(pat)

    merged_patterns: list[ConnectionPattern] = []
    for seq, items in sorted(pair_buckets.items()):
        tot_obs = sum(p.observed_count for p in items)
        if tot_obs <= 0:
            continue
        merged_patterns.append(
            ConnectionPattern(
                sequence=seq,
                observed_count=tot_obs,
                connection_probability=round(
                    sum(p.connection_probability * p.observed_count for p in items) / tot_obs, 3
                ),
                avg_gap_norm=round(sum(p.avg_gap_norm * p.observed_count for p in items) / tot_obs, 3),
                bridge_dip_norm=round(sum(p.bridge_dip_norm * p.observed_count for p in items) / tot_obs, 3),
                entry_y_norm=round(sum(p.entry_y_norm * p.observed_count for p in items) / tot_obs, 3),
                exit_y_norm=round(sum(p.exit_y_norm * p.observed_count for p in items) / tot_obs, 3),
                confidence=round(min(0.96, 0.45 + 0.12 * tot_obs), 2),
                is_inferred=True,
            )
        )

    coverage = build_coverage_report(merged_templates, [p.sequence for p in merged_patterns])
    if coverage.fallback_notice:
        consolidated_features.analysis_notes.append(coverage.fallback_notice)

    primary_orig = active_outputs[0].item.original_path
    primary_proc = active_outputs[0].item.processed_path
    joined_transcript = "\n".join(o.item.transcript for o in active_outputs if o.item.transcript.strip())

    profile = HandwritingProfile(
        name=name,
        description=description,
        profile_version=2,
        sample_image_path=primary_orig,
        cleaned_image_path=primary_proc,
        sample_transcript=joined_transcript,
        samples=[out.item.model_dump(mode="json") for out in sample_outputs],
        features=consolidated_features,
        feature_distributions=distributions,
        templates=merged_templates,
        connection_patterns=merged_patterns,
        coverage_report=coverage.model_dump(mode="json"),
    )
    return profile, coverage
