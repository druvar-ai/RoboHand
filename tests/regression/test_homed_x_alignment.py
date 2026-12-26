"""Regression tests verifying homed X=0 alignment across consecutive, wrapped, and multi-page lines."""

from __future__ import annotations

import sqlite3

import pytest

from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.gcode.validator import GCodeValidator
from core.geometry.strokes import DocumentTrajectories, PageTrajectories, Point2D, VectorStroke
from core.geometry.transforms import paper_to_machine_point
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile


def _homed_machine() -> MachineProfile:
    conn = sqlite3.connect("database/handwrite_studio.db")
    try:
        raw = conn.execute("SELECT config_json FROM machine_profiles WHERE id = 1").fetchone()[0]
    finally:
        conn.close()
    return MachineProfile.model_validate_json(raw).with_upgraded_speed_defaults()


def test_five_consecutive_lines_start_at_exact_homed_x_zero() -> None:
    """With origin_x=50, pen_offset_x=+50, usable_min_x=0, margin_left=0: anchor nozzle X=0.0, pen-tip X=50.0."""
    m = _homed_machine()
    assert m.expected_home_xy() == (0.0, 0.0)
    assert m.origin_x_mm == 50.0
    assert m.usable_min_x_mm == 0.0
    assert m.pen_offset_x_mm == 50.0
    assert m.pen_offset_z_mm == -10.0
    assert m.writing_speed_mm_min == 2100.0
    assert m.travel_speed_mm_min == 5400.0
    assert m.z_speed_mm_min == 600.0

    strokes = [
        VectorStroke(points=[Point2D(x=0.0, y=14.0 + i * 10.0), Point2D(x=40.0, y=14.0 + i * 10.0)], is_pen_down=True)
        for i in range(5)
    ]
    pg = PageTrajectories(
        page_index=0,
        width_mm=148.0,
        height_mm=210.0,
        margin_left_mm=0.0,
        margin_right_mm=12.0,
        margin_top_mm=14.0,
        margin_bottom_mm=14.0,
        strokes=strokes,
    )
    gen = GCodeGenerator().generate(
        DocumentTrajectories(pages=[pg], seed=1, profile_name="homed_align"),
        m,
        GCodeGenerationConfig(orientation="portrait", enable_multipass=False),
    )
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert gen.validation_report.min_x_seen == pytest.approx(0.0, abs=1e-3)

    # Every G0 XY travel move starts strictly at nozzle X=0.000 (pen-tip X=50.000)
    travel_xs = [
        float(tok[1:])
        for ln in gen.combined_gcode.splitlines()
        if ln.startswith("G0 ") and "X" in ln
        for tok in ln.split(";")[0].split()
        if tok.startswith("X")
    ]
    assert len(travel_xs) == 5
    for tx in travel_xs:
        assert tx == pytest.approx(0.0, abs=1e-3)
        assert tx + m.pen_offset_x_mm == pytest.approx(50.0, abs=1e-3)

    assert "F2100" in gen.combined_gcode
    assert "F5400" in gen.combined_gcode
    assert "F600" in gen.combined_gcode


def test_synthesized_wrapped_and_multipage_lines_share_common_left_x(container) -> None:
    """Synthesized paragraphs, wrapped lines, and multi-page output align to the homed X side with no negative X."""
    m = _homed_machine()
    pc = PageConfig(preset="A5", margin_left_mm=0.0, margin_right_mm=12.0, margin_top_mm=14.0, margin_bottom_mm=14.0, is_confirmed=True)
    text = (
        "First line starts at homed X\n"
        "Second line matches first\n"
        "Third line is intentionally very long so that it wraps across the full width of the A5 sheet cleanly\f"
        "Page two first line\n"
        "Page two second line"
    )
    traj = container.synthesizer.synthesize(text, config=SynthesisConfig.from_page_config(pc))
    assert len(traj.pages) == 2

    # Every text block anchor across both pages is exactly X=0.0
    for pg in traj.pages:
        for b in pg.text_blocks_data:
            assert b["anchor_x_mm"] == pytest.approx(0.0, abs=1e-3)
            mp = paper_to_machine_point(
                b["anchor_x_mm"],
                b["anchor_y_mm"],
                paper_width_mm=pg.width_mm,
                paper_height_mm=pg.height_mm,
                origin_x_mm=m.origin_x_mm,
                origin_y_mm=m.origin_y_mm,
                pen_offset_x_mm=m.pen_offset_x_mm,
                pen_offset_y_mm=m.pen_offset_y_mm,
                orientation="portrait",
            )
            assert mp.x == pytest.approx(0.0, abs=1e-3)

    gen = GCodeGenerator().generate(traj, m, GCodeGenerationConfig(orientation="portrait", enable_multipass=False))
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert gen.validation_report.min_x_seen is not None
    assert gen.validation_report.min_x_seen >= 0.0
    assert gen.validation_report.min_x_seen < 1.0  # No 10 mm rightward shift!

    # Export readiness still passes cleanly
    ready, reasons = GCodeValidator().validate_export_readiness(
        gen.combined_gcode,
        m,
        paper_width_mm=148.0,
        paper_height_mm=210.0,
        margin_left_mm=0.0,
        margin_right_mm=12.0,
        margin_top_mm=14.0,
        margin_bottom_mm=14.0,
        orientation="portrait",
        is_multipass=False,
        require_verified_profile=False,
    )
    assert ready, reasons


def test_negative_nozzle_x_is_still_strictly_blocked() -> None:
    """Validator must continue blocking any X < 0.0 even when usable_min_x_mm = 0.0."""
    m = _homed_machine()
    bad_gcode = "G21\nG90\nG0 Z36.000 F600\nG0 X-0.500 Y100.000 F5400\n"
    rep = GCodeValidator().validate(bad_gcode, m)
    assert not rep.is_valid
    assert any(e.code == "OUT_OF_BED_X" for e in rep.errors)
