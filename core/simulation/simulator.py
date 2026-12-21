"""G-code motion simulator that parses exact exported G-code for visual preview."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from core.gcode.models import ValidationReport
from core.gcode.validator import GCodeValidator
from core.geometry.strokes import PageTrajectories, Point2D
from core.geometry.transforms import machine_xy_to_paper_point, printable_area_in_page_coords
from core.printer.machine_profile import MachineProfile

_PARAM_RE = re.compile(r"([XYZF])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
_DERIVED_Z_RE = re.compile(
    r"Derived Carriage Z\s*\(mm\)\s*:\s*Down=([+-]?\d+(?:\.\d+)?),\s*Up=([+-]?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_BOOK_HDR_RE = re.compile(r"Book Thickness\s*\(mm\)\s*:\s*([+-]?\d+(?:\.\d+)?)", re.IGNORECASE)
_PAGE_BOOK_RE = re.compile(r"BEGIN PAGE\s+(\d+)\s*\(Book=([+-]?\d+(?:\.\d+)?)mm", re.IGNORECASE)


@dataclass(frozen=True)
class PageBoundsReport:
    """Printable boundary and overflow/clipping inspection for a single page."""

    page_index: int
    page_width_mm: float
    page_height_mm: float
    printable_rect_mm: tuple[float, float, float, float]
    page_overflow_stroke_indices: list[int]
    printable_overflow_stroke_indices: list[int]
    warnings: list[str]

    @property
    def has_overflow(self) -> bool:
        return bool(self.page_overflow_stroke_indices or self.printable_overflow_stroke_indices)

    @property
    def all_overflow_stroke_indices(self) -> set[int]:
        return set(self.page_overflow_stroke_indices) | set(self.printable_overflow_stroke_indices)

    @property
    def out_of_bounds_stroke_indices(self) -> list[int]:
        return sorted(self.all_overflow_stroke_indices)


def inspect_page_printable_bounds(
    page: PageTrajectories,
    machine: MachineProfile | None,
    *,
    orientation: str = "portrait",
    enable_multipass: bool = True,
) -> PageBoundsReport:
    """Check a page's strokes against both physical page boundaries and printer printable bounds."""
    pw, ph = page.width_mm, page.height_mm
    page_overflow: list[int] = []
    print_overflow: list[int] = []
    warnings: list[str] = []

    for idx, st in enumerate(page.strokes):
        for pt in st.points:
            if pt.x < -0.05 or pt.x > pw + 0.05 or pt.y < -0.05 or pt.y > ph + 0.05:
                page_overflow.append(idx)
                break

    if machine is None:
        return PageBoundsReport(
            page_index=page.page_index,
            page_width_mm=pw,
            page_height_mm=ph,
            printable_rect_mm=(0.0, 0.0, pw, ph),
            page_overflow_stroke_indices=page_overflow,
            printable_overflow_stroke_indices=[],
            warnings=(
                [f"Page {page.page_index + 1}: {len(page_overflow)} stroke(s) extend beyond page boundaries ({pw:.0f}×{ph:.0f} mm)."]
                if page_overflow
                else []
            ),
        )

    orient = "landscape" if orientation == "landscape" else "portrait"
    px0, py0, px1, py1 = printable_area_in_page_coords(
        usable_bounds=machine.effective_usable_bounds(),
        paper_width_mm=pw,
        paper_height_mm=ph,
        origin_x_mm=machine.origin_x_mm + machine.paper_start_x_mm,
        origin_y_mm=machine.origin_y_mm + machine.paper_start_y_mm,
        pen_offset_x_mm=machine.pen_offset_x_mm,
        pen_offset_y_mm=machine.pen_offset_y_mm,
        orientation=orient,
    )
    needs_mp, _, _ = machine.requires_multipass(pw, ph, orient)
    multipass_active = enable_multipass and needs_mp

    # In multi-pass mode, the Y-travel axis (page.y in portrait, page.x in landscape) is repositioned across passes,
    # while the cross-axis MUST still remain inside printer travel bounds!
    _, span_y = machine.effective_travel_span()
    for idx, st in enumerate(page.strokes):
        for pt in st.points:
            if multipass_active:
                if orient == "landscape":
                    if pt.y < py0 - 0.05 or pt.y > py1 + 0.05:
                        print_overflow.append(idx)
                        break
                else:
                    if pt.x < px0 - 0.05 or pt.x > px1 + 0.05:
                        print_overflow.append(idx)
                        break
            else:
                if pt.x < px0 - 0.05 or pt.x > px1 + 0.05 or pt.y < py0 - 0.05 or pt.y > py1 + 0.05:
                    print_overflow.append(idx)
                    break

    if page_overflow:
        warnings.append(
            f"Page {page.page_index + 1} clipping: {len(page_overflow)} stroke(s) extend outside page boundaries ({pw:.0f}×{ph:.0f} mm)."
        )
    if print_overflow:
        warnings.append(
            f"Page {page.page_index + 1} printable-area overflow: {len(print_overflow)} stroke(s) fall outside "
            f"Anycubic Kobra 2 Neo printable area [{px0:.1f}..{px1:.1f}, {py0:.1f}..{py1:.1f}] mm on page."
        )
    elif multipass_active:
        warnings.append(
            f"Page {page.page_index + 1} exceeds single-pass Y travel ({span_y:.0f} mm); multi-pass repositioning will split it."
        )

    return PageBoundsReport(
        page_index=page.page_index,
        page_width_mm=pw,
        page_height_mm=ph,
        printable_rect_mm=(px0, py0, px1, py1),
        page_overflow_stroke_indices=page_overflow,
        printable_overflow_stroke_indices=print_overflow,
        warnings=warnings,
    )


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

    def simulate(
        self,
        gcode_text: str,
        machine: MachineProfile,
        *,
        book_thickness_mm: float | None = None,
    ) -> SimulationResult:
        report = self._validator.validate(gcode_text, machine, book_thickness_mm=book_thickness_mm)
        warnings: list[str] = [w.message for w in report.warnings]
        if not report.is_valid:
            warnings.extend(f"ERROR L{e.line_number}: {e.message}" for e in report.errors[:10])

        lines = gcode_text.splitlines()
        z_threshold = (machine.effective_z_pen_up() + machine.effective_z_pen_down()) * 0.5
        cur_z = machine.effective_safe_z()

        # Resolve accurate job-level Z threshold from explicit thickness or generated header
        header_book: float | None = None
        for ln in lines[:35]:
            m_dz = _DERIVED_Z_RE.search(ln)
            if m_dz:
                z_down_h, z_up_h = float(m_dz.group(1)), float(m_dz.group(2))
                z_threshold = (z_down_h + z_up_h) * 0.5
                cur_z = z_up_h
                break
            m_bh = _BOOK_HDR_RE.search(ln)
            if m_bh:
                header_book = float(m_bh.group(1))
        eff_book = book_thickness_mm if book_thickness_mm is not None else header_book
        if eff_book is not None:
            try:
                zp0 = machine.resolve_z_profile(eff_book)
                z_threshold = (zp0.pen_up_z_mm + zp0.pen_down_z_mm) * 0.5
                cur_z = zp0.safe_travel_z_mm
            except Exception:
                pass

        cur_x = 0.0
        cur_y = 0.0
        cur_f = machine.travel_speed_mm_min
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

        for line_idx, raw_line in enumerate(lines, start=1):
            upper = raw_line.upper()
            if "BEGIN PAGE " in upper:
                m_page = re.search(r"BEGIN PAGE\s+(\d+)", upper)
                if m_page:
                    current_page = max(0, int(m_page.group(1)) - 1)
                m_pass = re.search(r"PASS\s+(\d+)", upper)
                if m_pass:
                    current_pass = max(0, int(m_pass.group(1)) - 1)
                    highest_pass = max(highest_pass, current_pass)
                m_pb = _PAGE_BOOK_RE.search(raw_line)
                if m_pb:
                    try:
                        zp_pg = machine.resolve_z_profile(float(m_pb.group(2)))
                        z_threshold = (zp_pg.pen_up_z_mm + zp_pg.pen_down_z_mm) * 0.5
                    except Exception:
                        pass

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
            elif "PAGE TURN CHECKPOINT" in upper:
                pause_events.append(
                    {
                        "line": line_idx,
                        "page_index": current_page,
                        "after_pass": current_pass + 1,
                        "message": raw_line.lstrip("; ").strip(),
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

            if cmd == "G4":
                params = {m.group(1): float(m.group(2)) for m in _PARAM_RE.finditer(code_part)}
                if "P" in params and params["P"] > 0:
                    total_time_s += params["P"] / 1000.0
                elif "S" in params and params["S"] > 0:
                    total_time_s += params["S"]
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
                        machine.is_point_within_effective_bounds(cur_x, cur_y)
                        and machine.is_point_within_effective_bounds(next_x, next_y)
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


def extract_gcode_strokes_in_page_coords(
    gcode_text: str,
    machine: MachineProfile,
    *,
    page_width_mm: float,
    page_height_mm: float,
    orientation: str = "portrait",
    page_index: int = 0,
    book_thickness_mm: float | None = None,
) -> list[list[Point2D]]:
    """Simulate G-code and map pen-down strokes back into page coordinates for verification."""
    sim = GCodeSimulator().simulate(gcode_text, machine, book_thickness_mm=book_thickness_mm)
    segs = sim.segments_for_page(page_index)
    if not segs:
        return []

    ox = machine.origin_x_mm + machine.paper_start_x_mm
    oy = machine.origin_y_mm + machine.paper_start_y_mm
    polylines: list[list[Point2D]] = []
    cur_line: list[Point2D] = []

    for seg in segs:
        if not seg.is_pen_down:
            if cur_line:
                polylines.append(cur_line)
                cur_line = []
            continue
        p0 = machine_xy_to_paper_point(
            seg.x0,
            seg.y0,
            paper_width_mm=page_width_mm,
            paper_height_mm=page_height_mm,
            origin_x_mm=ox,
            origin_y_mm=oy,
            pen_offset_x_mm=machine.pen_offset_x_mm,
            pen_offset_y_mm=machine.pen_offset_y_mm,
            orientation=orientation,
        )
        p1 = machine_xy_to_paper_point(
            seg.x1,
            seg.y1,
            paper_width_mm=page_width_mm,
            paper_height_mm=page_height_mm,
            origin_x_mm=ox,
            origin_y_mm=oy,
            pen_offset_x_mm=machine.pen_offset_x_mm,
            pen_offset_y_mm=machine.pen_offset_y_mm,
            orientation=orientation,
        )
        if not cur_line:
            cur_line = [p0, p1]
        elif math.hypot(p0.x - cur_line[-1].x, p0.y - cur_line[-1].y) < 1e-2:
            cur_line.append(p1)
        else:
            polylines.append(cur_line)
            cur_line = [p0, p1]

    if cur_line:
        polylines.append(cur_line)
    return polylines
