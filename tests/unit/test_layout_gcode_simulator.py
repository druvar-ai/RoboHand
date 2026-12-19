"""Unit tests for coordinate transforms, synthesis layout, G-code generation, validation, and simulation."""

from __future__ import annotations

import pytest

from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.gcode.validator import GCodeValidator
from core.geometry.transforms import paper_to_machine_point
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.printer.machine_profile import MachineProfile
from core.simulation.simulator import GCodeSimulator


@pytest.mark.unit
def test_paper_to_machine_coordinate_transform() -> None:
    pt = paper_to_machine_point(
        10.0,
        20.0,
        paper_width_mm=148.0,
        paper_height_mm=195.0,
        origin_x_mm=20.0,
        origin_y_mm=10.0,
        pen_offset_x_mm=5.0,
        pen_offset_y_mm=-2.0,
        orientation="portrait",
    )
    assert pt.x == pytest.approx(25.0)
    assert pt.y == pytest.approx(10.0 + (195.0 - 20.0) + 2.0)


@pytest.mark.unit
def test_synthesis_layout_stays_within_margins_and_paginates() -> None:
    synth = HandwritingSynthesizer()
    long_text = "\n\n".join(
        f"Paragraph {i}: Handwriting trajectory generation tests pagination and margin bounds."
        for i in range(1, 22)
    )
    cfg = SynthesisConfig(
        page_width_mm=148.0,
        page_height_mm=195.0,
        margin_left_mm=12.0,
        margin_top_mm=14.0,
        margin_right_mm=12.0,
        margin_bottom_mm=14.0,
    )
    traj = synth.synthesize(long_text, config=cfg)
    assert traj.total_pages >= 2
    x0, y0, x1, y1 = cfg.usable_writing_box()
    for page in traj.pages:
        for stroke in page.strokes:
            for pt in stroke.points:
                assert x0 - 1e-6 <= pt.x <= x1 + 1e-6
                assert y0 - 1e-6 <= pt.y <= y1 + 1e-6


@pytest.mark.unit
def test_gcode_generator_and_simulator_match_trajectories(default_machine: MachineProfile) -> None:
    traj = HandwritingSynthesizer().synthesize("Sample 123!", config=SynthesisConfig())
    gen = GCodeGenerator().generate(traj, default_machine, GCodeGenerationConfig())
    assert gen.validation_report.is_valid
    assert "G21" in gen.combined_gcode
    assert "G90" in gen.combined_gcode
    assert "M104" not in gen.combined_gcode
    assert "M140" not in gen.combined_gcode
    assert "M109" not in gen.combined_gcode
    assert "M190" not in gen.combined_gcode

    sim = GCodeSimulator().simulate(gen.combined_gcode, default_machine)
    assert sim.out_of_bounds_count == 0
    assert sim.writing_length_mm > 50.0
    assert sim.pen_lifts > 0


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_line,expected_code",
    [
        ("G1 X250.0 Y100.0 Z1.5 F1200", "OUT_OF_BED_X"),
        ("G1 X50.0 Y50.0 Z-2.0 F600", "UNSAFE_Z"),
        ("M104 S200", "FORBIDDEN_COMMAND"),
        ("G1 X50.0 Y50.0 E1.25 F1200", "EXTRUSION_FORBIDDEN"),
        ("M500", "FORBIDDEN_COMMAND"),
        ("M851 Z-1.2", "FORBIDDEN_COMMAND"),
        ("G1 X50.0 Y50.0 F99999", "EXCESSIVE_XY_SPEED"),
        ("XINVALID_CMD 123", "MALFORMED_COMMAND"),
        ("Q99 X10", "UNRECOGNIZED_COMMAND"),
    ],
)
def test_gcode_validator_rejects_unsafe_commands(
    default_machine: MachineProfile,
    bad_line: str,
    expected_code: str,
) -> None:
    gcode = f"G21\nG90\nG0 Z6.000 F600\n{bad_line}\nM84\n"
    report = GCodeValidator().validate(gcode, default_machine)
    assert not report.is_valid
    assert any(err.code == expected_code for err in report.errors)


@pytest.mark.unit
def test_gcode_validator_rejects_xy_before_z_and_rapid_while_pen_down(default_machine: MachineProfile) -> None:
    validator = GCodeValidator()

    xy_before_z = "G21\nG90\nG0 X50.0 Y50.0 F3000\nM84\n"
    rep1 = validator.validate(xy_before_z, default_machine)
    assert not rep1.is_valid
    assert any(e.code == "UNKNOWN_Z_BEFORE_XY" for e in rep1.errors)

    rapid_down = "G21\nG90\nG0 Z6.000 F600\nG1 Z1.500 F600\nG0 X80.0 Y80.0 F3600\nM84\n"
    rep2 = validator.validate(rapid_down, default_machine)
    assert not rep2.is_valid
    assert any(e.code == "RAPID_WHILE_PEN_DOWN" for e in rep2.errors)
