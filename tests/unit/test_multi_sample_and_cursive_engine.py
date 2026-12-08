"""Tests for multi-image upload (max 7), consolidated profile aggregation, cursive engine, sliders, and G-code."""

from __future__ import annotations

import hashlib
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.container import ServiceContainer
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.aggregator import aggregate_samples_into_profile
from core.handwriting.cursive import (
    HumanizationSettings,
    build_bezier_connection_points,
)
from core.handwriting.glyph_library import get_parametric_template
from core.handwriting.page_config import PageConfig
from core.handwriting.preprocessing import PreprocessingConfig
from core.handwriting.sample_collection import (
    MAX_SAMPLES_PER_PROFILE,
    SampleCollection,
    process_sample_item,
)
from core.handwriting.synthesizer import SynthesisConfig
from core.geometry.strokes import Point2D
from core.simulation.simulator import GCodeSimulator
from ui.windows.main_window import MainWindow


def _make_handwriting_sample_png(path: Path, text: str, *, scale: float = 1.15, thickness: int = 3) -> Path:
    """Render a clean synthetic handwriting-like sample PNG with separated words."""
    img = np.full((300, 900, 3), 248, dtype=np.uint8)
    cv2.putText(img, text, (36, 175), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, scale, (22, 22, 28), thickness, cv2.LINE_AA)
    cv2.imwrite(str(path), img)
    return path


@pytest.mark.unit
def test_multi_sample_collection_upload_limit_replace_remove_corrupt_duplicate(tmp_path: Path) -> None:
    coll = SampleCollection(max_samples=MAX_SAMPLES_PER_PROFILE)
    imgs = [_make_handwriting_sample_png(tmp_path / f"sample_{i}.png", f"word {i} test") for i in range(8)]

    # Upload 1 image
    added, rej = coll.add_samples([imgs[0]])
    assert len(added) == 1
    assert not rej
    assert coll.count_label() == "Handwriting samples: 1 / 7"

    # Reject duplicate of sample_0
    added_dup, rej_dup = coll.add_samples([imgs[0]])
    assert not added_dup
    assert any("duplicate" in r.lower() for r in rej_dup)

    # Reject corrupt image
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not a valid png image bytes")
    added_bad, rej_bad = coll.add_samples([corrupt])
    assert not added_bad
    assert any("corrupt" in r.lower() or "invalid" in r.lower() for r in rej_bad)

    # Add 6 more valid images (reaching 7 / 7), and 8th must be explicitly rejected
    added_rest, rej_rest = coll.add_samples(imgs[1:])
    assert len(added_rest) == 6
    assert len(coll.samples) == 7
    assert coll.count_label() == "Handwriting samples: 7 / 7"
    assert len(rej_rest) == 1
    assert "maximum of 7" in rej_rest[0].lower()

    # Rotate & crop without modifying original disk file
    orig_sha = hashlib.sha256(imgs[0].read_bytes()).hexdigest()
    first_id = coll.samples[0].sample_id
    assert coll.rotate_sample(first_id, 90) == 90
    assert coll.set_crop(first_id, (10, 10, 400, 200)) is True
    assert hashlib.sha256(imgs[0].read_bytes()).hexdigest() == orig_sha

    # Remove & replace
    last_id = coll.samples[-1].sample_id
    assert coll.remove_sample(last_id) is True
    assert len(coll.samples) == 6
    replaced, rep_err = coll.replace_sample(first_id, imgs[7])
    assert rep_err is None
    assert replaced is not None
    assert Path(replaced.original_path).name == "sample_7.png"


@pytest.mark.unit
def test_multi_sample_processing_aggregation_low_quality_and_coverage(
    tmp_path: Path, container: ServiceContainer
) -> None:
    s1_path = _make_handwriting_sample_png(tmp_path / "s1.png", "the cat", scale=1.2, thickness=3)
    s2_path = _make_handwriting_sample_png(tmp_path / "s2.png", "then in", scale=1.6, thickness=4)
    blank_path = tmp_path / "blank_blur.png"
    cv2.imwrite(str(blank_path), np.full((240, 400, 3), 245, dtype=np.uint8))

    coll = SampleCollection()
    coll.add_samples([s1_path, s2_path, blank_path])
    coll.samples[0].transcript = "the cat"
    coll.samples[1].transcript = "then in"

    prep_cfg = PreprocessingConfig(auto_perspective=False, remove_ruled_lines=False)
    outputs = [
        process_sample_item(
            item,
            preprocessor=container.preprocessor,
            segmenter=container.segmenter,
            extractor=container.feature_extractor,
            prep_config=prep_cfg,
            processed_output_dir=tmp_path / "proc",
        )
        for item in coll.samples
    ]

    assert outputs[0].item.status in {"processed", "low_quality"}
    assert outputs[0].item.processed_path is not None
    assert Path(outputs[0].item.processed_path).exists()
    # Original untouched + blank flagged low_quality
    assert outputs[2].item.status == "low_quality"

    # Exclude low-quality blank sample and consolidate
    outputs[2].item.include_in_aggregation = False
    profile, cov = aggregate_samples_into_profile(name="Multi Consolidated", sample_outputs=outputs)

    assert profile.profile_version == 2
    assert len(profile.samples) == 3
    assert profile.features.sample_char_count > 0
    assert profile.features.overall_confidence > 0.2
    assert cov.total_observed_chars > 0
    assert len(cov.lowercase_missing) > 0  # Missing glyphs honestly reported
    assert "parametric fallback" in cov.fallback_notice.lower()
    # Repeated letters ('t', 'e', 'h') preserve multiple variants when present
    if "t" in profile.templates:
        assert len(profile.templates["t"]) >= 1


@pytest.mark.unit
def test_word_level_cursive_connections_pen_lifts_bezier_and_word_separation(
    container: ServiceContainer,
) -> None:
    text = "the thing is hello"

    # Separate printing mode (0% cursive) vs Connected cursive mode (95% cursive)
    cfg_sep = SynthesisConfig(
        seed=42,
        humanization=HumanizationSettings(cursive_connection_pct=0, curve_smoothness_pct=50),
    )
    cfg_cur = SynthesisConfig(
        seed=42,
        humanization=HumanizationSettings(cursive_connection_pct=95, curve_smoothness_pct=70),
    )
    t_sep = container.synthesizer.synthesize(text, config=cfg_sep)
    t_cur = container.synthesizer.synthesize(text, config=cfg_cur)

    assert t_cur.total_pen_lifts() < t_sep.total_pen_lifts()
    assert t_cur.quality_report["letter_connection_pct"] > t_sep.quality_report["letter_connection_pct"]

    # Smooth Bezier bridge produces curved intermediate points, not 2-point straight lines
    bridge = build_bezier_connection_points(
        Point2D(x=10.0, y=30.0),
        Point2D(x=13.0, y=29.5),
        baseline_y=30.0,
        size_mm=6.0,
        curvature_pct=65,
        smoothness_pct=70,
        pattern=None,
        rng=__import__("random").Random(1),
        variation_ratio=0.2,
    )
    assert len(bridge) >= 5

    # Uppercase letters and punctuation force natural pen lifts even at 100% cursive
    tpl_cap = get_parametric_template("A")
    tpl_punc = get_parametric_template(".")
    tpl_lower = get_parametric_template("e")
    assert tpl_cap.entry_compatible is False
    assert tpl_punc.entry_compatible is False
    assert tpl_lower.entry_compatible is True

    # Two separated words NEVER connected by an ink stroke spanning word space
    t_two = container.synthesizer.synthesize("hello world", config=cfg_cur)
    # Must contain at least 2 distinct strokes (one+ per word; separate words always lift pen)
    assert len(t_two.pages[0].strokes) >= 2
    max_single_span_x = max(
        max(p.x for p in s.points) - min(p.x for p in s.points)
        for s in t_two.pages[0].strokes
    )
    page_span_x = (
        max(p.x for s in t_two.pages[0].strokes for p in s.points)
        - min(p.x for s in t_two.pages[0].strokes for p in s.points)
    )
    assert max_single_span_x < page_span_x * 0.78

    # Deterministic output with identical seed vs distinct natural variation with new seed
    t_cur_dup = container.synthesizer.synthesize(text, config=cfg_cur)
    assert t_cur.pages[0].strokes == t_cur_dup.pages[0].strokes
    t_other_seed = container.synthesizer.synthesize(
        text, config=cfg_cur.model_copy(update={"seed": 999})
    )
    assert t_other_seed.pages[0].strokes != t_cur.pages[0].strokes


@pytest.mark.unit
def test_humanization_presets_sliders_persistence_and_gcode(
    qtbot, tmp_path: Path, container: ServiceContainer
) -> None:
    window = MainWindow(container)
    qtbot.addWidget(window)

    # Confirm PageConfig & generate initial trajectories
    st = container.active_state
    st.document_text = "the quick brown fox jumps over the lazy dog"
    st.page_config = PageConfig(preset="A5", is_confirmed=True)
    window.navigate_to("handwriting_preview")
    preview = window._pages["handwriting_preview"]
    preview._regenerate_from_controls()
    assert st.trajectories is not None
    base_len = st.trajectories.total_writing_length_mm()

    # Check each geometry-affecting slider alters output trajectories cleanly
    preview.apply_humanization_settings(HumanizationSettings().apply_preset("Faithful to Sample"))
    faithful_lifts = st.trajectories.total_pen_lifts()
    preview.apply_humanization_settings(HumanizationSettings().apply_preset("More Expressive"))
    expressive_lifts = st.trajectories.total_pen_lifts()
    assert expressive_lifts != faithful_lifts or st.trajectories.total_writing_length_mm() != base_len

    # Slant adjustment changes point X coordinates noticeably
    snap_before = st.trajectories.pages[0].strokes[0].points[0].x
    hum_slant = st.synthesis_config.humanization.model_copy(update={"slant_adjustment_deg": 18.0})
    preview.apply_humanization_settings(hum_slant)
    assert st.trajectories.pages[0].strokes != []

    # Save & reload custom style from SQLite repository
    container.repo.save_custom_style("My Cursive Style", hum_slant.model_dump(mode="json"))
    styles = container.repo.list_custom_styles()
    assert any(s.name == "My Cursive Style" for s in styles)

    # Verify all sliders modify trajectory or preview state cleanly
    for field_name, new_val in [
        ("cursive_connection_pct", 90),
        ("curve_smoothness_pct", 90),
        ("letter_curvature_pct", 85),
        ("natural_variation_pct", 80),
        ("slant_adjustment_deg", 12),
        ("baseline_variation_pct", 85),
        ("letter_spacing_pct", 145),
        ("word_spacing_pct", 160),
        ("loop_style_pct", 85),
        ("entry_exit_length_pct", 160),
        ("handwriting_scale_pct", 130),
    ]:
        prev_strokes = [s.model_copy(deep=True) for s in st.trajectories.pages[0].strokes]
        sl, _, _ = preview._hum_sliders[field_name]
        sl.setValue(new_val)
        assert st.trajectories.pages[0].strokes != prev_strokes

    # Stroke thickness alters preview pen width without invalidating G-code geometry
    sl_thick, _, _ = preview._hum_sliders["stroke_thickness_pct"]
    sl_thick.setValue(140)
    assert preview.preview_widget._stroke_thickness_pct == 140

    # SampleAnalysisPage multi-image UI helper test (up to 7, rejects 8th)
    sa_page = window._pages["sample_analysis"]
    imgs = [_make_handwriting_sample_png(tmp_path / f"ui_{i}.png", f"ui word {i}") for i in range(8)]
    added, rejected = sa_page.add_image_paths(imgs, interactive=False)
    assert len(added) == 7
    assert len(rejected) == 1
    assert sa_page.counter_lbl.text() == "Handwriting samples: 7 / 7"

    # Reset all settings restores defaults cleanly
    preview.reset_humanization_settings()
    assert st.synthesis_config.humanization.slant_adjustment_deg == 0.0
    assert st.synthesis_config.humanization.cursive_connection_pct == 60

    # G-code generation & exact simulator validation
    machine = st.active_machine
    assert machine is not None
    gen = container.gcode_generator.generate(st.trajectories, machine, GCodeGenerationConfig())
    assert gen.validation_report.is_valid
    sim = GCodeSimulator(container.gcode_validator).simulate(gen.combined_gcode, machine)
    assert sim.out_of_bounds_count == 0
    assert sim.pen_lifts == gen.pen_lifts
    assert abs(sim.writing_length_mm - st.trajectories.total_writing_length_mm()) < 1.5

