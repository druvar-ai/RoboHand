"""Regression tests for determinism, text preservation, overlap safety, and landscape layout."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.preprocessing import load_image_bgr
from core.handwriting.red_ink_removal import RedInkRemover
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.printer.machine_profile import MachineProfile


@pytest.mark.regression
def test_deterministic_generation_with_same_seed() -> None:
    synth = HandwritingSynthesizer()
    cfg = SynthesisConfig(seed=2026, natural_variation=0.5)
    t1 = synth.synthesize("Consistency check line 1\nLine 2!", config=cfg)
    t2 = synth.synthesize("Consistency check line 1\nLine 2!", config=cfg)
    assert t1.model_dump() == t2.model_dump()


@pytest.mark.regression
def test_landscape_orientation_stays_inside_usable_bed_bounds() -> None:
    machine = MachineProfile(
        name="Landscape Test",
        origin_x_mm=15.0,
        origin_y_mm=15.0,
        pen_offset_x_mm=0.0,
        paper_width_mm=130.0,
        paper_height_mm=180.0,
        usable_min_x_mm=10.0,
        usable_min_y_mm=10.0,
        usable_max_x_mm=210.0,
        usable_max_y_mm=210.0,
    )
    cfg = SynthesisConfig(
        page_width_mm=130.0,
        page_height_mm=180.0,
        page_orientation="landscape",
    )
    traj = HandwritingSynthesizer().synthesize("Landscape plotting verification.", config=cfg)
    gen = GCodeGenerator().generate(traj, machine, GCodeGenerationConfig(orientation="landscape"))
    assert gen.validation_report.is_valid


@pytest.mark.regression
def test_red_ink_overlap_does_not_erase_majority_of_black_ink(
    sample_image_with_red_ink: Path,
) -> None:
    bgr = load_image_bgr(sample_image_with_red_ink)
    res = RedInkRemover().detect_and_remove(bgr)
    # In the region of 'hello world' where red cross overlaps, dark ink pixels should remain dark
    cleaned_gray = res.cleaned_bgr[70:130, 45:320].mean(axis=2)
    dark_ink_pixels = int(np.count_nonzero(cleaned_gray < 140))
    assert dark_ink_pixels > 250


@pytest.mark.regression
def test_extracted_templates_not_double_slanted_during_synthesis() -> None:
    from core.geometry.strokes import CharacterTemplate, Point2D, VectorStroke
    from core.handwriting.features import HandwritingFeatures
    from core.handwriting.profile import HandwritingProfile

    # Vertical stem already tilted by 20 deg in extracted template
    tpl = CharacterTemplate(
        character="l",
        strokes=[VectorStroke(points=[Point2D(x=0.0, y=0.0), Point2D(x=0.364, y=-1.0)], source="extracted")],
        source="extracted",
        is_inferred=True,
    )
    feats = HandwritingFeatures(slant_angle_deg=20.0)
    profile = HandwritingProfile(name="SlantTest", features=feats, templates={"l": [tpl]})
    traj = HandwritingSynthesizer().synthesize(
        "l", profile=profile, config=SynthesisConfig(natural_variation=0.0, writing_size_mm=10.0)
    )
    pts = traj.pages[0].strokes[0].points
    dx = pts[-1].x - pts[0].x
    # Expected dx ~ 0.364 * 10 = 3.64 mm (if double-slanted it would jump to ~7.28 mm)
    assert 3.2 <= dx <= 4.1

