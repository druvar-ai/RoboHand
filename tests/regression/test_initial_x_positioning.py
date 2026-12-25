"""Regression tests verifying initial X-axis positioning and zero unnecessary rightward travel."""

from __future__ import annotations

import re
from pathlib import Path

from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import DocumentTrajectories, PageTrajectories, Point2D, VectorStroke
from core.geometry.transforms import paper_to_machine_point
from core.printer.machine_profile import MachineProfile

_COORD_RE = re.compile(r"([XYZ])([+-]?\d+(?:\.\d+)?)")


def _parse_moves(gcode: str) -> list[tuple[str, dict[str, float]]]:
    moves: list[tuple[str, dict[str, float]]] = []
    for raw in gcode.splitlines():
        line = raw.split(";", 1)[0].strip().upper()
        if line.startswith(("G0 ", "G1 ")):
            cmd = line.split()[0]
            coords = {m.group(1): float(m.group(2)) for m in _COORD_RE.finditer(line)}
            moves.append((cmd, coords))
    return moves


def _template_machine() -> MachineProfile:
    p = Path("profiles/machines/anycubic_kobra_2_neo.json")
    return MachineProfile.model_validate_json(p.read_text(encoding="utf-8"))


def test_first_stroke_starts_at_exact_xy_with_no_extra_rightward_travel() -> None:
    machine = _template_machine()
    margin_l = 12.0
    s1 = VectorStroke(
        points=[Point2D(x=margin_l, y=22.0), Point2D(x=margin_l + 25.0, y=22.0)],
        is_pen_down=True,
    )
    s2 = VectorStroke(
        points=[Point2D(x=margin_l, y=32.0), Point2D(x=margin_l + 30.0, y=32.0)],
        is_pen_down=True,
    )
    page = PageTrajectories(
        page_index=0,
        width_mm=148.0,
        height_mm=195.0,
        margin_left_mm=margin_l,
        margin_top_mm=14.0,
        margin_right_mm=12.0,
        margin_bottom_mm=14.0,
        strokes=[s1, s2],
    )
    traj = DocumentTrajectories(profile_name="test", seed=1, pages=[page])
    cfg = GCodeGenerationConfig()
    gen = GCodeGenerator().generate(traj, machine, cfg)
    assert gen.validation_report.is_valid

    expected_s1_start = paper_to_machine_point(
        s1.points[0].x,
        s1.points[0].y,
        paper_width_mm=page.width_mm,
        paper_height_mm=page.height_mm,
        origin_x_mm=machine.origin_x_mm + machine.paper_start_x_mm,
        origin_y_mm=machine.origin_y_mm + machine.paper_start_y_mm,
        pen_offset_x_mm=machine.pen_offset_x_mm,
        pen_offset_y_mm=machine.pen_offset_y_mm,
        orientation=cfg.orientation,
    )
    expected_s1_end = paper_to_machine_point(
        s1.points[1].x,
        s1.points[1].y,
        paper_width_mm=page.width_mm,
        paper_height_mm=page.height_mm,
        origin_x_mm=machine.origin_x_mm + machine.paper_start_x_mm,
        origin_y_mm=machine.origin_y_mm + machine.paper_start_y_mm,
        pen_offset_x_mm=machine.pen_offset_x_mm,
        pen_offset_y_mm=machine.pen_offset_y_mm,
        orientation=cfg.orientation,
    )
    expected_s2_start = paper_to_machine_point(
        s2.points[0].x,
        s2.points[0].y,
        paper_width_mm=page.width_mm,
        paper_height_mm=page.height_mm,
        origin_x_mm=machine.origin_x_mm + machine.paper_start_x_mm,
        origin_y_mm=machine.origin_y_mm + machine.paper_start_y_mm,
        pen_offset_x_mm=machine.pen_offset_x_mm,
        pen_offset_y_mm=machine.pen_offset_y_mm,
        orientation=cfg.orientation,
    )

    moves = _parse_moves(gen.combined_gcode)
    z_down = machine.effective_z_pen_down()
    z_safe = machine.effective_safe_z()

    # All moves prior to first XY move must be Z-only safe lift moves (no stray X travel)
    xy_moves = [(idx, cmd, coords) for idx, (cmd, coords) in enumerate(moves) if "X" in coords or "Y" in coords]
    assert xy_moves
    first_xy_idx, first_xy_cmd, first_xy = xy_moves[0]
    assert first_xy_cmd == "G0"
    assert abs(first_xy["X"] - expected_s1_start.x) < 1e-3
    assert abs(first_xy["Y"] - expected_s1_start.y) < 1e-3

    # Verify pen stayed raised at safe travel Z during initial XY move
    z_before = [c["Z"] for _, c in moves[:first_xy_idx] if "Z" in c]
    assert z_before and z_before[-1] >= z_safe - 1e-3

    # Verify pen lowers to z_down at that exact starting XY before writing s1_end
    first_down_idx = next(
        idx for idx, (cmd, c) in enumerate(moves) if cmd == "G1" and "Z" in c and abs(c["Z"] - z_down) < 1e-3
    )
    assert first_down_idx > first_xy_idx
    assert xy_moves[1][1] == "G1"
    assert abs(xy_moves[1][2]["X"] - expected_s1_end.x) < 1e-3
    assert abs(xy_moves[1][2]["Y"] - expected_s1_end.y) < 1e-3

    # Subsequent stroke retains exact original X/Y coordinates
    assert xy_moves[2][1] == "G0"
    assert abs(xy_moves[2][2]["X"] - expected_s2_start.x) < 1e-3
    assert abs(xy_moves[2][2]["Y"] - expected_s2_start.y) < 1e-3


def test_multipage_and_multipass_have_no_extra_initial_rightward_x_move() -> None:
    machine = _template_machine()
    pages = [
        PageTrajectories(
            page_index=i,
            width_mm=210.0,
            height_mm=297.0,
            margin_left_mm=15.0,
            margin_top_mm=15.0,
            margin_right_mm=15.0,
            margin_bottom_mm=15.0,
            strokes=[
                VectorStroke(points=[Point2D(x=15.0, y=25.0), Point2D(x=45.0, y=25.0)], is_pen_down=True),
                VectorStroke(points=[Point2D(x=15.0, y=240.0), Point2D(x=45.0, y=240.0)], is_pen_down=True),
            ],
        )
        for i in range(2)
    ]
    traj = DocumentTrajectories(profile_name="mp", seed=7, pages=pages)
    gen = GCodeGenerator().generate(traj, machine, GCodeGenerationConfig(enable_multipass=True))
    assert gen.validation_report.is_valid
    assert gen.page_count == 2

    moves = _parse_moves(gen.combined_gcode)
    first_xy = next(c for _, c in moves if "X" in c or "Y" in c)
    # origin_x(75) - pen_offset_x(65) + margin_left(15) = 25.0 mm
    assert abs(first_xy["X"] - 25.0) < 1e-3
    # Homing transitions preserved between pages/sections
    assert "G28 X Y" in gen.combined_gcode
    assert "G4 P3000" in gen.combined_gcode


def test_50mm_x_and_minus_10mm_z_offsets_verify_pen_tip_and_clearance() -> None:
    from core.geometry.transforms import nozzle_to_pen_tip_xy

    base = _template_machine()
    machine = base.model_copy(
        update={
            "pen_offset_x_mm": 50.0,
            "pen_offset_y_mm": 0.0,
            "pen_offset_z_mm": -10.0,
            "origin_x_mm": 60.0,  # usable_min_x(10.0) + pen_offset_x(50.0)
            "origin_y_mm": 10.0,
        }
    )
    margin_l = 12.0
    s1 = VectorStroke(
        points=[Point2D(x=margin_l, y=22.0), Point2D(x=margin_l + 30.0, y=22.0)],
        is_pen_down=True,
    )
    page = PageTrajectories(
        page_index=0,
        width_mm=148.0,
        height_mm=195.0,
        margin_left_mm=margin_l,
        margin_top_mm=14.0,
        margin_right_mm=12.0,
        margin_bottom_mm=14.0,
        strokes=[s1],
    )
    gen = GCodeGenerator().generate(
        DocumentTrajectories(profile_name="xz_50_10", seed=1, pages=[page]),
        machine,
        GCodeGenerationConfig(),
    )
    assert gen.validation_report.is_valid

    moves = _parse_moves(gen.combined_gcode)
    first_xy = next(c for _, c in moves if "X" in c or "Y" in c)
    # Nozzle carriage moves to 60 + 12 - 50 = 22.0 mm
    assert abs(first_xy["X"] - 22.0) < 1e-3
    assert abs(first_xy["Y"] - 183.0) < 1e-3

    # Physical pen tip = nozzle + offset = (22 + 50, 183 + 0) = (72.0, 183.0)
    pen_tip = nozzle_to_pen_tip_xy(
        first_xy["X"],
        first_xy["Y"],
        offset_x_mm=machine.pen_offset_x_mm,
        offset_y_mm=machine.pen_offset_y_mm,
    )
    assert abs(pen_tip.x - (machine.origin_x_mm + margin_l)) < 1e-3
    assert abs(pen_tip.y - (machine.origin_y_mm + (page.height_mm - 22.0))) < 1e-3

    # Z-axis offset (-10 mm) keeps nozzle 10 mm above the 0.1 mm paper surface at pen-down
    z_down = machine.effective_z_pen_down()
    assert abs(z_down - (machine.paper_thickness_mm + 10.0)) < 1e-3
    first_down = next(c["Z"] for cmd, c in moves if cmd == "G1" and "Z" in c)
    assert abs(first_down - z_down) < 1e-3

    # Guardrail: +50 mm X offset with origin_x=20 mm must fail bounds validation (nozzle X=-18 mm)
    bad_machine = machine.model_copy(update={"origin_x_mm": 20.0})
    bad_gen = GCodeGenerator().generate(
        DocumentTrajectories(profile_name="bad_x", seed=1, pages=[page]),
        bad_machine,
        GCodeGenerationConfig(),
    )
    assert not bad_gen.validation_report.is_valid

