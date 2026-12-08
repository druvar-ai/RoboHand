"""G-code motion simulator that parses exact exported G-code for visual preview."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from core.gcode.models import ValidationReport
from core.gcode.validator import GCodeValidator
from core.printer.machine_profile import MachineProfile

_PARAM_RE = re.compile(r"([XYZF])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")


@dataclass(frozen=True)
class SimSegment:
    """Single simulated motion segment in machine bed coordinates (mm)."""

    x0: float
    y0: float
    z0: float
    x1: float
    y1: float
    z1: float
    is_pen_down: bool
    feedrate_mm_min: float
    page_index: int
    pass_index: int = 0
    out_of_bounds: bool = False

    @property
    def length_xy(self) -> float:
        return math.hypot(self.x1 - self.x0, self.y1 - self.y0)


@dataclass
class SimulationResult:
    """Complete parsed simulation output representing exact G-code trajectories."""

    segments: list[SimSegment] = field(default_factory=list)
    page_count: int = 1
    pass_count: int = 1
    pause_events: list[dict] = field(default_factory=list)
    writing_length_mm: float = 0.0
    travel_length_mm: float = 0.0
    pen_lifts: int = 0
    estimated_duration_s: float = 0.0
    out_of_bounds_count: int = 0
    warnings: list[str] = field(default_factory=list)
    validation_report: ValidationReport | None = None

    def segments_for_page(self, page_index: int) -> list[SimSegment]:
        return [s for s in self.segments if s.page_index == page_index]

    def segments_for_pass(self, pass_index: int) -> list[SimSegment]:
        return [s for s in self.segments if s.pass_index == pass_index]


class GCodeSimulator:
    """Parses G-code commands into motion segments and estimates duration/bounds."""

    def __init__(self, validator: GCodeValidator | None = None) -> None:
        self._validator = validator or GCodeValidator()

    def simulate(self, gcode_text: str, machine: MachineProfile) -> SimulationResult:
        report = self._validator.validate(gcode_text, machine)
        warnings: list[str] = [w.message for w in report.warnings]
        if not report.is_valid:
            warnings.extend(f"ERROR L{e.line_number}: {e.message}" for e in report.errors[:10])

        cur_x = 0.0
        cur_y = 0.0
        cur_z = machine.effective_safe_z()
        cur_f = machine.travel_speed_mm_min
        z_threshold = (machine.effective_z_pen_up() + machine.effective_z_pen_down()) * 0.5
        was_pen_down = False
        current_page = 0
        current_pass = 0
        highest_pass = 0
        pause_events: list[dict] = []

        segments: list[SimSegment] = []
        writing_mm = 0.0
        travel_mm = 0.0
        pen_lifts = 0
        total_time_s = 0.0
        oob_count = 0

        for line_idx, raw_line in enumerate(gcode_text.splitlines(), start=1):
            upper = raw_line.upper()
            if "BEGIN PAGE " in upper:
                m_page = re.search(r"BEGIN PAGE\s+(\d+)", upper)
                if m_page:
                    current_page = max(0, int(m_page.group(1)) - 1)
                m_pass = re.search(r"PASS\s+(\d+)", upper)
                if m_pass:
                    current_pass = max(0, int(m_pass.group(1)) - 1)
                    highest_pass = max(highest_pass, current_pass)

            if "REPOSITION CHECKPOINT" in upper:
                pause_events.append(
                    {
                        "line": line_idx,
                        "page_index": current_page,
                        "after_pass": current_pass + 1,
                        "message": "Y-axis writing region completed. Reposition your notebook.",
                        "is_pen_down": was_pen_down,
                    }
                )

            code_part = raw_line.split(";", 1)[0].strip().upper()
            if not code_part:
                continue

            tokens = code_part.split()
            cmd = tokens[0]

            if cmd == "G28":
                axes = tokens[1:]
                if not axes or "X" in axes:
                    cur_x = 0.0
                if not axes or "Y" in axes:
                    cur_y = 0.0
                if not axes or "Z" in axes:
                    cur_z = 0.0
                total_time_s += 4.0
                continue

            if cmd in {"M0", "M25"}:
                pause_events.append(
                    {
                        "line": line_idx,
                        "page_index": current_page,
                        "after_pass": current_pass + 1,
                        "message": f"Firmware pause command ({cmd})",
                        "is_pen_down": was_pen_down,
                    }
                )
                continue

            if cmd not in {"G0", "G1"}:
                continue

            params = {m.group(1): float(m.group(2)) for m in _PARAM_RE.finditer(code_part)}
            next_x = params.get("X", cur_x)
            next_y = params.get("Y", cur_y)
            next_z = params.get("Z", cur_z)
            if "F" in params and params["F"] > 0:
                cur_f = params["F"]

            dx = next_x - cur_x
            dy = next_y - cur_y
            dz = next_z - cur_z
            dist_3d = math.sqrt(dx * dx + dy * dy + dz * dz)
            dist_xy = math.hypot(dx, dy)

            is_pen_down = next_z <= z_threshold
            if was_pen_down and not is_pen_down:
                pen_lifts += 1
            was_pen_down = is_pen_down

            if dist_xy > 1e-6:
                oob = False
                if is_pen_down:
                    oob = not (
                        machine.is_point_within_usable_bounds(cur_x, cur_y)
                        and machine.is_point_within_usable_bounds(next_x, next_y)
                    )
                    writing_mm += dist_xy
                else:
                    oob = (
                        next_x < 0 or next_x > machine.bed_width_mm
                        or next_y < 0 or next_y > machine.bed_depth_mm
                    )
                    travel_mm += dist_xy
                if oob:
                    oob_count += 1
                segments.append(
                    SimSegment(
                        x0=cur_x,
                        y0=cur_y,
                        z0=cur_z,
                        x1=next_x,
                        y1=next_y,
                        z1=next_z,
                        is_pen_down=is_pen_down,
                        feedrate_mm_min=cur_f,
                        page_index=current_page,
                        pass_index=current_pass,
                        out_of_bounds=oob,
                    )
                )

            if dist_3d > 0 and cur_f > 0:
                total_time_s += (dist_3d / (cur_f / 60.0)) * 1.15

            cur_x, cur_y, cur_z = next_x, next_y, next_z

        page_count = max((s.page_index for s in segments), default=0) + 1
        pass_count = max(highest_pass, max((s.pass_index for s in segments), default=0)) + 1
        return SimulationResult(
            segments=segments,
            page_count=page_count,
            pass_count=pass_count,
            pause_events=pause_events,
            writing_length_mm=round(writing_mm, 2),
            travel_length_mm=round(travel_mm, 2),
            pen_lifts=pen_lifts,
            estimated_duration_s=round(total_time_s, 1),
            out_of_bounds_count=oob_count,
            warnings=warnings,
            validation_report=report,
        )
