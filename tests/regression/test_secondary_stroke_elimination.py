"""Regression tests for secondary stroke elimination and fast handwriting mode."""

from __future__ import annotations

import sqlite3

from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.cursive import HumanizationSettings
from core.handwriting.page_config import PageConfig
from core.handwriting.profile import HandwritingProfile
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig, _eliminate_secondary_strokes
from core.printer.machine_profile import MachineProfile


def _synth_pair(text: str):
    pc = PageConfig(preset="A5", margin_left_mm=0.0, is_confirmed=True)
    prof = HandwritingProfile(name="parametric_test")
    s = HandwritingSynthesizer()
    t_off = s.synthesize(
        text,
        profile=prof,
        config=SynthesisConfig.from_page_config(pc).model_copy(
            update={"humanization": HumanizationSettings(omit_secondary_strokes=False, cursive_connection_pct=0)}
        ),
    )
    t_on = s.synthesize(
        text,
        profile=prof,
        config=SynthesisConfig.from_page_config(pc).model_copy(
            update={"humanization": HumanizationSettings(omit_secondary_strokes=True, cursive_connection_pct=0)}
        ),
    )
    return t_off, t_on


def test_default_setting_enabled_and_backward_compatible() -> None:
    hum = HumanizationSettings()
    assert hum.omit_secondary_strokes is True
    # Older JSON missing omit_secondary_strokes loads cleanly
    loaded = HumanizationSettings.model_validate({"active_preset": "Natural Cursive"})
    assert loaded.omit_secondary_strokes is True


def test_lowercase_i_omits_dot_retains_stem() -> None:
    t_off, t_on = _synth_pair("i")
    assert len(t_off.pages[0].strokes) == 2
    assert len(t_on.pages[0].strokes) == 1
    # Retained stroke is the vertical stem (tall Y span)
    bb = t_on.pages[0].strokes[0].bounding_box()
    assert (bb[3] - bb[1]) > 1.0


def test_lowercase_j_omits_dot_retains_stem() -> None:
    t_off, t_on = _synth_pair("j")
    assert len(t_off.pages[0].strokes) == 2
    assert len(t_on.pages[0].strokes) == 1
    bb = t_on.pages[0].strokes[0].bounding_box()
    assert (bb[3] - bb[1]) > 1.0


def test_lowercase_t_omits_crossbar_retains_stem() -> None:
    t_off, t_on = _synth_pair("t")
    assert len(t_off.pages[0].strokes) == 2
    assert len(t_on.pages[0].strokes) == 1
    bb = t_on.pages[0].strokes[0].bounding_box()
    assert (bb[3] - bb[1]) > 2.0


def test_uppercase_T_omits_crossbar_retains_vertical_stem() -> None:
    """Uppercase T stores crossbar first and stem second; MUST keep the taller vertical stem."""
    t_off, t_on = _synth_pair("T")
    assert len(t_off.pages[0].strokes) == 2
    assert len(t_on.pages[0].strokes) == 1
    bb = t_on.pages[0].strokes[0].bounding_box()
    assert (bb[3] - bb[1]) > (bb[2] - bb[0]), f"Expected vertical stem, got bbox {bb}"


def test_lowercase_f_omits_crossbar_retains_stem() -> None:
    t_off, t_on = _synth_pair("f")
    assert len(t_off.pages[0].strokes) == 2
    assert len(t_on.pages[0].strokes) == 1


def test_punctuation_and_symbols_remain_intact() -> None:
    """Punctuation (!, ?, ;, :, ., ,, -) must never be stripped."""
    for sym in ("!", "?", ".", ",", ";", ":", "-"):
        t_off, t_on = _synth_pair(sym)
        assert len(t_on.pages[0].strokes) == len(t_off.pages[0].strokes), f"Symbol {sym!r} changed!"


def test_significance_and_tall_reduce_strokes_and_preserve_word_continuity() -> None:
    conn = sqlite3.connect("database/handwrite_studio.db")
    m = MachineProfile.model_validate_json(
        conn.execute("SELECT config_json FROM machine_profiles WHERE id=1").fetchone()[0]
    ).with_upgraded_speed_defaults()
    conn.close()

    for word in ("significance", "tall"):
        t_off, t_on = _synth_pair(word)
        assert len(t_on.pages[0].strokes) < len(t_off.pages[0].strokes)
        g_on = GCodeGenerator().generate(t_on, m, GCodeGenerationConfig(enable_multipass=True))
        assert g_on.validation_report.is_valid, g_on.validation_report.errors
        assert g_on.pen_lifts == 1
        assert g_on.total_writing_length_mm < GCodeGenerator().generate(
            t_off, m, GCodeGenerationConfig(enable_multipass=True)
        ).total_writing_length_mm


def test_helper_leaves_non_target_chars_untouched() -> None:
    prof = HandwritingProfile(name="t")
    for ch in ("A", "E", "H", "K", "X", "Y", "a", "b", "c", "o"):
        strokes = prof.get_templates_for_char(ch)[0].strokes
        assert _eliminate_secondary_strokes(ch, strokes) == strokes
