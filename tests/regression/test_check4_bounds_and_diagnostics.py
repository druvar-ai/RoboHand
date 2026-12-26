"""Regression tests for Check 4 writable-margin bounds, diagnostics, and saved machine profile safety."""

from __future__ import annotations

import pytest

from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.gcode.validator import GCodeValidator
from core.geometry.strokes import DocumentTrajectories, PageTrajectories, Point2D, VectorStroke
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile


def _saved_style_machine(**overrides) -> MachineProfile:
    """Mirror the verified saved root/dist Anycubic Kobra 2 Neo profile without touching the DB."""
    base = dict(
        name="Anycubic Kobra 2 Neo (Verified Profile)",
        is_calibrated=True,
        origin_x_mm=48.0,
        origin_y_mm=10.0,
        paper_start_x_mm=0.0,
        paper_start_y_mm=0.0,
        pen_offset_x_mm=50.0,
        pen_offset_y_mm=0.0,
        pen_offset_z_mm=-10.0,
        usable_min_x_mm=10.0,
        usable_max_x_mm=210.0,
        usable_min_y_mm=10.0,
        usable_max_y_mm=210.0,
        bed_width_mm=220.0,
        bed_depth_mm=220.0,
        writing_speed_mm_min=1800.0,
        travel_speed_mm_min=4500.0,
        z_speed_mm_min=600.0,
    )
    base.update(overrides)
    return MachineProfile(**base)


def test_a5_with_saved_profile_passes_check4_with_margins(container) -> None:
    """A5 (148x210) with margins 12/12/14/14 fits X[10,134] Y[24,206] inside usable [10,210]."""
    m = _saved_style_machine()
    pc = PageConfig(preset="A5", margin_left_mm=12.0, margin_right_mm=12.0, margin_top_mm=14.0, margin_bottom_mm=14.0, is_confirmed=True)
    cfg = SynthesisConfig.from_page_config(pc)
    traj = container.synthesizer.synthesize("Hello A5 check 4", config=cfg)
    gen = GCodeGenerator().generate(traj, m, GCodeGenerationConfig(orientation="portrait", enable_multipass=False))
    assert gen.validation_report.is_valid, gen.validation_report.errors

    ready, reasons = GCodeValidator().validate_export_readiness(
        gen.combined_gcode,
        m,
        paper_width_mm=148.0,
        paper_height_mm=210.0,
        margin_left_mm=pc.margin_left_mm,
        margin_right_mm=pc.margin_right_mm,
        margin_top_mm=pc.margin_top_mm,
        margin_bottom_mm=pc.margin_bottom_mm,
        orientation="portrait",
        is_multipass=False,
    )
    assert ready, reasons


def test_a5_without_margins_still_blocked_by_check4(container) -> None:
    """When callers omit margins, strict full-sheet check still flags nx0 = 48 - 50 = -2.0."""
    m = _saved_style_machine()
    pc = PageConfig(preset="A5", is_confirmed=True)
    traj = container.synthesizer.synthesize("Hello A5", config=SynthesisConfig.from_page_config(pc))
    gen = GCodeGenerator().generate(traj, m, GCodeGenerationConfig())
    ready, reasons = GCodeValidator().validate_export_readiness(
        gen.combined_gcode,
        m,
        paper_width_mm=148.0,
        paper_height_mm=210.0,
        orientation="portrait",
        is_multipass=False,
    )
    assert not ready
    assert any("Check 4 failed" in r and "-2.0" in r for r in reasons)


def test_x_min_boundary_blocks_unsafe_left_edge(container) -> None:
    """If margin_left_mm=8 -> nozzle X = 48 + 8 - 50 = 6.0 < 10.0, Check 4 MUST block."""
    m = _saved_style_machine()
    pc = PageConfig(preset="A5", margin_left_mm=8.0, margin_right_mm=12.0, margin_top_mm=14.0, margin_bottom_mm=14.0, is_confirmed=True)
    traj = container.synthesizer.synthesize("Too far left", config=SynthesisConfig.from_page_config(pc))
    gen = GCodeGenerator().generate(traj, m, GCodeGenerationConfig())
    ready, reasons = GCodeValidator().validate_export_readiness(
        gen.combined_gcode,
        m,
        paper_width_mm=148.0,
        paper_height_mm=210.0,
        margin_left_mm=8.0,
        margin_right_mm=12.0,
        margin_top_mm=14.0,
        margin_bottom_mm=14.0,
        orientation="portrait",
        is_multipass=False,
    )
    assert not ready
    assert any("Check 4 failed" in r and "6.0" in r for r in reasons)


def test_x_max_boundary_blocks_overflow_right_edge(container) -> None:
    """If origin_x=130 on 148mm sheet (mr=12) -> nx1 = 130 + 136 - 50 = 216.0 > 210.0."""
    m = _saved_style_machine(origin_x_mm=130.0)
    gcode = "G21\nG90\nG0 Z25.000 F600\nG0 X100.000 Y100.000 F4500\n"
    ready, reasons = GCodeValidator().validate_export_readiness(
        gcode,
        m,
        paper_width_mm=148.0,
        paper_height_mm=210.0,
        margin_left_mm=12.0,
        margin_right_mm=12.0,
        margin_top_mm=14.0,
        margin_bottom_mm=14.0,
        orientation="portrait",
        is_multipass=False,
    )
    assert not ready
    assert any("Check 4 failed" in r and "216.0" in r for r in reasons)


def test_assignment_notebook_single_pass_y_violation_blocked_with_hint() -> None:
    """Assignment Notebook (185x310) exceeds single-pass Y[10,210] and reports clear Y hint."""
    m = _saved_style_machine()
    gcode = "G21\nG90\nG0 Z25.000 F600\nG0 X50.000 Y50.000 F4500\n"
    ready, reasons = GCodeValidator().validate_export_readiness(
        gcode,
        m,
        paper_width_mm=185.0,
        paper_height_mm=310.0,
        margin_left_mm=12.0,
        margin_right_mm=12.0,
        margin_top_mm=14.0,
        margin_bottom_mm=14.0,
        orientation="portrait",
        is_multipass=False,
    )
    assert not ready
    assert any("Check 4 failed" in r and "multi-pass" in r.lower() and "306.0" in r for r in reasons)


def test_assignment_notebook_multipass_exports_safely_within_limits(container) -> None:
    """Assignment Notebook (185x310) passes when multi-pass keeps all nozzle coordinates inside [10,210]."""
    m = _saved_style_machine()
    pc = PageConfig(preset="Assignment Notebook", margin_left_mm=12.0, margin_right_mm=12.0, margin_top_mm=14.0, margin_bottom_mm=14.0, is_confirmed=True)
    long_txt = "\n".join(f"Line {i:02d}: Assignment multi-pass verification." for i in range(1, 28))
    traj = container.synthesizer.synthesize(long_txt, config=SynthesisConfig.from_page_config(pc))
    gen = GCodeGenerator().generate(traj, m, GCodeGenerationConfig(enable_multipass=True))
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert gen.pass_count >= 2
    assert "G28 X Y" in gen.combined_gcode
    assert "G4 P3000" in gen.combined_gcode

    ready, reasons = GCodeValidator().validate_export_readiness(
        gen.combined_gcode,
        m,
        paper_width_mm=185.0,
        paper_height_mm=310.0,
        margin_left_mm=12.0,
        margin_right_mm=12.0,
        margin_top_mm=14.0,
        margin_bottom_mm=14.0,
        orientation="portrait",
        is_multipass=True,
    )
    assert ready, reasons


def test_diagnostic_reports_page_coord_type_motion_and_origin() -> None:
    """Validator reports page number, nozzle & pen-tip coords, writing/travel, and block context."""
    m = _saved_style_machine()
    gcode = "\n".join(
        [
            "G21",
            "G90",
            "G0 Z35.000 F600",
            "; --- BEGIN PAGE 2 (Book=14.00 mm) ---",
            "; Section 1 / Block header",
            "G0 X-5.000 Y100.000 F4500",
            "G1 Z24.000 F600",
            "G1 X5.000 Y100.000 F1800",
        ]
    )
    rep = GCodeValidator().validate(gcode, m)
    assert not rep.is_valid
    msgs = [e.message for e in rep.errors]
    assert any("Page 2" in msg and "[travel]" in msg and "nozzle (-5.00, 100.00)" in msg and "pen-tip (45.00, 100.00)" in msg for msg in msgs)
    assert any("Page 2" in msg and "[writing]" in msg and "nozzle (5.00, 100.00)" in msg and "pen-tip (55.00, 100.00)" in msg for msg in msgs)


def test_multipage_and_landscape_and_repeated_layout_export(container) -> None:
    """Multi-page doc, portrait->landscape swap, and repeated validation work cleanly."""
    m = _saved_style_machine()
    # 1. Multi-page A5 portrait
    pc_a5 = PageConfig(preset="A5", margin_left_mm=12.0, margin_right_mm=12.0, margin_top_mm=14.0, margin_bottom_mm=14.0, is_confirmed=True)
    traj_mp = container.synthesizer.synthesize("Page one line\fPage two line", config=SynthesisConfig.from_page_config(pc_a5))
    gen_mp = GCodeGenerator().generate(traj_mp, m, GCodeGenerationConfig(orientation="portrait"))
    assert gen_mp.page_count == 2
    assert "G28 X Y" in gen_mp.combined_gcode
    assert "G4 P3000" in gen_mp.combined_gcode
    ok_mp, r_mp = GCodeValidator().validate_export_readiness(
        gen_mp.combined_gcode,
        m,
        paper_width_mm=148.0,
        paper_height_mm=210.0,
        margin_left_mm=12.0,
        margin_right_mm=12.0,
        margin_top_mm=14.0,
        margin_bottom_mm=14.0,
        orientation="portrait",
        is_multipass=False,
    )
    assert ok_mp, r_mp

    # 2. Switch to landscape A5: 210x148 -> paper_to_machine swaps X/Y so X gets height (148) and Y gets width (210)
    ok_land, _r_land = GCodeValidator().validate_export_readiness(
        gen_mp.combined_gcode,
        m,
        paper_width_mm=148.0,
        paper_height_mm=210.0,
        margin_left_mm=12.0,
        margin_right_mm=12.0,
        margin_top_mm=14.0,
        margin_bottom_mm=14.0,
        orientation="landscape",
        is_multipass=False,
    )
    # In landscape orientation: usable Y[10+12, 10+(148-12)] = [22, 146] OK,
    # usable X[48+14-50, 48+(210-14)-50] = [12, 194] OK
    assert ok_land, _r_land


def test_four_edges_within_margins_valid() -> None:
    """Strokes placed right at all four printable margin corners pass on A5 portrait."""
    m = _saved_style_machine()
    ml, mr, mt, mb = 12.0, 12.0, 14.0, 14.0
    pw, ph = 148.0, 210.0
    rect_stroke = VectorStroke(
        points=[
            Point2D(x=ml, y=mt),
            Point2D(x=pw - mr, y=mt),
            Point2D(x=pw - mr, y=ph - mb),
            Point2D(x=ml, y=ph - mb),
            Point2D(x=ml, y=mt),
        ],
        is_pen_down=True,
    )
    page = PageTrajectories(
        page_index=0,
        width_mm=pw,
        height_mm=ph,
        margin_left_mm=ml,
        margin_right_mm=mr,
        margin_top_mm=mt,
        margin_bottom_mm=mb,
        strokes=[rect_stroke],
    )
    traj = DocumentTrajectories(pages=[page], seed=1, profile_name="edge_test")
    gen = GCodeGenerator().generate(traj, m, GCodeGenerationConfig(orientation="portrait", enable_multipass=False))
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert gen.validation_report.min_x_seen == pytest.approx(10.0, abs=0.01)
    assert gen.validation_report.max_x_seen == pytest.approx(134.0, abs=0.01)
    assert gen.validation_report.min_y_seen == pytest.approx(24.0, abs=0.01)
    assert gen.validation_report.max_y_seen == pytest.approx(206.0, abs=0.01)

    ready, reasons = GCodeValidator().validate_export_readiness(
        gen.combined_gcode,
        m,
        paper_width_mm=pw,
        paper_height_mm=ph,
        margin_left_mm=ml,
        margin_right_mm=mr,
        margin_top_mm=mt,
        margin_bottom_mm=mb,
        orientation="portrait",
        is_multipass=False,
    )
    assert ready, reasons
