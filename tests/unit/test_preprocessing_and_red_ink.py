"""Unit tests for preprocessing, red ink detection/removal, overlap protection, and editor session."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from core.handwriting.preprocessing import PreprocessingConfig, SamplePreprocessor, load_image_bgr
from core.handwriting.red_ink_removal import RedInkConfig, RedInkEditorSession, RedInkRemover


@pytest.mark.unit
def test_preprocessing_normalizes_and_removes_ruled_lines(sample_image_with_red_ink: Path) -> None:
    bgr = load_image_bgr(sample_image_with_red_ink)
    prep = SamplePreprocessor().preprocess(bgr, PreprocessingConfig(auto_perspective=False))
    assert prep.normalized_gray.shape == bgr.shape[:2]
    assert np.count_nonzero(prep.ink_mask) > 500
    assert np.count_nonzero(prep.ruled_lines_mask) > 200


@pytest.mark.unit
def test_red_ink_removal_preserves_black_and_blue_ink_and_flags_overlaps(
    sample_image_with_red_ink: Path,
) -> None:
    bgr = load_image_bgr(sample_image_with_red_ink)
    result = RedInkRemover().detect_and_remove(bgr, RedInkConfig())

    assert result.removed_pixel_count > 300
    assert len(result.components) >= 3
    assert result.flagged_overlap_count >= 1
    assert np.count_nonzero(result.protected_ink_mask) > 400

    # Verify red tick area (top-right around x=475, y=105) is cleaned close to white paper
    tick_patch = result.cleaned_bgr[80:115, 465:515]
    assert float(np.mean(tick_patch)) > 215.0

    # Verify blue handwriting region on line 2 stays dark ink (not erased)
    blue_patch_mask = result.protected_ink_mask[170:225, 55:250]
    assert np.count_nonzero(blue_patch_mask) > 100


@pytest.mark.unit
def test_red_ink_interactive_session_brush_rect_and_undo(sample_image_with_red_ink: Path) -> None:
    bgr = load_image_bgr(sample_image_with_red_ink)
    result = RedInkRemover().detect_and_remove(bgr, RedInkConfig())
    session = RedInkEditorSession(result)

    before_edit = session.current_bgr.copy()
    # Brush at (480, 118) where the red tick was removed to restore original pixels
    session.apply_brush(480, 118, radius=15, mode="restore_original")
    assert session.can_undo()
    assert not np.array_equal(before_edit, session.current_bgr)

    assert session.undo() is True
    assert np.array_equal(before_edit, session.current_bgr)

    session.apply_region_rect(350, 240, 180, 70, mode="erase_red")
    assert session.can_undo()


@pytest.mark.unit
def test_red_ink_difficult_signature_overlapping_black_and_warm_shadow() -> None:
    """Test cursive red signature overlapping black handwriting on warm-lit paper."""
    # Warm-tinted paper with subtle vertical shadow gradient (not pure white)
    img = np.zeros((300, 500, 3), dtype=np.uint8)
    for x in range(500):
        shade = int(215 + 30 * (x / 500.0))
        img[:, x] = (shade - 18, shade - 4, shade)  # warm yellowish paper (B < G < R)

    # Black handwriting baseline across the middle
    cv2.putText(img, "Important Contract", (30, 150), cv2.FONT_HERSHEY_SIMPLEX, 1.15, (20, 20, 20), 3, cv2.LINE_AA)
    black_mask_gt = (img.mean(axis=2) < 90)

    # Cursive red signature (crimson/dark red + vivid red loops) crossing directly over black text
    pts = np.array([[60, 180], [110, 110], [160, 175], [220, 105], [290, 170], [360, 120], [420, 160]], np.int32)
    cv2.polylines(img, [pts], False, (35, 35, 205), 3, cv2.LINE_AA)
    cv2.ellipse(img, (240, 145), (95, 32), -8, 0, 320, (40, 40, 215), 2, cv2.LINE_AA)

    res = RedInkRemover().detect_and_remove(img, RedInkConfig())

    # Signature should be detected and removed
    assert res.removed_pixel_count > 600
    assert res.flagged_overlap_count >= 1

    # Warm paper background (top-left empty margin) must NOT be falsely erased/altered
    top_margin_diff = np.abs(res.cleaned_bgr[10:40, 10:80].astype(np.int16) - img[10:40, 10:80].astype(np.int16))
    assert float(np.mean(top_margin_diff)) < 1.0

    # Black handwriting pixels must remain largely preserved (>= 80%)
    cleaned_dark = res.cleaned_bgr.mean(axis=2) < 130
    preserved_ratio = float(np.count_nonzero(black_mask_gt & cleaned_dark)) / max(1, int(np.count_nonzero(black_mask_gt)))
    assert preserved_ratio >= 0.80

