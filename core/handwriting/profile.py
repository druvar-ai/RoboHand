"""Handwriting profile persistence and reusable character template repository."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from core.geometry.strokes import CharacterTemplate
from core.handwriting.cursive import ConnectionPattern
from core.handwriting.features import HandwritingFeatures
from core.handwriting.glyph_library import compute_template_anchors, get_parametric_template
from core.handwriting.segmentation import SegmentedCharacter
from core.security import atomic_write_text


class HandwritingProfile(BaseModel):
    """Complete reusable handwriting style profile including consolidated multi-sample features & templates."""

    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    profile_version: int = 2
    sample_image_path: str | None = None
    cleaned_image_path: str | None = None
    sample_transcript: str = ""
    samples: list[dict[str, Any]] = Field(default_factory=list)
    features: HandwritingFeatures = Field(default_factory=HandwritingFeatures)
    feature_distributions: dict[str, Any] = Field(default_factory=dict)
    templates: dict[str, list[CharacterTemplate]] = Field(default_factory=dict)
    connection_patterns: list[ConnectionPattern] = Field(default_factory=list)
    coverage_report: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def get_templates_for_char(self, ch: str) -> list[CharacterTemplate]:
        """Return extracted user templates for `ch`, or a style-adapted parametric template."""
        if ch in self.templates and self.templates[ch]:
            return self.templates[ch]
        return [get_parametric_template(ch)]

    def has_extracted_char(self, ch: str) -> bool:
        return bool(self.templates.get(ch))

    def observed_connection_map(self) -> dict[str, ConnectionPattern]:
        return {p.sequence.lower(): p for p in self.connection_patterns}

    def total_template_count(self) -> int:
        return sum(len(v) for v in self.templates.values())

    def flat_template_dicts(self) -> list[dict]:
        items: list[dict] = []
        for ch, variants in self.templates.items():
            for tpl in variants:
                items.append(
                    {
                        "character": ch,
                        "variant_index": tpl.variant_index,
                        "stroke_count": len(tpl.strokes),
                        "width_norm": tpl.width_norm,
                        "height_norm": tpl.height_norm,
                        "confidence": tpl.confidence,
                        "is_inferred": tpl.is_inferred,
                        "strokes": [s.model_dump() for s in tpl.strokes],
                    }
                )
        return items

    def save_json(self, path: Path) -> Path:
        return atomic_write_text(path, self.model_dump_json(indent=2))

    @classmethod
    def load_json(cls, path: Path) -> "HandwritingProfile":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.model_validate(raw)


def map_segmented_chars_to_templates(
    segmented_chars: list[SegmentedCharacter],
    transcript: str = "",
    *,
    sample_id: str | None = None,
    max_variants_per_char: int = 8,
) -> dict[str, list[CharacterTemplate]]:
    """Build a CharacterTemplate repository from segmented characters and optional transcript.

    Aligns word-by-word when word counts match so a segmentation split/merge in one word
    does not shift character labels across subsequent words. Falls back to sequential
    character mapping if word counts differ.
    """
    templates: dict[str, list[CharacterTemplate]] = {}
    words_txt = [w for w in transcript.split() if w]
    if not words_txt or not segmented_chars:
        return templates

    # Group segmented characters into ordered words by (line_index, word_index)
    word_groups: list[list[SegmentedCharacter]] = []
    seen_keys: dict[tuple[int, int], int] = {}
    for ch in segmented_chars:
        key = (ch.line_index, ch.word_index)
        if key not in seen_keys:
            seen_keys[key] = len(word_groups)
            word_groups.append([])
        word_groups[seen_keys[key]].append(ch)

    def _add_mapping(label: str, seg: SegmentedCharacter) -> None:
        variants = templates.setdefault(label, [])
        if len(variants) >= max_variants_per_char:
            return
        ep, xp, et, xt, e_ok, x_ok = compute_template_anchors(label, seg.strokes)
        variants.append(
            CharacterTemplate(
                character=label,
                variant_index=len(variants),
                strokes=seg.strokes,
                width_norm=max(0.12, seg.width_norm),
                height_norm=max(0.25, seg.height_norm),
                advance_width=max(0.22, seg.width_norm + 0.10),
                confidence=seg.confidence,
                is_inferred=True,
                source="extracted",
                source_sample_id=sample_id,
                entry_point=seg.entry_point or ep,
                exit_point=seg.exit_point or xp,
                entry_tangent=seg.entry_tangent if seg.entry_point else et,
                exit_tangent=seg.exit_tangent if seg.exit_point else xt,
                entry_compatible=e_ok,
                exit_compatible=x_ok,
                loop_roundness=getattr(seg, "loop_roundness", 0.5),
            )
        )

    if len(word_groups) == len(words_txt):
        for w_str, seg_list in zip(words_txt, word_groups):
            if len(w_str) == len(seg_list):
                for ch_lbl, seg in zip(w_str, seg_list):
                    _add_mapping(ch_lbl, seg)
            else:
                limit = min(len(w_str), len(seg_list))
                for i in range(limit):
                    _add_mapping(w_str[i], seg_list[i])
    else:
        clean_chars = [c for c in transcript if not c.isspace()]
        limit = min(len(clean_chars), len(segmented_chars))
        for idx in range(limit):
            _add_mapping(clean_chars[idx], segmented_chars[idx])

    return templates


def extract_connection_patterns_from_segments(
    segmented_chars: list[SegmentedCharacter],
    transcript: str = "",
) -> list[ConnectionPattern]:
    """Extract observed character-pair connection statistics from word-aligned segmented glyphs."""
    words_txt = [w for w in transcript.split() if w]
    if not words_txt or not segmented_chars:
        return []

    word_groups: list[list[SegmentedCharacter]] = []
    seen_keys: dict[tuple[int, int], int] = {}
    for ch in segmented_chars:
        key = (ch.line_index, ch.word_index)
        if key not in seen_keys:
            seen_keys[key] = len(word_groups)
            word_groups.append([])
        word_groups[seen_keys[key]].append(ch)

    if len(word_groups) != len(words_txt):
        return []

    pair_obs: dict[str, list[tuple[float, bool, float, float]]] = {}
    for w_str, segs in zip(words_txt, word_groups):
        if len(w_str) != len(segs) or len(w_str) < 2:
            continue
        segs_sorted = sorted(segs, key=lambda s: s.bbox[0])
        for i in range(len(w_str) - 1):
            c1, c2 = w_str[i], w_str[i + 1]
            if not (c1.isalpha() and c2.isalpha()):
                continue
            s1, s2 = segs_sorted[i], segs_sorted[i + 1]
            ref_h = max(8.0, float((s1.bbox[3] + s2.bbox[3]) * 0.5))
            gap_norm = (s2.bbox[0] - (s1.bbox[0] + s1.bbox[2])) / ref_h
            is_connected = gap_norm <= 0.08
            exit_y = s1.exit_point.y if s1.exit_point else -0.04
            entry_y = s2.entry_point.y if s2.entry_point else -0.06
            pair = (c1 + c2).lower()
            pair_obs.setdefault(pair, []).append((gap_norm, is_connected, entry_y, exit_y))

    patterns: list[ConnectionPattern] = []
    for pair, obs in sorted(pair_obs.items()):
        cnt = len(obs)
        conn_prob = sum(1 for _, c, _, _ in obs if c) / cnt
        avg_gap = sum(g for g, _, _, _ in obs) / cnt
        avg_ey = sum(ey for _, _, ey, _ in obs) / cnt
        avg_xy = sum(xy for _, _, _, xy in obs) / cnt
        patterns.append(
            ConnectionPattern(
                sequence=pair,
                observed_count=cnt,
                connection_probability=round(float(max(0.15, min(0.96, 0.35 + 0.6 * conn_prob))), 3),
                avg_gap_norm=round(float(max(-0.2, min(0.6, avg_gap))), 3),
                bridge_dip_norm=round(float(max(-0.15, min(0.15, (avg_ey - avg_xy) * 0.35 + 0.03))), 3),
                entry_y_norm=round(float(max(-0.9, min(0.35, avg_ey))), 3),
                exit_y_norm=round(float(max(-0.9, min(0.35, avg_xy))), 3),
                confidence=round(min(0.95, 0.45 + 0.15 * cnt), 2),
                is_inferred=True,  # static image connections remain inferred transitions
            )
        )
    return patterns
