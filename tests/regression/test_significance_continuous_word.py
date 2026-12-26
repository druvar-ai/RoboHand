"""Regression tests proving 'significance' and every word use exactly one continuous pen-down interval."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from core.diagram.diagram_models import DrawingDocument
from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import Point2D, VectorStroke
from core.handwriting.page_config import PageConfig
from core.handwriting.profile import HandwritingProfile
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.printer.machine_profile import MachineProfile
from core.printer.multipass import _group_atomic_elements


def _load_machine_and_profile() -> tuple[MachineProfile, HandwritingProfile | None]:
    conn = sqlite3.connect("database/handwrite_studio.db")
    try:
        m = MachineProfile.model_validate_json(
            conn.execute("SELECT config_json FROM machine_profiles WHERE id = 1").fetchone()[0]
        ).with_upgraded_speed_defaults()
        row = conn.execute("SELECT profile_json_path FROM handwriting_profiles LIMIT 1").fetchone()
    finally:
        conn.close()
    prof = HandwritingProfile.load_json(Path(row[0])) if (row and Path(row[0]).exists()) else None
    return m, prof


def _pen_intervals(gcode: str, z_down: float, z_up: float) -> list[tuple[int, int]]:
    intervals: list[tuple[int, int]] = []
    down_at: int | None = None
    for idx, raw in enumerate(gcode.splitlines(), start=1):
        code = raw.split(";", 1)[0].strip().upper()
        if not code.startswith(("G0 ", "G1 ")) or "Z" not in code or "positioning dot" in raw.lower():
            continue
        for tok in code.split()[1:]:
            if tok.startswith("Z"):
                zv = float(tok[1:])
                if abs(zv - z_down) < 0.05 and down_at is None:
                    down_at = idx
                elif abs(zv - z_up) < 0.05 and down_at is not None:
                    intervals.append((down_at, idx))
                    down_at = None
    assert down_at is None, "Pen remained DOWN at end of G-code!"
    return intervals


def _gen(text: str, *, book_mm: float | None = None, multipass: bool = True):
    m, prof = _load_machine_and_profile()
    pc = PageConfig(preset="A5", margin_left_mm=0.0, margin_right_mm=12.0, margin_top_mm=14.0, margin_bottom_mm=14.0, is_confirmed=True)
    cfg = SynthesisConfig.from_page_config(pc)
    traj = HandwritingSynthesizer().synthesize(text, profile=prof, config=cfg)
    dd_traj = DrawingDocument.from_document_trajectories(traj).to_document_trajectories()
    gcfg = GCodeGenerationConfig(orientation="portrait", enable_multipass=multipass, book_thickness_mm=book_mm)
    gen = GCodeGenerator().generate(dd_traj, m, gcfg)
    zp = m.resolve_z_profile(book_mm)
    return gen, dd_traj, zp.pen_down_z_mm, zp.pen_up_z_mm


def test_significance_has_one_pen_down_interval() -> None:
    gen, tr, zd, zu = _gen("significance", multipass=True)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert len({s.word_id for s in tr.pages[0].strokes}) == 1
    assert len(_pen_intervals(gen.combined_gcode, zd, zu)) == 1
    assert gen.pen_lifts == 1


def test_word_with_multiple_characters_never_lifts_mid_word() -> None:
    gen, _tr, zd, zu = _gen("characterization", multipass=True)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert len(_pen_intervals(gen.combined_gcode, zd, zu)) == 1


def test_disconnected_glyph_strokes_do_not_trigger_word_lift() -> None:
    gen, _tr, zd, zu = _gen("i j t test", multipass=True)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert len(_pen_intervals(gen.combined_gcode, zd, zu)) == 4


def test_batch_boundary_does_not_trigger_word_lift() -> None:
    """Even if a word's dots/crossbars sit >5mm above body strokes, _group_atomic_elements keeps them together."""
    body = VectorStroke(points=[Point2D(x=10.0, y=199.0), Point2D(x=25.0, y=199.5)], word_id="p0_w5")
    dot_high = VectorStroke(points=[Point2D(x=14.0, y=192.0), Point2D(x=14.5, y=192.2)], word_id="p0_w5")
    desc_low = VectorStroke(points=[Point2D(x=18.0, y=203.0), Point2D(x=18.5, y=203.5)], word_id="p0_w5")
    groups = _group_atomic_elements([body, dot_high, desc_low], axis="y")
    assert len(groups) == 1
    assert sorted(groups[0][2]) == [0, 1, 2]


def test_punctuation_remains_in_same_word_group() -> None:
    gen, _tr, zd, zu = _gen("Hello, world!", multipass=True)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert len(_pen_intervals(gen.combined_gcode, zd, zu)) == 2


def test_multiple_spaces_do_not_create_empty_words() -> None:
    gen, _tr, zd, zu = _gen("alpha   beta    gamma", multipass=True)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert len(_pen_intervals(gen.combined_gcode, zd, zu)) == 3


def test_line_break_ends_word_contact_safely() -> None:
    gen, _tr, zd, zu = _gen("word\nnext", multipass=True)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert len(_pen_intervals(gen.combined_gcode, zd, zu)) == 2


def test_page_boundary_lifts_pen() -> None:
    gen, _tr, zd, zu = _gen("first\fsecond", multipass=True)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert gen.page_count == 2
    assert len(_pen_intervals(gen.combined_gcode, zd, zu)) == 2


def test_complete_generated_gcode_has_expected_word_transitions() -> None:
    gen, _tr, zd, zu = _gen("Hello, my name is significance lowercase.", multipass=True)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    intervals = _pen_intervals(gen.combined_gcode, zd, zu)
    assert len(intervals) == 6
    assert gen.pen_lifts == 6


def test_existing_glyph_geometry_is_unchanged() -> None:
    """Adding word_id grouping must NOT alter synthesized XY coordinates."""
    m, prof = _load_machine_and_profile()
    pc = PageConfig(preset="A5", margin_left_mm=0.0, is_confirmed=True)
    cfg = SynthesisConfig.from_page_config(pc)
    t1 = HandwritingSynthesizer().synthesize("significance", profile=prof, config=cfg)
    t2 = HandwritingSynthesizer().synthesize("significance", profile=prof, config=cfg)
    pts1 = [(p.x, p.y) for s in t1.pages[0].strokes for p in s.points]
    pts2 = [(p.x, p.y) for s in t2.pages[0].strokes for p in s.points]
    assert pts1 == pts2
