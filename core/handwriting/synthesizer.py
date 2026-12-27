"""Personalized text-to-handwriting trajectory synthesis, layout, and pagination engine."""

from __future__ import annotations

import logging
import math
import random
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from core.document.text_validator import TYPOGRAPHIC_SUGGESTIONS, normalize_unicode_preserve_text
from core.exceptions import SynthesisError
from core.geometry.curves import clean_stroke, smooth_stroke_bezier
from core.geometry.strokes import (
    CharacterTemplate,
    DocumentTrajectories,
    PageTrajectories,
    Point2D,
    VectorStroke,
)
from core.geometry.transforms import transform_stroke
from core.handwriting.cursive import (
    _DIACRITIC_AFTER_STEM_CHARS,
    HumanizationSettings,
    adjust_template_entry_exit_and_shape,
    build_bezier_connection_points,
    should_connect_pair,
    smooth_or_sharpen_stroke,
)
from core.handwriting.page_config import PageConfig
from core.handwriting.profile import HandwritingProfile
from core.handwriting.quality_report import evaluate_synthesis_quality
from ml.inference.pipeline import HandwritingMLInferencePipeline

logger = logging.getLogger(__name__)


class SynthesisConfig(BaseModel):
    """Configurable layout, style variation, and pagination parameters."""

    # Page geometry (defaults fit Anycubic Kobra 2 Neo 148x210mm A5 sheet)
    page_width_mm: float = Field(default=148.0, gt=20.0, le=600.0)
    page_height_mm: float = Field(default=210.0, gt=20.0, le=800.0)
    page_orientation: Literal["portrait", "landscape"] = "portrait"

    margin_left_mm: float = Field(default=12.0, ge=0.0, le=120.0)
    margin_top_mm: float = Field(default=14.0, ge=0.0, le=120.0)
    margin_right_mm: float = Field(default=12.0, ge=0.0, le=120.0)
    margin_bottom_mm: float = Field(default=14.0, ge=0.0, le=120.0)
    max_writing_width_mm: float | None = Field(default=None, gt=10.0)
    max_writing_height_mm: float | None = Field(default=None, gt=10.0)

    # Ruled / unruled paper geometry & scale
    paper_type: Literal["ruled", "unruled"] = "unruled"
    rule_spacing_mm: float = Field(default=8.0, ge=4.0, le=40.0)
    first_baseline_mm: float = Field(default=22.0, ge=5.0, le=200.0)
    baseline_alignment_offset_mm: float = Field(default=0.0, ge=-10.0, le=10.0)
    draw_ruled_lines: bool = False
    allow_ruled_overflow: bool = False
    handwriting_scale_pct: int = Field(default=100, ge=50, le=200)

    # Typography / Handwriting geometry
    writing_size_mm: float = Field(default=5.8, ge=2.0, le=30.0)
    character_spacing_scale: float = Field(default=1.0, ge=0.5, le=2.5)
    word_spacing_scale: float = Field(default=1.0, ge=0.5, le=3.0)
    line_spacing_mm: float = Field(default=10.0, ge=4.0, le=40.0)
    paragraph_spacing_mm: float = Field(default=5.0, ge=0.0, le=40.0)
    writing_speed_mm_min: float = Field(default=3600.0, gt=60.0, le=12000.0)

    # Naturalness & determinism
    natural_variation: float = Field(default=0.35, ge=0.0, le=1.0)
    humanization: HumanizationSettings = Field(default_factory=HumanizationSettings)
    apply_profile_style: bool = True
    use_ml_refinement: bool = True
    seed: int = Field(default=42, ge=0, le=2**31 - 1)

    @classmethod
    def from_page_config(
        cls,
        page_cfg: PageConfig,
        base: "SynthesisConfig | None" = None,
    ) -> "SynthesisConfig":
        """Create a SynthesisConfig synchronized with a confirmed PageConfig."""
        b = base or cls()
        hum = b.humanization.model_copy(update={"handwriting_scale_pct": page_cfg.handwriting_scale_pct})
        return b.model_copy(
            update={
                "page_width_mm": page_cfg.page_width_mm,
                "page_height_mm": page_cfg.page_height_mm,
                "page_orientation": page_cfg.orientation,
                "margin_left_mm": page_cfg.margin_left_mm,
                "margin_top_mm": page_cfg.margin_top_mm,
                "margin_right_mm": page_cfg.margin_right_mm,
                "margin_bottom_mm": page_cfg.margin_bottom_mm,
                "paper_type": page_cfg.paper_type,
                "rule_spacing_mm": page_cfg.rule_spacing_mm,
                "first_baseline_mm": page_cfg.first_baseline_mm,
                "baseline_alignment_offset_mm": page_cfg.baseline_alignment_offset_mm,
                "draw_ruled_lines": page_cfg.draw_ruled_lines,
                "allow_ruled_overflow": page_cfg.allow_ruled_overflow,
                "handwriting_scale_pct": page_cfg.handwriting_scale_pct,
                "writing_size_mm": page_cfg.base_writing_size_mm,
                "humanization": hum,
                "line_spacing_mm": (
                    page_cfg.rule_spacing_mm
                    if page_cfg.paper_type == "ruled"
                    else page_cfg.unruled_line_spacing_mm
                ),
            }
        )

    @model_validator(mode="after")
    def _validate_bounds(self) -> "SynthesisConfig":
        eff_w = self.page_height_mm if self.page_orientation == "landscape" else self.page_width_mm
        eff_h = self.page_width_mm if self.page_orientation == "landscape" else self.page_height_mm
        avail_w = eff_w - self.margin_left_mm - self.margin_right_mm
        avail_h = eff_h - self.margin_top_mm - self.margin_bottom_mm
        if avail_w < 10.0 or avail_h < 10.0:
            raise ValueError("Margins leave less than 10mm of usable writing width or height.")
        return self

    def effective_page_dimensions(self) -> tuple[float, float]:
        if self.page_orientation == "landscape":
            return (self.page_height_mm, self.page_width_mm)
        return (self.page_width_mm, self.page_height_mm)

    def usable_writing_box(self) -> tuple[float, float, float, float]:
        """Return (x_start, y_start, x_end, y_end) inside page coordinates."""
        pw, ph = self.effective_page_dimensions()
        avail_w = pw - self.margin_left_mm - self.margin_right_mm
        avail_h = ph - self.margin_top_mm - self.margin_bottom_mm
        w = min(avail_w, self.max_writing_width_mm) if self.max_writing_width_mm else avail_w
        h = min(avail_h, self.max_writing_height_mm) if self.max_writing_height_mm else avail_h
        return (
            self.margin_left_mm,
            self.margin_top_mm,
            self.margin_left_mm + w,
            self.margin_top_mm + h,
        )


_SECONDARY_STROKE_CHARS: frozenset[str] = frozenset({"f", "i", "j", "t", "T"})


def _eliminate_secondary_strokes(ch: str, char_strokes: list[VectorStroke]) -> list[VectorStroke]:
    """Omit secondary strokes (dots on i/j, crossbars on t/f/T) keeping only the primary stem.

    Uses semantic character identity (never blind coordinate/length filtering).
    Punctuation, symbols, and all other characters are returned untouched.
    """
    if len(char_strokes) <= 1 or ch not in _SECONDARY_STROKE_CHARS:
        return char_strokes
    if ch == "T":
        # Uppercase T template stores crossbar first (y=-1.0) and vertical stem second;
        # always retain the stroke with the largest vertical span (the stem).
        stem = max(char_strokes, key=lambda s: s.bounding_box()[3] - s.bounding_box()[1])
        return [stem]
    # For lowercase f, i, j, t: stroke[0] is the primary stem; stroke[1:] are dot/crossbar.
    return [char_strokes[0]]


class HandwritingSynthesizer:
    """Converts input text into multi-page personalized vector pen trajectories."""

    def __init__(self, ml_pipeline: HandwritingMLInferencePipeline | None = None) -> None:
        self._ml = ml_pipeline

    def synthesize(
        self,
        text: str,
        profile: HandwritingProfile | None = None,
        config: SynthesisConfig | None = None,
    ) -> DocumentTrajectories:
        cfg = config or SynthesisConfig()
        active_profile = profile or HandwritingProfile(name="Default Parametric Style")
        rng = random.Random(cfg.seed)

        normalized = normalize_unicode_preserve_text(text)
        if not normalized.strip():
            raise SynthesisError("Cannot synthesize handwriting from empty text.")

        pw, ph = cfg.effective_page_dimensions()
        x_min, y_min, x_max, y_max = cfg.usable_writing_box()
        usable_w = x_max - x_min

        warnings: list[str] = []
        hum = cfg.humanization
        eff_scale_pct = (
            hum.handwriting_scale_pct
            if ("humanization" in cfg.model_fields_set and "handwriting_scale_pct" not in cfg.model_fields_set)
            else cfg.handwriting_scale_pct
        )
        scale_factor = eff_scale_pct / 100.0
        eff_writing_size = cfg.writing_size_mm * scale_factor
        eff_var = (
            cfg.natural_variation
            if ("natural_variation" in cfg.model_fields_set and "humanization" not in cfg.model_fields_set)
            else (hum.natural_variation_pct / 100.0)
        )
        eff_char_spacing_scale = cfg.character_spacing_scale * (hum.letter_spacing_pct / 100.0)
        eff_word_spacing_scale = cfg.word_spacing_scale * (hum.word_spacing_pct / 100.0)

        # Ruled vs unruled baseline & line-height adaptation
        ruled_baselines: list[float] = []
        if cfg.paper_type == "ruled":
            ry = max(y_min + 2.0, cfg.first_baseline_mm + cfg.baseline_alignment_offset_mm)
            while ry <= y_max - 1.5:
                ruled_baselines.append(round(ry, 3))
                ry += cfg.rule_spacing_mm
            eff_line_spacing = cfg.rule_spacing_mm
            max_ruled_cap = cfg.rule_spacing_mm / 1.38
            if eff_writing_size > max_ruled_cap + 0.05:
                if not cfg.allow_ruled_overflow:
                    warnings.append(
                        f"Ruled paper constraint: handwriting size ({eff_writing_size:.1f} mm at {eff_scale_pct}%) "
                        f"clamped to {max_ruled_cap:.1f} mm to fit {cfg.rule_spacing_mm:.1f} mm ruled lines."
                    )
                    eff_writing_size = max_ruled_cap
                else:
                    warnings.append(
                        f"Ruled paper overflow override active: {eff_writing_size:.1f} mm exceeds "
                        f"{max_ruled_cap:.1f} mm safe fit for {cfg.rule_spacing_mm:.1f} mm spacing."
                    )
            initial_baseline_y = ruled_baselines[0] if ruled_baselines else (y_min + eff_writing_size)
        else:
            eff_line_spacing = (
                max(cfg.line_spacing_mm, eff_writing_size * 1.55)
                if scale_factor > 1.0
                else max(4.0, cfg.line_spacing_mm * max(0.75, scale_factor))
            )
            initial_baseline_y = y_min + eff_writing_size

        # Style scaling derived from profile features + humanization sliders
        features = active_profile.features
        base_aspect = (features.aspect_ratio / 0.62) if cfg.apply_profile_style else 1.0
        base_aspect = max(0.65, min(1.45, base_aspect))
        base_slant = (features.slant_angle_deg if cfg.apply_profile_style else 0.0) + hum.slant_adjustment_deg
        base_slant = max(-35.0, min(35.0, base_slant))
        char_gap_extra = (
            (features.letter_spacing_ratio - 0.14) * eff_writing_size * 0.45
            if cfg.apply_profile_style
            else 0.0
        )
        word_space_mm = (
            eff_writing_size
            * (features.word_spacing_ratio if cfg.apply_profile_style else 0.55)
            * eff_word_spacing_scale
        )
        word_space_mm = max(eff_writing_size * 0.28, word_space_mm)
        line_slope_tan = (
            math.tan(math.radians(features.word_alignment_slope_deg * 0.4))
            if (cfg.apply_profile_style and cfg.paper_type != "ruled")
            else 0.0
        )
        observed_conn_map = active_profile.observed_connection_map()

        # Decompose into explicit pages -> paragraphs -> wrapped lines -> word-level synthesis
        explicit_pages = normalized.split("\f")
        pages: list[PageTrajectories] = []
        ml_used_any = False

        cur_page_strokes: list[VectorStroke] = []
        cur_page_text_lines: list[str] = []
        cur_page_blocks: list[dict[str, Any]] = []
        cur_block_start_idx: int = 0
        cur_block_lines: list[str] = []
        cur_block_origin_y: float | None = None
        cursor_y = initial_baseline_y
        extracted_glyphs_used = 0
        fallback_glyphs_used = 0
        missing_characters: set[str] = set()
        word_seq = 0
        connected_pairs = 0
        total_within_word_pairs = 0
        char_widths_mm: list[float] = []
        word_gaps_mm: list[float] = []
        baseline_jitters_mm: list[float] = []

        def _commit_text_block() -> None:
            nonlocal cur_block_start_idx, cur_block_lines, cur_block_origin_y
            end_idx = len(cur_page_strokes)
            if end_idx > cur_block_start_idx and any(ln.strip() for ln in cur_block_lines):
                cur_page_blocks.append(
                    {
                        "text": "\n".join(cur_block_lines),
                        "start_idx": cur_block_start_idx,
                        "end_idx": end_idx,
                        "anchor_x_mm": round(x_min, 3),
                        "anchor_y_mm": round(
                            cur_block_origin_y
                            if cur_block_origin_y is not None
                            else max(
                                y_min,
                                initial_baseline_y
                                - (eff_writing_size * 0.65 if cfg.paper_type == "ruled" else eff_writing_size),
                            ),
                            3,
                        ),
                    }
                )
            cur_block_start_idx = end_idx
            cur_block_lines = []
            cur_block_origin_y = None

        def _maybe_add_ruled_strokes(target_strokes: list[VectorStroke]) -> tuple[list[VectorStroke], int]:
            if cfg.paper_type == "ruled" and cfg.draw_ruled_lines and ruled_baselines:
                guide_strokes = [
                    VectorStroke(
                        points=[Point2D(x=x_min, y=ry), Point2D(x=x_max, y=ry)],
                        is_pen_down=True,
                        is_inferred=False,
                        is_diagram=True,
                        source="diagram",
                    )
                    for ry in ruled_baselines
                ]
                return [*guide_strokes, *target_strokes], len(guide_strokes)
            return target_strokes, 0

        def _flush_page() -> None:
            nonlocal cur_page_strokes, cur_page_text_lines, cur_page_blocks
            nonlocal cur_block_start_idx, cur_block_lines, cur_block_origin_y, cursor_y
            _commit_text_block()
            final_strokes, guide_offset = _maybe_add_ruled_strokes(cur_page_strokes)
            blocks_shifted = [
                {
                    "text": b["text"],
                    "start_idx": b["start_idx"] + guide_offset,
                    "end_idx": b["end_idx"] + guide_offset,
                    "anchor_x_mm": b.get("anchor_x_mm"),
                    "anchor_y_mm": b.get("anchor_y_mm"),
                }
                for b in cur_page_blocks
            ]
            pages.append(
                PageTrajectories(
                    page_index=len(pages),
                    width_mm=pw,
                    height_mm=ph,
                    margin_left_mm=cfg.margin_left_mm,
                    margin_top_mm=cfg.margin_top_mm,
                    margin_right_mm=cfg.margin_right_mm,
                    margin_bottom_mm=cfg.margin_bottom_mm,
                    strokes=final_strokes,
                    ruled_baselines_mm=list(ruled_baselines),
                    paper_type=cfg.paper_type,
                    text_content="\n".join(cur_page_text_lines),
                    text_blocks_data=blocks_shifted,
                )
            )
            cur_page_strokes = []
            cur_page_text_lines = []
            cur_page_blocks = []
            cur_block_start_idx = 0
            cur_block_lines = []
            cur_block_origin_y = None
            cursor_y = initial_baseline_y

        for ep_idx, page_raw in enumerate(explicit_pages):
            if ep_idx > 0 and (cur_page_strokes or cur_page_text_lines):
                _flush_page()

            paragraphs = page_raw.split("\n")
            has_blank_separators = any(p == "" for p in paragraphs)
            for para_line in paragraphs:
                if para_line == "":
                    _commit_text_block()
                    if cfg.paper_type == "ruled":
                        cursor_y += eff_line_spacing
                    else:
                        cursor_y += cfg.paragraph_spacing_mm * max(0.75, scale_factor)
                    cur_page_text_lines.append("")
                    if cursor_y + eff_writing_size * 0.35 > y_max:
                        _flush_page()
                    continue

                wrapped_lines = self._wrap_line(
                    line_text=para_line,
                    profile=active_profile,
                    max_width_mm=usable_w,
                    writing_size_mm=eff_writing_size,
                    aspect_scale=base_aspect,
                    char_spacing_scale=eff_char_spacing_scale,
                    char_gap_extra=char_gap_extra,
                    word_space_mm=word_space_mm,
                )

                for line_tokens in wrapped_lines:
                    if cursor_y + eff_writing_size * 0.36 > y_max:
                        _flush_page()

                    if cur_block_origin_y is None:
                        cur_block_origin_y = max(
                            y_min,
                            cursor_y - (eff_writing_size * 0.65 if cfg.paper_type == "ruled" else eff_writing_size),
                        )

                    cursor_x = x_min
                    line_text_rendered: list[str] = []
                    wave_phase = rng.uniform(0.0, math.tau)

                    # Segment character tokens cleanly into words vs whitespace gaps
                    chunks: list[tuple[str, str]] = []
                    word_buf: list[str] = []
                    for tok in line_tokens:
                        if tok in {" ", "\t"}:
                            if word_buf:
                                chunks.append(("word", "".join(word_buf)))
                                word_buf.clear()
                            chunks.append(("space" if tok == " " else "tab", tok))
                        else:
                            word_buf.append(tok)
                    if word_buf:
                        chunks.append(("word", "".join(word_buf)))

                    for kind, payload in chunks:
                        if kind == "space":
                            gap_mm = word_space_mm * (1.0 + rng.uniform(-0.08, 0.08) * eff_var)
                            word_gaps_mm.append(gap_mm)
                            cursor_x += gap_mm
                            line_text_rendered.append(" ")
                            continue
                        if kind == "tab":
                            gap_mm = word_space_mm * 3.0
                            word_gaps_mm.append(gap_mm)
                            cursor_x += gap_mm
                            line_text_rendered.append("    ")
                            continue

                        word_str = payload
                        line_text_rendered.append(word_str)
                        word_stats = self._synthesize_word(
                            word=word_str,
                            active_profile=active_profile,
                            observed_conn_map=observed_conn_map,
                            cfg=cfg,
                            hum=hum,
                            rng=rng,
                            cursor_x=cursor_x,
                            cursor_y=cursor_y,
                            x_min=x_min,
                            y_min=y_min,
                            x_max=x_max,
                            y_max=y_max,
                            eff_writing_size=eff_writing_size,
                            eff_var=eff_var,
                            eff_char_spacing_scale=eff_char_spacing_scale,
                            base_aspect=base_aspect,
                            base_slant=base_slant,
                            char_gap_extra=char_gap_extra,
                            line_slope_tan=line_slope_tan,
                            wave_phase=wave_phase,
                        )
                        word_seq += 1
                        wid = f"p{len(pages)}_w{word_seq}"
                        tagged_strokes = [
                            s.model_copy(update={"word_id": wid})
                            for s in word_stats["strokes"]
                        ]
                        cur_page_strokes.extend(tagged_strokes)
                        cursor_x = word_stats["end_x"]
                        extracted_glyphs_used += word_stats["extracted"]
                        fallback_glyphs_used += word_stats["fallback"]
                        missing_characters.update(word_stats["missing_chars"])
                        connected_pairs += word_stats["connected_pairs"]
                        total_within_word_pairs += word_stats["eligible_pairs"]
                        char_widths_mm.extend(word_stats["widths_mm"])
                        baseline_jitters_mm.extend(word_stats["jitters_mm"])
                        if word_stats["ml_used"]:
                            ml_used_any = True

                    rendered_line_text = "".join(line_text_rendered)
                    cur_page_text_lines.append(rendered_line_text)
                    cur_block_lines.append(rendered_line_text)
                    cursor_y += eff_line_spacing

                if not has_blank_separators:
                    _commit_text_block()

        if cur_page_strokes or cur_page_text_lines or not pages:
            _flush_page()

        if self._ml is not None and cfg.use_ml_refinement and not self._ml.is_neural_model_ready:
            warnings.append(self._ml.status_message)
        if fallback_glyphs_used > 0:
            warnings.append(
                f"Glyph coverage: {extracted_glyphs_used} character(s) used sample-extracted templates; "
                f"{fallback_glyphs_used} character(s) used style-adapted parametric glyphs."
            )

        q_report = evaluate_synthesis_quality(
            pages=pages,
            profile_features=features,
            extracted_glyph_count=extracted_glyphs_used,
            inferred_glyph_count=fallback_glyphs_used,
            missing_characters=sorted(missing_characters),
            connected_pairs=connected_pairs,
            total_within_word_pairs=total_within_word_pairs,
            char_widths_mm=char_widths_mm,
            word_gaps_mm=word_gaps_mm,
            baseline_jitters_mm=baseline_jitters_mm,
            target_slant_deg=base_slant,
            eff_writing_size_mm=eff_writing_size,
        )
        warnings.extend(q_report.warnings)

        return DocumentTrajectories(
            pages=pages,
            seed=cfg.seed,
            profile_name=active_profile.name,
            ml_used=ml_used_any,
            warnings=list(dict.fromkeys(warnings)),
            quality_report=q_report.model_dump(mode="json"),
        )

    def _synthesize_word(
        self,
        *,
        word: str,
        active_profile: HandwritingProfile,
        observed_conn_map: dict,
        cfg: SynthesisConfig,
        hum: HumanizationSettings,
        rng: random.Random,
        cursor_x: float,
        cursor_y: float,
        x_min: float,
        y_min: float,
        x_max: float,
        y_max: float,
        eff_writing_size: float,
        eff_var: float,
        eff_char_spacing_scale: float,
        base_aspect: float,
        base_slant: float,
        char_gap_extra: float,
        line_slope_tan: float,
        wave_phase: float,
    ) -> dict:
        """Build connected word-level pen trajectories respecting natural pen lifts."""
        features = active_profile.features
        word_strokes: list[VectorStroke] = []
        active_chain: VectorStroke | None = None
        pending_diacritics: list[VectorStroke] = []

        prev_char: str | None = None
        prev_tpl: CharacterTemplate | None = None
        prev_variant_idx: int | None = None

        extracted_cnt = 0
        fallback_cnt = 0
        missing_chars: set[str] = set()
        connected_pairs = 0
        eligible_pairs = max(0, len(word) - 1)
        widths_mm: list[float] = []
        jitters_mm: list[float] = []
        ml_used_any = False

        baseline_scale = hum.baseline_variation_pct / 100.0
        entry_exit_scale = hum.entry_exit_length_pct / 100.0

        def _flush_chain() -> None:
            nonlocal active_chain, pending_diacritics
            if active_chain is not None:
                sm = smooth_or_sharpen_stroke(active_chain, hum.curve_smoothness_pct)
                word_strokes.extend(self._clamp_strokes_to_box([sm], x_min, y_min, x_max, y_max))
                active_chain = None
            if pending_diacritics:
                for ds in pending_diacritics:
                    sm_d = smooth_or_sharpen_stroke(ds, hum.curve_smoothness_pct)
                    word_strokes.extend(self._clamp_strokes_to_box([sm_d], x_min, y_min, x_max, y_max))
                pending_diacritics = []

        for idx, token in enumerate(word):
            mapped_ch = TYPOGRAPHIC_SUGGESTIONS.get(token, token)
            variants = active_profile.get_templates_for_char(mapped_ch)
            if len(variants) > 1 and prev_char == mapped_ch and prev_variant_idx is not None and eff_var > 0.05:
                alt_pool = [v for v in variants if v.variant_index != prev_variant_idx]
                tpl = rng.choice(alt_pool) if alt_pool else rng.choice(variants)
            else:
                tpl = rng.choice(variants)
            prev_variant_idx = tpl.variant_index

            is_extracted = tpl.source == "extracted"
            if is_extracted:
                extracted_cnt += 1
                scale_y = eff_writing_size * (1.0 + rng.uniform(-0.04, 0.04) * eff_var)
                scale_x = eff_writing_size * (1.0 + rng.uniform(-0.05, 0.05) * eff_var)
                slant = hum.slant_adjustment_deg + rng.uniform(-2.0, 2.0) * eff_var
            else:
                fallback_cnt += 1
                missing_chars.add(mapped_ch)
                scale_y = eff_writing_size * (1.0 + rng.uniform(-0.05, 0.05) * eff_var)
                scale_x = eff_writing_size * base_aspect * (1.0 + rng.uniform(-0.06, 0.06) * eff_var)
                slant = base_slant + rng.uniform(-2.8, 2.8) * eff_var

            widths_mm.append(tpl.width_norm * scale_x)

            rel_x = cursor_x - x_min
            if cfg.paper_type == "ruled":
                jitter_y = max(
                    -eff_writing_size * 0.04,
                    min(eff_writing_size * 0.04, rng.gauss(0.0, 0.06 * eff_var * baseline_scale)),
                )
            else:
                wave_y = math.sin(rel_x * 0.08 + wave_phase) * 0.30 * baseline_scale
                jitter_y = (
                    rng.gauss(0.0, 0.14 * eff_var * baseline_scale)
                    + wave_y * (0.4 + 0.6 * eff_var)
                    + rel_x * line_slope_tan * 0.15
                )
                jitter_y = max(-eff_writing_size * 0.20, min(eff_writing_size * 0.20, jitter_y))
            jitters_mm.append(jitter_y)

            base_strokes = adjust_template_entry_exit_and_shape(
                tpl.strokes,
                mapped_ch,
                entry_exit_scale=entry_exit_scale,
                loop_style_pct=hum.loop_style_pct,
                letter_curvature_pct=hum.letter_curvature_pct,
                rng=rng,
                variation_ratio=eff_var,
            )
            if self._ml is not None and cfg.use_ml_refinement and self._ml.is_neural_model_ready:
                ml_res = self._ml.refine_strokes(base_strokes, features, enabled=True)
                if ml_res.used_neural_model:
                    base_strokes = ml_res.strokes
                    ml_used_any = True

            char_strokes: list[VectorStroke] = []
            for s in base_strokes:
                ts = transform_stroke(
                    s,
                    scale_x=scale_x,
                    scale_y=scale_y,
                    slant_deg=slant,
                    translate_x=cursor_x,
                    translate_y=cursor_y,
                    baseline_jitter_y=jitter_y,
                )
                if eff_var > 0.05:
                    ts = self._apply_organic_micro_variation(ts, rng, eff_var * 0.09)
                cleaned = clean_stroke(ts, min_distance=0.02)
                if cleaned is not None:
                    char_strokes.append(cleaned)

            if hum.omit_secondary_strokes and char_strokes:
                char_strokes = _eliminate_secondary_strokes(mapped_ch, char_strokes)

            do_connect = False
            conn_pattern = None
            if prev_char is not None and prev_tpl is not None and char_strokes and active_chain is not None:
                ok_conn, conn_pattern = should_connect_pair(
                    prev_char,
                    mapped_ch,
                    prev_tpl,
                    tpl,
                    word,
                    idx,
                    cursive_pct=hum.cursive_connection_pct,
                    profile_conn_freq=features.connection_frequency if cfg.apply_profile_style else 0.55,
                    observed_patterns=observed_conn_map,
                    rng=rng,
                )
                if ok_conn and active_chain.points:
                    gap_dist = active_chain.points[-1].distance_to(char_strokes[0].points[0])
                    if gap_dist <= eff_writing_size * 2.1:
                        do_connect = True

            if char_strokes:
                has_diacritics = mapped_ch in _DIACRITIC_AFTER_STEM_CHARS and len(char_strokes) > 1
                entry_stroke = char_strokes[0]
                if do_connect and active_chain is not None:
                    connected_pairs += 1
                    bridge_pts = build_bezier_connection_points(
                        active_chain.points[-1],
                        entry_stroke.points[0],
                        baseline_y=cursor_y,
                        size_mm=eff_writing_size,
                        curvature_pct=hum.letter_curvature_pct,
                        smoothness_pct=hum.curve_smoothness_pct,
                        pattern=conn_pattern,
                        rng=rng,
                        variation_ratio=eff_var,
                    )
                    combined_pts = [*active_chain.points, *bridge_pts[1:-1], *entry_stroke.points]
                    active_chain = VectorStroke(
                        points=combined_pts,
                        is_pen_down=True,
                        is_inferred=True,
                        source="synthesized",
                    )
                    if has_diacritics:
                        pending_diacritics.extend(char_strokes[1:])
                    elif len(char_strokes) > 1:
                        # Internal pen lift inside multi-stroke glyph, keep final stroke open for next char
                        _flush_chain()
                        for mid_s in char_strokes[1:-1]:
                            sm_m = smooth_or_sharpen_stroke(mid_s, hum.curve_smoothness_pct)
                            word_strokes.extend(self._clamp_strokes_to_box([sm_m], x_min, y_min, x_max, y_max))
                        active_chain = char_strokes[-1]
                else:
                    _flush_chain()
                    if has_diacritics:
                        active_chain = char_strokes[0]
                        pending_diacritics.extend(char_strokes[1:])
                    elif len(char_strokes) == 1:
                        active_chain = char_strokes[0]
                    else:
                        for pre_s in char_strokes[:-1]:
                            sm_p = smooth_or_sharpen_stroke(pre_s, hum.curve_smoothness_pct)
                            word_strokes.extend(self._clamp_strokes_to_box([sm_p], x_min, y_min, x_max, y_max))
                        active_chain = char_strokes[-1]

            adv = (tpl.advance_width * scale_x * eff_char_spacing_scale) + char_gap_extra
            cursor_x += max(eff_writing_size * 0.16, adv)
            prev_char = mapped_ch
            prev_tpl = tpl

        _flush_chain()
        return {
            "strokes": word_strokes,
            "end_x": cursor_x,
            "extracted": extracted_cnt,
            "fallback": fallback_cnt,
            "missing_chars": missing_chars,
            "connected_pairs": connected_pairs,
            "eligible_pairs": eligible_pairs,
            "widths_mm": widths_mm,
            "jitters_mm": jitters_mm,
            "ml_used": ml_used_any,
        }

    def _estimate_char_advance(
        self,
        ch: str,
        profile: HandwritingProfile,
        writing_size_mm: float,
        aspect_scale: float,
        char_spacing_scale: float,
        char_gap_extra: float,
        word_space_mm: float,
    ) -> float:
        if ch == " ":
            return word_space_mm
        if ch == "\t":
            return word_space_mm * 3.0
        mapped = TYPOGRAPHIC_SUGGESTIONS.get(ch, ch)
        tpl = profile.get_templates_for_char(mapped)[0]
        return max(
            writing_size_mm * 0.18,
            tpl.advance_width * writing_size_mm * aspect_scale * char_spacing_scale + char_gap_extra,
        )

    def _wrap_line(
        self,
        *,
        line_text: str,
        profile: HandwritingProfile,
        max_width_mm: float,
        writing_size_mm: float,
        aspect_scale: float,
        char_spacing_scale: float,
        char_gap_extra: float,
        word_space_mm: float,
    ) -> list[list[str]]:
        """Word-wrap text strictly inside `max_width_mm`, splitting oversized words if necessary."""
        lines: list[list[str]] = []
        current_line: list[str] = []
        current_w = 0.0

        # Split preserving spaces and tabs cleanly
        tokens: list[str] = []
        buf: list[str] = []
        for ch in line_text:
            if ch in {" ", "\t"}:
                if buf:
                    tokens.append("".join(buf))
                    buf.clear()
                tokens.append(ch)
            else:
                buf.append(ch)
        if buf:
            tokens.append("".join(buf))

        for tok in tokens:
            if tok in {" ", "\t"}:
                adv = word_space_mm if tok == " " else word_space_mm * 3.0
                if current_line and current_w + adv <= max_width_mm:
                    current_line.append(tok)
                    current_w += adv
                continue

            word_w = sum(
                self._estimate_char_advance(
                    c, profile, writing_size_mm, aspect_scale, char_spacing_scale, char_gap_extra, word_space_mm
                )
                for c in tok
            )
            if current_line and current_w + word_w <= max_width_mm:
                current_line.extend(list(tok))
                current_w += word_w
            elif not current_line and word_w <= max_width_mm:
                current_line.extend(list(tok))
                current_w += word_w
            else:
                # Start a new line; if a single word exceeds max_width_mm, wrap mid-word
                if current_line:
                    lines.append(current_line)
                    current_line = []
                    current_w = 0.0
                for ch in tok:
                    cw = self._estimate_char_advance(
                        ch, profile, writing_size_mm, aspect_scale, char_spacing_scale, char_gap_extra, word_space_mm
                    )
                    if current_line and current_w + cw > max_width_mm:
                        lines.append(current_line)
                        current_line = [ch]
                        current_w = cw
                    else:
                        current_line.append(ch)
                        current_w += cw

        if current_line:
            lines.append(current_line)
        if not lines:
            lines.append([])
        return lines

    def _apply_organic_micro_variation(
        self,
        stroke: VectorStroke,
        rng: random.Random,
        amplitude_mm: float,
    ) -> VectorStroke:
        if len(stroke.points) < 3 or amplitude_mm <= 0:
            return stroke
        pts = [stroke.points[0]]
        for pt in stroke.points[1:-1]:
            pts.append(
                Point2D(
                    x=pt.x + rng.uniform(-amplitude_mm, amplitude_mm),
                    y=pt.y + rng.uniform(-amplitude_mm, amplitude_mm),
                )
            )
        pts.append(stroke.points[-1])
        return smooth_stroke_bezier(
            VectorStroke(
                points=pts,
                is_pen_down=stroke.is_pen_down,
                is_inferred=stroke.is_inferred,
                source="synthesized",
            ),
            samples_per_segment=2,
        )

    def _clamp_strokes_to_box(
        self,
        strokes: list[VectorStroke],
        x_min: float,
        y_min: float,
        x_max: float,
        y_max: float,
    ) -> list[VectorStroke]:
        clamped: list[VectorStroke] = []
        for s in strokes:
            pts = [
                Point2D(
                    x=max(x_min, min(x_max, pt.x)),
                    y=max(y_min, min(y_max, pt.y)),
                )
                for pt in s.points
            ]
            if len(pts) >= 2:
                clamped.append(
                    VectorStroke(
                        points=pts,
                        is_pen_down=s.is_pen_down,
                        is_inferred=s.is_inferred,
                        source=s.source,
                    )
                )
        return clamped

    def synthesize_semantic_block(
        self,
        text: str,
        *,
        origin_x_mm: float,
        origin_y_mm: float,
        max_width_mm: float,
        block_kind: str = "paragraph",
        formatting: Any | None = None,
        profile: HandwritingProfile | None = None,
        config: SynthesisConfig | None = None,
        ruled_baselines_mm: list[float] | None = None,
    ) -> tuple[list[VectorStroke], Any, dict[str, Any]]:
        """Synthesize a single formatted semantic block incrementally in the active handwriting style.

        Preserves learned glyphs, cursive connections, humanization sliders, and slant while honoring
        bold, italic, underline, strikethrough, font size, alignment, line spacing, indent, blockquote,
        and headings. Never replaces handwriting with computer fonts.
        """
        from core.diagram.diagram_models import BBox, SemanticTextFormat, compute_strokes_bbox

        cfg = config or SynthesisConfig()
        active_profile = profile or HandwritingProfile(name="Default Parametric Style")
        fmt = (
            formatting
            if isinstance(formatting, SemanticTextFormat)
            else SemanticTextFormat.model_validate(formatting or {})
        )
        normalized = normalize_unicode_preserve_text(text)
        if not normalized.strip():
            raise SynthesisError("Cannot synthesize handwriting from empty block text.")

        hum = cfg.humanization
        eff_scale_pct = (
            hum.handwriting_scale_pct
            if ("humanization" in cfg.model_fields_set and "handwriting_scale_pct" not in cfg.model_fields_set)
            else cfg.handwriting_scale_pct
        )
        scale_factor = eff_scale_pct / 100.0
        base_size = fmt.font_size_mm if fmt.font_size_mm is not None else cfg.writing_size_mm
        if block_kind == "heading" or fmt.heading_level == 1:
            base_size = base_size * 1.24 if fmt.font_size_mm is None else fmt.font_size_mm
        elif block_kind == "subheading" or fmt.heading_level >= 2:
            base_size = base_size * 1.12 if fmt.font_size_mm is None else fmt.font_size_mm
        eff_writing_size = max(2.2, min(28.0, base_size * scale_factor))

        indent = fmt.indent_mm + (fmt.list_level * 6.0) + (7.5 if (block_kind == "blockquote" or fmt.blockquote) else 0.0)
        indent = min(max(0.0, indent), max(0.0, max_width_mm - 20.0))
        x_start = origin_x_mm + indent
        avail_w = max(16.0, max_width_mm - indent)
        x_end = x_start + avail_w

        eff_var = (
            cfg.natural_variation
            if ("natural_variation" in cfg.model_fields_set and "humanization" not in cfg.model_fields_set)
            else (hum.natural_variation_pct / 100.0)
        )
        eff_char_spacing_scale = cfg.character_spacing_scale * (hum.letter_spacing_pct / 100.0)
        eff_word_spacing_scale = cfg.word_spacing_scale * (hum.word_spacing_pct / 100.0)
        features = active_profile.features
        base_aspect = max(0.65, min(1.45, (features.aspect_ratio / 0.62) if cfg.apply_profile_style else 1.0))
        italic_extra = 6.5 if fmt.italic else 0.0
        base_slant = (features.slant_angle_deg if cfg.apply_profile_style else 0.0) + hum.slant_adjustment_deg + italic_extra
        base_slant = max(-35.0, min(35.0, base_slant))
        char_gap_extra = (features.letter_spacing_ratio - 0.14) * eff_writing_size * 0.45 if cfg.apply_profile_style else 0.0
        word_space_mm = max(
            eff_writing_size * 0.28,
            eff_writing_size * (features.word_spacing_ratio if cfg.apply_profile_style else 0.55) * eff_word_spacing_scale,
        )
        line_slope_tan = (
            math.tan(math.radians(features.word_alignment_slope_deg * 0.4))
            if (cfg.apply_profile_style and cfg.paper_type != "ruled")
            else 0.0
        )
        observed_conn_map = active_profile.observed_connection_map()

        line_step = (
            cfg.rule_spacing_mm
            if cfg.paper_type == "ruled"
            else max(4.2, cfg.line_spacing_mm * max(0.75, scale_factor) * fmt.line_spacing_scale)
        )
        if fmt.font_size_mm is not None and cfg.paper_type != "ruled":
            line_step = max(line_step, eff_writing_size * 1.48 * fmt.line_spacing_scale)

        rng = random.Random(cfg.seed)
        all_strokes: list[VectorStroke] = []
        line_bboxes: list[tuple[float, float, float]] = []

        first_line_y = origin_y_mm + eff_writing_size
        if cfg.paper_type == "ruled" and ruled_baselines_mm:
            cands = [ry for ry in ruled_baselines_mm if ry >= origin_y_mm + eff_writing_size * 0.45]
            if cands:
                first_line_y = cands[0]

        cursor_y = first_line_y
        para_lines = [ln for ln in normalized.split("\n")]
        ml_used_any = False

        for para_idx, raw_line in enumerate(para_lines):
            if not raw_line.strip():
                cursor_y += line_step * 0.75
                continue
            wrapped = self._wrap_line(
                line_text=raw_line,
                profile=active_profile,
                max_width_mm=avail_w,
                writing_size_mm=eff_writing_size,
                aspect_scale=base_aspect,
                char_spacing_scale=eff_char_spacing_scale,
                char_gap_extra=char_gap_extra,
                word_space_mm=word_space_mm,
            )
            for tokens in wrapped:
                chunks: list[tuple[str, str]] = []
                cur_w_chars: list[str] = []
                for tk in tokens:
                    if tk in {" ", "\t"}:
                        if cur_w_chars:
                            chunks.append(("word", "".join(cur_w_chars)))
                            cur_w_chars.clear()
                        chunks.append(("space", tk))
                    else:
                        cur_w_chars.append(tk)
                if cur_w_chars:
                    chunks.append(("word", "".join(cur_w_chars)))

                line_strokes: list[VectorStroke] = []
                cx = x_start
                wave_phase = rng.uniform(0.0, math.tau)
                for ckind, cval in chunks:
                    if ckind == "space":
                        adv_sp = word_space_mm * (3.0 if cval == "\t" else 1.0)
                        adv_sp *= rng.uniform(max(0.75, 1.0 - eff_var * 0.12), min(1.25, 1.0 + eff_var * 0.12))
                        cx += adv_sp
                        continue
                    wres = self._synthesize_word(
                        word=cval,
                        active_profile=active_profile,
                        observed_conn_map=observed_conn_map,
                        cfg=cfg,
                        hum=hum,
                        rng=rng,
                        cursor_x=cx,
                        cursor_y=cursor_y,
                        x_min=x_start,
                        y_min=max(cfg.margin_top_mm, origin_y_mm - eff_writing_size * 0.5),
                        x_max=x_end,
                        y_max=origin_y_mm + 2000.0,
                        eff_writing_size=eff_writing_size,
                        eff_var=eff_var,
                        eff_char_spacing_scale=eff_char_spacing_scale,
                        base_aspect=base_aspect,
                        base_slant=base_slant,
                        char_gap_extra=char_gap_extra,
                        line_slope_tan=line_slope_tan,
                        wave_phase=wave_phase,
                    )
                    line_strokes.extend(wres["strokes"])
                    cx = max(cx + eff_writing_size * 0.2, float(wres["end_x"]))
                    ml_used_any = ml_used_any or bool(wres.get("ml_used", False))

                # Horizontal alignment adjustment for this line
                if line_strokes and fmt.alignment in {"center", "right"}:
                    lx0 = min(p.x for s in line_strokes for p in s.points)
                    lx1 = max(p.x for s in line_strokes for p in s.points)
                    lw = lx1 - lx0
                    shift_x = ((avail_w - lw) * 0.5) if fmt.alignment == "center" else max(0.0, avail_w - lw)
                    if abs(shift_x) > 0.05:
                        line_strokes = [
                            s.model_copy(
                                update={"points": [Point2D(x=p.x + shift_x, y=p.y) for p in s.points]}
                            )
                            for s in line_strokes
                        ]
                        cx += shift_x
                        line_x0 = lx0 + shift_x
                    else:
                        line_x0 = lx0
                    line_x1 = max(p.x for s in line_strokes for p in s.points)
                elif line_strokes:
                    line_x0 = min(p.x for s in line_strokes for p in s.points)
                    line_x1 = max(p.x for s in line_strokes for p in s.points)
                else:
                    line_x0, line_x1 = x_start, cx

                if line_strokes:
                    all_strokes.extend(line_strokes)
                    if fmt.bold:
                        for s in line_strokes:
                            all_strokes.append(
                                s.model_copy(
                                    update={"points": [Point2D(x=p.x + 0.14, y=p.y + 0.06) for p in s.points]}
                                )
                            )
                    if fmt.underline:
                        uy = cursor_y + eff_writing_size * 0.24
                        all_strokes.append(
                            VectorStroke(
                                points=[Point2D(x=line_x0, y=uy), Point2D(x=line_x1, y=uy + rng.uniform(-0.1, 0.1))],
                                is_pen_down=True,
                                is_inferred=True,
                                source="synthesized",
                            )
                        )
                    if fmt.strikethrough:
                        sy = cursor_y - eff_writing_size * 0.34
                        all_strokes.append(
                            VectorStroke(
                                points=[Point2D(x=line_x0, y=sy), Point2D(x=line_x1, y=sy)],
                                is_pen_down=True,
                                is_inferred=True,
                                source="synthesized",
                            )
                        )
                    line_bboxes.append((line_x0, line_x1, cursor_y))

                # Step vertically cleanly (aligning to ruled lines if ruled)
                if cfg.paper_type == "ruled" and ruled_baselines_mm:
                    next_rules = [ry for ry in ruled_baselines_mm if ry > cursor_y + 0.5]
                    cursor_y = next_rules[0] if next_rules else (cursor_y + line_step)
                else:
                    cursor_y += line_step

        if (block_kind == "blockquote" or fmt.blockquote) and line_bboxes:
            bar_x = origin_x_mm + max(2.0, indent - 3.5)
            by0 = max(origin_y_mm, line_bboxes[0][2] - eff_writing_size)
            by1 = line_bboxes[-1][2] + eff_writing_size * 0.25
            all_strokes.insert(
                0,
                VectorStroke(
                    points=[Point2D(x=bar_x, y=by0), Point2D(x=bar_x, y=by1)],
                    is_pen_down=True,
                    is_inferred=True,
                    source="synthesized",
                ),
            )

        fallback_box = BBox(
            x0=origin_x_mm,
            y0=origin_y_mm,
            x1=origin_x_mm + max(20.0, avail_w * 0.4),
            y1=max(origin_y_mm + eff_writing_size * 1.2, cursor_y),
        )
        tight_box = compute_strokes_bbox(all_strokes, fallback=fallback_box)
        return (
            all_strokes,
            tight_box,
            {
                "ml_used": ml_used_any,
                "eff_writing_size": eff_writing_size,
                "line_count": len(line_bboxes),
            },
        )
