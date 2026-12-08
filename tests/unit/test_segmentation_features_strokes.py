"""Unit tests for segmentation, centerline extraction, Bézier cleanup, and feature extraction."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from core.geometry.curves import clean_stroke, smooth_stroke_bezier
from core.geometry.strokes import Point2D, VectorStroke
from core.handwriting.features import HandwritingFeatureExtractor
from core.handwriting.preprocessing import PreprocessingConfig, SamplePreprocessor, load_image_bgr
from core.handwriting.profile import HandwritingProfile, map_segmented_chars_to_templates
from core.handwriting.red_ink_removal import RedInkRemover
from core.handwriting.segmentation import HandwritingSegmenter, extract_centerline_strokes_from_mask


@pytest.mark.unit
def test_stroke_cleanup_and_bezier_smoothing() -> None:
    raw = VectorStroke(
        points=[
            Point2D(x=0.0, y=0.0),
            Point2D(x=0.0, y=0.0),  # duplicate
            Point2D(x=0.5, y=-0.5),
            Point2D(x=1.0, y=0.0),
        ]
    )
    cleaned = clean_stroke(raw)
    assert cleaned is not None
    assert len(cleaned.points) == 3

    smoothed = smooth_stroke_bezier(cleaned, samples_per_segment=4)
    assert len(smoothed.points) > len(cleaned.points)
    assert smoothed.length() > 1.0


@pytest.mark.unit
def test_skeleton_centerline_reconstruction_marks_inferred() -> None:
    mask = np.zeros((64, 64), dtype=np.uint8)
    cv2.line(mask, (12, 54), (32, 10), 255, 4)
    cv2.line(mask, (32, 10), (52, 54), 255, 4)
    cv2.line(mask, (20, 36), (44, 36), 255, 4)

    strokes = extract_centerline_strokes_from_mask(mask, baseline_y_rel=54.0, norm_height_px=44.0)
    assert len(strokes) >= 1
    assert all(s.is_inferred for s in strokes)


@pytest.mark.unit
def test_segmentation_and_feature_extraction_on_cleaned_sample(
    sample_image_with_red_ink: Path,
    tmp_path: Path,
) -> None:
    raw = load_image_bgr(sample_image_with_red_ink)
    cleaned = RedInkRemover().detect_and_remove(raw).cleaned_bgr
    prep = SamplePreprocessor().preprocess(cleaned, PreprocessingConfig(auto_perspective=False))
    seg = HandwritingSegmenter().segment(prep.ink_mask)
    feats = HandwritingFeatureExtractor().extract(prep.ink_mask, seg)

    assert len(seg.line_boxes) >= 2
    assert len(seg.word_boxes) >= 3
    assert len(seg.characters) >= 8
    assert 0.1 <= feats.overall_confidence <= 1.0
    assert feats.char_height_px > 5.0

    templates = map_segmented_chars_to_templates(seg.characters, transcript="helloworldtestnote")
    profile = HandwritingProfile(
        name="Test Profile",
        features=feats,
        templates=templates,
    )
    p_file = tmp_path / "profile.json"
    profile.save_json(p_file)
    reloaded = HandwritingProfile.load_json(p_file)
    assert reloaded.name == "Test Profile"
    assert reloaded.total_template_count() == profile.total_template_count()


@pytest.mark.unit
def test_word_aligned_template_mapping_prevents_label_shift() -> None:
    from core.geometry.strokes import Point2D, VectorStroke
    from core.handwriting.segmentation import SegmentedCharacter

    dummy_stroke = [VectorStroke(points=[Point2D(x=0.0, y=0.0), Point2D(x=0.4, y=-0.8)], source="extracted")]
    # Word 0 has 3 crops (matches "cat"), Word 1 has 2 crops (even though "dog" has 3 letters), Word 2 has 3 crops (matches "sun")
    segs = [
        SegmentedCharacter(bbox=(0, 0, 10, 20), line_index=0, word_index=0, char_index=0, strokes=dummy_stroke),
        SegmentedCharacter(bbox=(12, 0, 10, 20), line_index=0, word_index=0, char_index=1, strokes=dummy_stroke),
        SegmentedCharacter(bbox=(24, 0, 10, 20), line_index=0, word_index=0, char_index=2, strokes=dummy_stroke),
        SegmentedCharacter(bbox=(50, 0, 15, 20), line_index=0, word_index=1, char_index=0, strokes=dummy_stroke),
        SegmentedCharacter(bbox=(67, 0, 10, 20), line_index=0, word_index=1, char_index=1, strokes=dummy_stroke),
        SegmentedCharacter(bbox=(95, 0, 10, 20), line_index=0, word_index=2, char_index=0, strokes=dummy_stroke),
        SegmentedCharacter(bbox=(107, 0, 10, 20), line_index=0, word_index=2, char_index=1, strokes=dummy_stroke),
        SegmentedCharacter(bbox=(119, 0, 10, 20), line_index=0, word_index=2, char_index=2, strokes=dummy_stroke),
    ]
    mapped = map_segmented_chars_to_templates(segs, transcript="cat dog sun")
    assert "s" in mapped and "u" in mapped and "n" in mapped
    assert "c" in mapped and "a" in mapped and "t" in mapped

