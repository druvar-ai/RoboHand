"""Authoritative geometric & hardware coordinate transformations for HandWrite Studio.

Offset Sign Convention (Anycubic Kobra 2 Neo with external side-mounted pen clamp):
    offset = (offset_x_mm, offset_y_mm, offset_z_mm) represents the **pen-tip position
    relative to the nozzle-tip position** in printer bed coordinates:
        pen_world    = nozzle_carriage_world + offset
        nozzle_world = pen_target_world - offset

    With nominal Anycubic Kobra 2 Neo side-clamp values:
        offset_x_mm = +65.0  -> pen tip sits 65.0 mm to the RIGHT (+X) of nozzle
        offset_y_mm =   0.0  -> pen tip is aligned in Y with nozzle
        offset_z_mm = -10.0  -> pen tip extends 10.0 mm BELOW (-Z) nozzle

    Therefore, to place the pen tip at target paper surface Z_paper = 14.0 mm,
    the nozzle carriage G-code Z coordinate becomes:
        nozzle_z = Z_paper - (-10.0) = 24.0 mm
    keeping the nozzle tip 10.0 mm above the notebook while the pen tip contacts 14.0 mm.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Literal

from core.geometry.strokes import Point2D, VectorStroke

OFFSET_CONVENTION: str = "pen_tip_relative_to_nozzle"
NOMINAL_PEN_OFFSET_X_MM: float = 65.0
NOMINAL_PEN_OFFSET_Y_MM: float = 0.0
NOMINAL_PEN_OFFSET_Z_MM: float = -10.0
DEFAULT_REQUIRED_NOZZLE_CLEARANCE_MM: float = 10.0


@dataclass(frozen=True)
class CarriagePoint3D:
    """Complete transformed XYZ command in nozzle-carriage space alongside pen-tip position."""

    nozzle_x_mm: float
    nozzle_y_mm: float
    nozzle_z_mm: float
    pen_x_mm: float
    pen_y_mm: float
    pen_z_mm: float
    nozzle_clearance_over_paper_mm: float


@dataclass(frozen=True)
class ZCompensationProfile:
    """Resolved per-page physical surface and nozzle-carriage Z heights (mm)."""

    book_thickness_mm: float
    surface_z_mm: float
    pen_offset_z_mm: float
    writing_pressure_offset_mm: float
    pen_down_z_mm: float
    pen_up_z_mm: float
    safe_travel_z_mm: float
    nozzle_clearance_mm: float
    mount_clearance_mm: float


def compute_height_compensation_z(
    *,
    reference_z_mm: float = 0.0,
    plate_stack_mm: float = 0.0,
    book_thickness_mm: float = 0.0,
    pen_offset_z_mm: float = NOMINAL_PEN_OFFSET_Z_MM,
    writing_pressure_offset_mm: float = 0.0,
    pen_lift_height_mm: float = 5.0,
    safe_travel_lift_mm: float = 12.0,
    mount_lowest_body_below_nozzle_mm: float = 2.0,
    min_nozzle_clearance_mm: float = 2.5,
    min_mount_clearance_mm: float = 1.0,
    min_z_mm: float = 0.0,
    max_z_mm: float = 250.0,
) -> ZCompensationProfile:
    """Compute safe nozzle-carriage Z heights from pen mounting geometry and book thickness.

    Because the pen tip sits below the nozzle (`pen_offset_z_mm < 0`, e.g. -10.0 mm),
    to place the pen tip at `target_pen_z = surface_z + pressure_offset`, the carriage Z is:
        carriage_z = target_pen_z - pen_offset_z_mm  (= target_pen_z + |pen_offset_z_mm|)
    """
    for label, val in (
        ("reference_z_mm", reference_z_mm),
        ("plate_stack_mm", plate_stack_mm),
        ("book_thickness_mm", book_thickness_mm),
        ("pen_offset_z_mm", pen_offset_z_mm),
        ("writing_pressure_offset_mm", writing_pressure_offset_mm),
        ("pen_lift_height_mm", pen_lift_height_mm),
        ("safe_travel_lift_mm", safe_travel_lift_mm),
        ("mount_lowest_body_below_nozzle_mm", mount_lowest_body_below_nozzle_mm),
        ("min_z_mm", min_z_mm),
        ("max_z_mm", max_z_mm),
    ):
        if not math.isfinite(val):
            raise ValueError(f"Non-finite Z compensation input for '{label}': {val}")

    if book_thickness_mm < 0.0:
        raise ValueError(f"Book/page thickness cannot be negative ({book_thickness_mm:.2f} mm).")
    if plate_stack_mm < 0.0:
        raise ValueError(f"Base plate/spacer thickness cannot be negative ({plate_stack_mm:.2f} mm).")
    if pen_offset_z_mm >= 0.0:
        raise ValueError(
            f"Invalid pen vertical offset ({pen_offset_z_mm:+.2f} mm): pen tip must extend below nozzle tip (negative Z)."
        )
    if pen_lift_height_mm < 1.5:
        raise ValueError(f"Pen lift height ({pen_lift_height_mm:.2f} mm) must be at least 1.5 mm to avoid dragging.")
    if safe_travel_lift_mm < pen_lift_height_mm:
        raise ValueError(
            f"Safe travel lift ({safe_travel_lift_mm:.2f} mm) must be >= pen lift height ({pen_lift_height_mm:.2f} mm)."
        )

    surface_z = round(float(reference_z_mm) + float(plate_stack_mm) + float(book_thickness_mm), 3)
    target_pen_down_z = surface_z + float(writing_pressure_offset_mm)
    pen_down_z = round(target_pen_down_z - float(pen_offset_z_mm), 3)
    pen_up_z = round(pen_down_z + float(pen_lift_height_mm), 3)
    safe_travel_z = round(pen_down_z + float(safe_travel_lift_mm), 3)

    nozzle_clearance = round(pen_down_z - surface_z, 3)
    mount_clearance = round(nozzle_clearance - float(mount_lowest_body_below_nozzle_mm), 3)

    if nozzle_clearance < min_nozzle_clearance_mm - 0.05:
        raise ValueError(
            f"Nozzle clearance above book surface ({nozzle_clearance:.2f} mm) is below safe minimum "
            f"({min_nozzle_clearance_mm:.1f} mm); nozzle risks colliding with writing surface."
        )
    if mount_clearance < min_mount_clearance_mm - 0.05:
        raise ValueError(
            f"Pen mount body clearance above book surface ({mount_clearance:.2f} mm) is below safe minimum "
            f"({min_mount_clearance_mm:.1f} mm); risk of mount collision."
        )
    if pen_down_z < min_z_mm:
        raise ValueError(
            f"Computed pen-down carriage Z ({pen_down_z:.3f} mm) is below minimum allowed Z ({min_z_mm:.2f} mm)."
        )
    if safe_travel_z > max_z_mm:
        raise ValueError(
            f"Computed safe travel Z ({safe_travel_z:.3f} mm) for book thickness {book_thickness_mm:.1f} mm "
            f"exceeds printer Z limit ({max_z_mm:.1f} mm)."
        )

    return ZCompensationProfile(
        book_thickness_mm=round(float(book_thickness_mm), 3),
        surface_z_mm=surface_z,
        pen_offset_z_mm=round(float(pen_offset_z_mm), 3),
        writing_pressure_offset_mm=round(float(writing_pressure_offset_mm), 3),
        pen_down_z_mm=pen_down_z,
        pen_up_z_mm=pen_up_z,
        safe_travel_z_mm=safe_travel_z,
        nozzle_clearance_mm=nozzle_clearance,
        mount_clearance_mm=mount_clearance,
    )


def transform_stroke(
    stroke: VectorStroke,
    *,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    slant_deg: float = 0.0,
    translate_x: float = 0.0,
    translate_y: float = 0.0,
    baseline_jitter_y: float = 0.0,
) -> VectorStroke:
    """Apply scaling, horizontal slant shear around baseline (y=0), and translation.

    In page-down Y convention (up is negative y, down is positive y), a positive
    rightward slant shifts top points (y < 0) rightward (+x), so:
        x' = x * scale_x - y * scale_y * tan(slant_rad) + translate_x
        y' = y * scale_y + translate_y + baseline_jitter_y
    """
    tan_slant = math.tan(math.radians(slant_deg))
    transformed: list[Point2D] = []
    for pt in stroke.points:
        sx = pt.x * scale_x
        sy = pt.y * scale_y
        nx = sx - sy * tan_slant + translate_x
        ny = sy + translate_y + baseline_jitter_y
        transformed.append(Point2D(x=nx, y=ny))
    return VectorStroke(
        points=transformed,
        is_pen_down=stroke.is_pen_down,
        is_inferred=stroke.is_inferred,
        is_diagram=stroke.is_diagram,
        word_id=stroke.word_id,
        source=stroke.source,
    )


def paper_to_bed_pen_point(
    paper_x_mm: float,
    paper_y_mm: float,
    *,
    paper_width_mm: float,
    paper_height_mm: float,
    origin_x_mm: float,
    origin_y_mm: float,
    orientation: Literal["portrait", "landscape"] = "portrait",
) -> Point2D:
    """Map page coordinates (top-left origin, +Y down) to physical bed coordinates of the PEN TIP."""
    if orientation == "landscape":
        pen_bed_x = origin_x_mm + paper_y_mm
        pen_bed_y = origin_y_mm + paper_x_mm
    else:
        pen_bed_x = origin_x_mm + paper_x_mm
        pen_bed_y = origin_y_mm + (paper_height_mm - paper_y_mm)
    return Point2D(x=pen_bed_x, y=pen_bed_y)


def pen_to_nozzle_carriage_xy(
    pen_bed_x_mm: float,
    pen_bed_y_mm: float,
    *,
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
) -> Point2D:
    """Convert target physical pen-tip bed XY into G-code nozzle carriage XY (pen - offset)."""
    return Point2D(
        x=float(pen_bed_x_mm) - float(offset_x_mm),
        y=float(pen_bed_y_mm) - float(offset_y_mm),
    )


def nozzle_to_pen_tip_xy(
    nozzle_x_mm: float,
    nozzle_y_mm: float,
    *,
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
) -> Point2D:
    """Convert G-code nozzle carriage XY into physical pen-tip bed XY (nozzle + offset)."""
    return Point2D(
        x=float(nozzle_x_mm) + float(offset_x_mm),
        y=float(nozzle_y_mm) + float(offset_y_mm),
    )


def compute_nozzle_clearance_mm(
    nozzle_z_mm: float,
    paper_surface_z_mm: float,
) -> float:
    """Return vertical distance (mm) from nozzle tip down to physical paper surface."""
    return round(float(nozzle_z_mm) - float(paper_surface_z_mm), 3)


def pen_to_nozzle_carriage_xyz(
    pen_bed_x_mm: float,
    pen_bed_y_mm: float,
    pen_bed_z_mm: float,
    *,
    offset_x_mm: float = NOMINAL_PEN_OFFSET_X_MM,
    offset_y_mm: float = NOMINAL_PEN_OFFSET_Y_MM,
    offset_z_mm: float = NOMINAL_PEN_OFFSET_Z_MM,
    paper_surface_z_mm: float = 0.0,
) -> CarriagePoint3D:
    """Convert physical pen-tip target (X, Y, Z) into authoritative nozzle-carriage (X, Y, Z)."""
    nozzle_xy = pen_to_nozzle_carriage_xy(
        pen_bed_x_mm,
        pen_bed_y_mm,
        offset_x_mm=offset_x_mm,
        offset_y_mm=offset_y_mm,
    )
    nozzle_z = float(pen_bed_z_mm) - float(offset_z_mm)
    clearance = compute_nozzle_clearance_mm(nozzle_z, paper_surface_z_mm)
    return CarriagePoint3D(
        nozzle_x_mm=round(nozzle_xy.x, 4),
        nozzle_y_mm=round(nozzle_xy.y, 4),
        nozzle_z_mm=round(nozzle_z, 4),
        pen_x_mm=round(float(pen_bed_x_mm), 4),
        pen_y_mm=round(float(pen_bed_y_mm), 4),
        pen_z_mm=round(float(pen_bed_z_mm), 4),
        nozzle_clearance_over_paper_mm=clearance,
    )


def paper_to_machine_point(
    paper_x_mm: float,
    paper_y_mm: float,
    *,
    paper_width_mm: float,
    paper_height_mm: float,
    origin_x_mm: float,
    origin_y_mm: float,
    pen_offset_x_mm: float = 0.0,
    pen_offset_y_mm: float = 0.0,
    orientation: str = "portrait",
) -> Point2D:
    """Map page coordinates (top-left origin, +Y down) to G-code nozzle carriage XY (+Y rear).

    First resolves physical pen-tip coordinates anchored at (origin_x_mm, origin_y_mm),
    then subtracts signed pen offsets (pen_tip_relative_to_nozzle):
        nozzle_x = pen_bed_x - pen_offset_x_mm
        nozzle_y = pen_bed_y - pen_offset_y_mm
    """
    orient: Literal["portrait", "landscape"] = "landscape" if orientation == "landscape" else "portrait"
    pen_bed = paper_to_bed_pen_point(
        paper_x_mm,
        paper_y_mm,
        paper_width_mm=paper_width_mm,
        paper_height_mm=paper_height_mm,
        origin_x_mm=origin_x_mm,
        origin_y_mm=origin_y_mm,
        orientation=orient,
    )
    return pen_to_nozzle_carriage_xy(
        pen_bed.x,
        pen_bed.y,
        offset_x_mm=pen_offset_x_mm,
        offset_y_mm=pen_offset_y_mm,
    )


def paper_to_nozzle_trajectory_point(
    paper_x_mm: float,
    paper_y_mm: float,
    paper_relative_z_mm: float,
    *,
    paper_width_mm: float,
    paper_height_mm: float,
    origin_x_mm: float,
    origin_y_mm: float,
    paper_surface_reference_mm: float = 0.0,
    notebook_thickness_mm: float = 0.0,
    pen_offset_x_mm: float = NOMINAL_PEN_OFFSET_X_MM,
    pen_offset_y_mm: float = NOMINAL_PEN_OFFSET_Y_MM,
    pen_offset_z_mm: float = NOMINAL_PEN_OFFSET_Z_MM,
    orientation: str = "portrait",
) -> CarriagePoint3D:
    """Full authoritative paper XYZ -> nozzle carriage XYZ coordinate transformation."""
    orient: Literal["portrait", "landscape"] = "landscape" if orientation == "landscape" else "portrait"
    pen_bed = paper_to_bed_pen_point(
        paper_x_mm,
        paper_y_mm,
        paper_width_mm=paper_width_mm,
        paper_height_mm=paper_height_mm,
        origin_x_mm=origin_x_mm,
        origin_y_mm=origin_y_mm,
        orientation=orient,
    )
    paper_top_z = float(paper_surface_reference_mm) + float(notebook_thickness_mm)
    target_pen_z = paper_top_z + float(paper_relative_z_mm)
    return pen_to_nozzle_carriage_xyz(
        pen_bed.x,
        pen_bed.y,
        target_pen_z,
        offset_x_mm=pen_offset_x_mm,
        offset_y_mm=pen_offset_y_mm,
        offset_z_mm=pen_offset_z_mm,
        paper_surface_z_mm=paper_top_z,
    )


def paper_footprint_nozzle_bounds(
    *,
    paper_width_mm: float,
    paper_height_mm: float,
    origin_x_mm: float,
    origin_y_mm: float,
    pen_offset_x_mm: float = 0.0,
    pen_offset_y_mm: float = 0.0,
    orientation: str = "portrait",
) -> tuple[float, float, float, float]:
    """Return (nozzle_min_x, nozzle_min_y, nozzle_max_x, nozzle_max_y) needed to cover entire sheet."""
    corners = [
        paper_to_machine_point(
            cx,
            cy,
            paper_width_mm=paper_width_mm,
            paper_height_mm=paper_height_mm,
            origin_x_mm=origin_x_mm,
            origin_y_mm=origin_y_mm,
            pen_offset_x_mm=pen_offset_x_mm,
            pen_offset_y_mm=pen_offset_y_mm,
            orientation=orientation,
        )
        for cx, cy in (
            (0.0, 0.0),
            (paper_width_mm, 0.0),
            (paper_width_mm, paper_height_mm),
            (0.0, paper_height_mm),
        )
    ]
    xs = [c.x for c in corners]
    ys = [c.y for c in corners]
    return (round(min(xs), 3), round(min(ys), 3), round(max(xs), 3), round(max(ys), 3))


def machine_xy_to_paper_point(
    nozzle_x_mm: float,
    nozzle_y_mm: float,
    *,
    paper_width_mm: float,
    paper_height_mm: float,
    origin_x_mm: float,
    origin_y_mm: float,
    pen_offset_x_mm: float = 0.0,
    pen_offset_y_mm: float = 0.0,
    orientation: str = "portrait",
) -> Point2D:
    """Exact inverse of paper_to_machine_point: map nozzle carriage XY back to page coordinates (mm)."""
    pen_bed = nozzle_to_pen_tip_xy(
        nozzle_x_mm,
        nozzle_y_mm,
        offset_x_mm=pen_offset_x_mm,
        offset_y_mm=pen_offset_y_mm,
    )
    if orientation == "landscape":
        return Point2D(
            x=round(pen_bed.y - origin_y_mm, 4),
            y=round(pen_bed.x - origin_x_mm, 4),
        )
    return Point2D(
        x=round(pen_bed.x - origin_x_mm, 4),
        y=round(paper_height_mm - (pen_bed.y - origin_y_mm), 4),
    )


def printable_area_in_page_coords(
    *,
    usable_bounds: tuple[float, float, float, float],
    paper_width_mm: float,
    paper_height_mm: float,
    origin_x_mm: float,
    origin_y_mm: float,
    pen_offset_x_mm: float = 0.0,
    pen_offset_y_mm: float = 0.0,
    orientation: str = "portrait",
) -> tuple[float, float, float, float]:
    """Return printer printable rectangle (px0, py0, px1, py1) in page coordinates (mm)."""
    ux0, uy0, ux1, uy1 = usable_bounds
    c1 = machine_xy_to_paper_point(
        ux0,
        uy0,
        paper_width_mm=paper_width_mm,
        paper_height_mm=paper_height_mm,
        origin_x_mm=origin_x_mm,
        origin_y_mm=origin_y_mm,
        pen_offset_x_mm=pen_offset_x_mm,
        pen_offset_y_mm=pen_offset_y_mm,
        orientation=orientation,
    )
    c2 = machine_xy_to_paper_point(
        ux1,
        uy1,
        paper_width_mm=paper_width_mm,
        paper_height_mm=paper_height_mm,
        origin_x_mm=origin_x_mm,
        origin_y_mm=origin_y_mm,
        pen_offset_x_mm=pen_offset_x_mm,
        pen_offset_y_mm=pen_offset_y_mm,
        orientation=orientation,
    )
    return (
        round(min(c1.x, c2.x), 3),
        round(min(c1.y, c2.y), 3),
        round(max(c1.x, c2.x), 3),
        round(max(c1.y, c2.y), 3),
    )


def check_transformed_carriage_bounds(
    point: CarriagePoint3D,
    *,
    bed_width_mm: float,
    bed_depth_mm: float,
    usable_bounds: tuple[float, float, float, float],
    min_z_mm: float = 0.0,
    max_z_mm: float = 250.0,
    min_nozzle_clearance_mm: float = DEFAULT_REQUIRED_NOZZLE_CLEARANCE_MM,
    enforce_nozzle_clearance: bool = True,
) -> tuple[bool, str]:
    """Validate transformed nozzle carriage XY+Z coordinates and nozzle clearance."""
    ux0, uy0, ux1, uy1 = usable_bounds
    for val in (
        point.nozzle_x_mm,
        point.nozzle_y_mm,
        point.nozzle_z_mm,
        point.nozzle_clearance_over_paper_mm,
    ):
        if not math.isfinite(val):
            return (False, "Transformed coordinate contains non-finite value.")
    if point.nozzle_x_mm < 0.0 or point.nozzle_x_mm > bed_width_mm:
        return (
            False,
            f"Transformed nozzle X={point.nozzle_x_mm:.2f} mm outside physical bed [0.0, {bed_width_mm:.1f}] mm.",
        )
    if point.nozzle_y_mm < 0.0 or point.nozzle_y_mm > bed_depth_mm:
        return (
            False,
            f"Transformed nozzle Y={point.nozzle_y_mm:.2f} mm outside physical bed [0.0, {bed_depth_mm:.1f}] mm.",
        )
    if point.nozzle_x_mm < ux0 - 1e-6 or point.nozzle_x_mm > ux1 + 1e-6:
        return (
            False,
            f"Transformed nozzle X={point.nozzle_x_mm:.2f} mm outside usable X travel [{ux0:.1f}, {ux1:.1f}] mm.",
        )
    if point.nozzle_y_mm < uy0 - 1e-6 or point.nozzle_y_mm > uy1 + 1e-6:
        return (
            False,
            f"Transformed nozzle Y={point.nozzle_y_mm:.2f} mm outside usable Y travel [{uy0:.1f}, {uy1:.1f}] mm.",
        )
    if point.nozzle_z_mm < min_z_mm or point.nozzle_z_mm > max_z_mm:
        return (
            False,
            f"Transformed nozzle Z={point.nozzle_z_mm:.3f} mm outside firmware Z limits [{min_z_mm:.2f}, {max_z_mm:.2f}] mm.",
        )
    if enforce_nozzle_clearance and point.nozzle_clearance_over_paper_mm < min_nozzle_clearance_mm - 0.05:
        return (
            False,
            f"Nozzle clearance over paper ({point.nozzle_clearance_over_paper_mm:.2f} mm) is below required "
            f"{min_nozzle_clearance_mm:.1f} mm — risk of nozzle/notebook collision.",
        )
    return (True, "")
