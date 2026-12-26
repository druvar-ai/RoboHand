"""Regression tests verifying word-level continuous pen contact in synthesized G-code.

Tests A through I parse the actual generated G-code Z transitions (pen-down / pen-up).
"""

from __future__ import annotations

import sqlite3

from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.printer.machine_profile import MachineProfile


def _load_saved_machine() -> MachineProfile:
    conn = sqlite3.connect("database/handwrite_studio.db")
    try:
        raw = conn.execute("SELECT config_json FROM machine_profiles WHERE id = 1").fetchone()[0]
    finally:
        conn.close()
    return MachineProfile.model_validate_json(raw).with_upgraded_speed_defaults()


def _extract_pen_intervals(gcode: str, z_down: float, z_up: float) -> list[tuple[int, int]]:
    """Return list of ``(down_line_idx, up_line_idx)`` pen-down intervals in actual G-code."""
    intervals: list[tuple[int, int]] = []
    down_at: int | None = None
    for idx, raw in enumerate(gcode.splitlines(), start=1):
        code = raw.split(";", 1)[0].strip().upper()
        if not code or "Z" not in code:
            continue
        if not code.startswith(("G0 ", "G1 ")):
            continue
        # Skip Step 6 positioning-dot dwell lines
        if "positioning dot" in raw.lower():
            continue
        for tok in code.split()[1:]:
            if tok.startswith("Z"):
                zv = float(tok[1:])
                if abs(zv - z_down) < 0.05 and down_at is None:
                    down_at = idx
                elif abs(zv - z_up) < 0.05 and down_at is not None:
                    intervals.append((down_at, idx))
                    down_at = None
    assert down_at is None, "Pen was left DOWN at end of G-code!"
    return intervals


def _gen_for_text(text: str, *, margin_left: float = 0.0) -> tuple[object, MachineProfile, float, float]:
    m = _load_saved_machine()
    pc = PageConfig(
        preset="A5",
        margin_left_mm=margin_left,
        margin_right_mm=12.0,
        margin_top_mm=14.0,
        margin_bottom_mm=14.0,
        is_confirmed=True,
    )
    cfg = SynthesisConfig.from_page_config(pc)
    traj = HandwritingSynthesizer().synthesize(text, config=cfg)
    gen = GCodeGenerator().generate(traj, m, GCodeGenerationConfig(orientation="portrait", enable_multipass=False))
    zp = m.resolve_z_profile(None)
    return gen, m, zp.pen_down_z_mm, zp.pen_up_z_mm


def test_a_basic_sentence_four_words() -> None:
    """Test A: 'Hello my name is' -> exactly 4 word-level pen-down intervals and 4 lifts."""
    gen, _m, z_down, z_up = _gen_for_text("Hello my name is")
    assert gen.validation_report.is_valid, gen.validation_report.errors
    intervals = _extract_pen_intervals(gen.combined_gcode, z_down, z_up)
    assert len(intervals) == 4, f"Expected 4 word intervals, got {len(intervals)}: {intervals}"
    assert gen.pen_lifts == 4


def test_b_disconnected_letters_i_and_t_stay_down() -> None:
    """Test B: 'i t' -> 2 continuous word intervals (body+dot of i together; t strokes together)."""
    gen, _m, z_down, z_up = _gen_for_text("i t")
    assert gen.validation_report.is_valid, gen.validation_report.errors
    intervals = _extract_pen_intervals(gen.combined_gcode, z_down, z_up)
    assert len(intervals) == 2, f"Expected 2 word intervals for 'i t', got {len(intervals)}"
    assert gen.pen_lifts == 2


def test_c_punctuation_stays_attached_to_word() -> None:
    """Test C: 'Hello, world!' -> exactly 2 word intervals (punctuation attached)."""
    gen, _m, z_down, z_up = _gen_for_text("Hello, world!")
    assert gen.validation_report.is_valid, gen.validation_report.errors
    intervals = _extract_pen_intervals(gen.combined_gcode, z_down, z_up)
    assert len(intervals) == 2, f"Expected 2 word intervals for 'Hello, world!', got {len(intervals)}"

    # Contraction with apostrophe
    gen2, _m2, z_down2, z_up2 = _gen_for_text("don't stop.")
    assert gen2.validation_report.is_valid
    assert len(_extract_pen_intervals(gen2.combined_gcode, z_down2, z_up2)) == 2


def test_d_multiple_spaces_do_not_create_empty_words() -> None:
    """Test D: 'Hello   my    name' -> exactly 3 word intervals."""
    gen, _m, z_down, z_up = _gen_for_text("Hello   my    name")
    assert gen.validation_report.is_valid, gen.validation_report.errors
    intervals = _extract_pen_intervals(gen.combined_gcode, z_down, z_up)
    assert len(intervals) == 3, f"Expected 3 word intervals, got {len(intervals)}"


def test_e_multiple_lines_lift_at_line_boundary() -> None:
    """Test E: 'Hello my\\nname is' -> 4 word intervals with pen lifted between lines."""
    gen, _m, z_down, z_up = _gen_for_text("Hello my\nname is")
    assert gen.validation_report.is_valid, gen.validation_report.errors
    intervals = _extract_pen_intervals(gen.combined_gcode, z_down, z_up)
    assert len(intervals) == 4


def test_f_multiple_pages_lift_before_page_transition() -> None:
    """Test F: Pen lifts after final word of Page 1 before homing/transition to Page 2."""
    gen, _m, z_down, z_up = _gen_for_text("Hello my\fname is")
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert gen.page_count == 2
    lines = gen.combined_gcode.splitlines()
    end_p1 = next(i for i, ln in enumerate(lines) if "END PAGE 1" in ln)
    # Last Z command before END PAGE 1 must be a pen-up (G0 Z{z_up})
    z_before_end = [ln for ln in lines[:end_p1] if ln.startswith(("G0 Z", "G1 Z"))]
    assert z_before_end and f"G0 Z{z_up:.3f}" in z_before_end[-1]


def test_g_empty_lines_do_not_produce_invalid_operations() -> None:
    """Test G: Empty lines create no extra pen-down/pen-up cycles."""
    gen, _m, z_down, z_up = _gen_for_text("Hello\n\n\nworld")
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert len(_extract_pen_intervals(gen.combined_gcode, z_down, z_up)) == 2


def test_h_and_i_speeds_offsets_and_no_travel_while_down() -> None:
    """Tests H & I: Verify speeds 2100/5400/600, zero G0 XY while pen is down, valid offsets."""
    gen, m, z_down, z_up = _gen_for_text("Hello my name is")
    assert m.writing_speed_mm_min == 2100.0
    assert m.travel_speed_mm_min == 5400.0
    assert m.z_speed_mm_min == 600.0
    assert m.pen_offset_x_mm == 50.0
    assert m.pen_offset_z_mm == -10.0
    assert "F2100" in gen.combined_gcode
    assert "F5400" in gen.combined_gcode
    assert "F600" in gen.combined_gcode
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert not any(e.code == "RAPID_WHILE_PEN_DOWN" for e in gen.validation_report.errors)


def test_j_significance_single_continuous_interval_single_and_multipass() -> None:
    """'significance' (16 strokes) MUST stay down continuously from s to final e even with enable_multipass=True."""
    m = _load_saved_machine()
    pc = PageConfig(preset="A5", margin_left_mm=0.0, margin_right_mm=12.0, margin_top_mm=14.0, margin_bottom_mm=14.0, is_confirmed=True)
    traj = HandwritingSynthesizer().synthesize("significance", config=SynthesisConfig.from_page_config(pc))
    assert len(traj.pages[0].strokes) >= 10
    zp = m.resolve_z_profile(None)

    for mp in (False, True):
        gen = GCodeGenerator().generate(traj, m, GCodeGenerationConfig(orientation="portrait", enable_multipass=mp))
        assert gen.validation_report.is_valid, gen.validation_report.errors
        intervals = _extract_pen_intervals(gen.combined_gcode, zp.pen_down_z_mm, zp.pen_up_z_mm)
        assert len(intervals) == 1, f"enable_multipass={mp}: expected 1 continuous interval for 'significance', got {len(intervals)}"
        assert gen.pen_lifts == 1


def test_k_e2e_exact_sentence_multipass_and_drawing_doc_roundtrip() -> None:
    """End-to-end G-code for 'Hello, my name is significance lowercase.' with enable_multipass=True & DrawingDocument."""
    from core.diagram.diagram_models import DrawingDocument

    m = _load_saved_machine()
    pc = PageConfig(preset="A5", margin_left_mm=0.0, margin_right_mm=12.0, margin_top_mm=14.0, margin_bottom_mm=14.0, is_confirmed=True)
    sentence = "Hello, my name is significance lowercase."
    traj = HandwritingSynthesizer().synthesize(sentence, config=SynthesisConfig.from_page_config(pc))
    dd_traj = DrawingDocument.from_document_trajectories(traj).to_document_trajectories()
    zp = m.resolve_z_profile(None)

    for label, tr in (("direct", traj), ("drawing_doc_roundtrip", dd_traj)):
        for mp in (False, True):
            gen = GCodeGenerator().generate(tr, m, GCodeGenerationConfig(orientation="portrait", enable_multipass=mp))
            assert gen.validation_report.is_valid, f"{label} mp={mp}: {gen.validation_report.errors}"
            intervals = _extract_pen_intervals(gen.combined_gcode, zp.pen_down_z_mm, zp.pen_up_z_mm)
            assert len(intervals) == 6, f"{label} mp={mp}: expected 6 word intervals, got {len(intervals)}"
            assert gen.pen_lifts == 6


def test_l_cat_and_long_sentence_arbitrary_word_lengths() -> None:
    """Short word 'cat' and long multi-word sentence preserve exact 1-touch/1-lift per word."""
    m = _load_saved_machine()
    pc = PageConfig(preset="A5", margin_left_mm=0.0, margin_right_mm=12.0, margin_top_mm=14.0, margin_bottom_mm=14.0, is_confirmed=True)
    zp = m.resolve_z_profile(None)

    cat_traj = HandwritingSynthesizer().synthesize("cat", config=SynthesisConfig.from_page_config(pc))
    cat_gen = GCodeGenerator().generate(cat_traj, m, GCodeGenerationConfig(orientation="portrait", enable_multipass=True))
    assert len(_extract_pen_intervals(cat_gen.combined_gcode, zp.pen_down_z_mm, zp.pen_up_z_mm)) == 1

    long_sentence = (
        "Electroencephalography demonstrates extraordinary significance "
        "throughout computational neuroscience, characterization, and implementation."
    )
    expected_words = len(long_sentence.split())
    long_traj = HandwritingSynthesizer().synthesize(long_sentence, config=SynthesisConfig.from_page_config(pc))
    long_gen = GCodeGenerator().generate(long_traj, m, GCodeGenerationConfig(orientation="portrait", enable_multipass=True))
    assert long_gen.validation_report.is_valid, long_gen.validation_report.errors
    intervals = _extract_pen_intervals(long_gen.combined_gcode, zp.pen_down_z_mm, zp.pen_up_z_mm)
    assert len(intervals) == expected_words, f"Expected {expected_words} word intervals, got {len(intervals)}"


def test_m_transforms_and_multipass_shift_preserve_word_id() -> None:
    """transform_stroke() and _shift_stroke_axis() must preserve word_id."""
    from core.geometry.strokes import Point2D, VectorStroke
    from core.geometry.transforms import transform_stroke
    from core.printer.multipass import _shift_stroke_axis

    st = VectorStroke(points=[Point2D(x=1.0, y=2.0), Point2D(x=5.0, y=4.0)], word_id="p0_w99")
    assert transform_stroke(st, translate_x=10.0, translate_y=5.0).word_id == "p0_w99"
    assert _shift_stroke_axis(st, 1.0, axis="y").word_id == "p0_w99"
