"""Geometric transformations for handwriting style and paper-to-machine coordinate mapping."""

from __future__ import annotations

import math

from core.geometry.strokes import Point2D, VectorStroke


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
        source=stroke.source,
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
    """Map page coordinates (top-left origin, +Y down) to printer bed coordinates (+Y rear).

    Args:
        paper_x_mm: X in page coordinates [0, paper_width_mm].
        paper_y_mm: Y in page coordinates [0, paper_height_mm], downward from top edge.
        paper_width_mm: Active page width in mm.
        paper_height_mm: Active page height in mm.
        origin_x_mm: Machine X coordinate of the paper's front-left corner.
        origin_y_mm: Machine Y coordinate of the paper's front-left corner.
        pen_offset_x_mm: Pen tip X offset relative to nozzle/carriage reference.
        pen_offset_y_mm: Pen tip Y offset relative to nozzle/carriage reference.
        orientation: 'portrait' or 'landscape'.
    """
    if orientation == "landscape":
        # Rotate paper coordinates 90° clockwise on the bed so page fits wide orientation
        bed_x = origin_x_mm + paper_y_mm + pen_offset_x_mm
        bed_y = origin_y_mm + paper_x_mm + pen_offset_y_mm
    else:
        bed_x = origin_x_mm + paper_x_mm + pen_offset_x_mm
        bed_y = origin_y_mm + (paper_height_mm - paper_y_mm) + pen_offset_y_mm
    return Point2D(x=bed_x, y=bed_y)
