"""Curve fitting, Bézier smoothing, stroke cleanup, Shapely topology helpers, and SVG export."""

from __future__ import annotations

import math
from html import escape
from typing import Sequence

from shapely.geometry import LineString

from core.geometry.strokes import DocumentTrajectories, PageTrajectories, Point2D, VectorStroke


def clean_points(
    points: Sequence[Point2D],
    *,
    min_distance: float = 1e-4,
) -> list[Point2D]:
    """Remove NaN/non-finite points and consecutive near-duplicate points."""
    cleaned: list[Point2D] = []
    for pt in points:
        if not (math.isfinite(pt.x) and math.isfinite(pt.y)):
            continue
        if not cleaned or cleaned[-1].distance_to(pt) >= min_distance:
            cleaned.append(Point2D(x=pt.x, y=pt.y))
    return cleaned


def clean_stroke(
    stroke: VectorStroke,
    *,
    min_distance: float = 1e-4,
    allow_dot: bool = False,
) -> VectorStroke | None:
    """Clean duplicate/invalid points from a stroke. Returns None if degenerate."""
    pts = clean_points(stroke.points, min_distance=min_distance)
    if not pts:
        return None
    if len(pts) == 1:
        if not allow_dot:
            return None
        # Represent a pen tap dot as a tiny valid segment if explicitly allowed
        pts = [pts[0], Point2D(x=pts[0].x + 0.01, y=pts[0].y)]
    return VectorStroke(
        points=pts,
        is_pen_down=stroke.is_pen_down,
        is_inferred=stroke.is_inferred,
        source=stroke.source,
    )


def clean_strokes(
    strokes: Sequence[VectorStroke],
    *,
    min_distance: float = 1e-4,
    min_length: float = 1e-3,
) -> list[VectorStroke]:
    """Filter and clean a collection of strokes."""
    result: list[VectorStroke] = []
    for s in strokes:
        cleaned = clean_stroke(s, min_distance=min_distance, allow_dot=False)
        if cleaned is not None and cleaned.length() >= min_length:
            result.append(cleaned)
    return result


def simplify_polyline(points: Sequence[Point2D], tolerance: float = 0.02) -> list[Point2D]:
    """Simplify a polyline using Shapely's Douglas-Peucker implementation."""
    pts = clean_points(points)
    if len(pts) <= 2 or tolerance <= 0:
        return pts
    line = LineString([(p.x, p.y) for p in pts])
    simplified = line.simplify(tolerance, preserve_topology=False)
    coords = list(simplified.coords)
    return [Point2D(x=float(x), y=float(y)) for x, y in coords]


def evaluate_cubic_bezier(
    p0: Point2D,
    p1: Point2D,
    p2: Point2D,
    p3: Point2D,
    steps: int = 8,
) -> list[Point2D]:
    """Evaluate a cubic Bézier segment at `steps + 1` uniform parameter values."""
    pts: list[Point2D] = []
    steps = max(2, steps)
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (
            mt**3 * p0.x
            + 3.0 * mt**2 * t * p1.x
            + 3.0 * mt * t**2 * p2.x
            + t**3 * p3.x
        )
        y = (
            mt**3 * p0.y
            + 3.0 * mt**2 * t * p1.y
            + 3.0 * mt * t**2 * p2.y
            + t**3 * p3.y
        )
        pts.append(Point2D(x=x, y=y))
    return pts


def smooth_stroke_bezier(
    stroke: VectorStroke,
    *,
    samples_per_segment: int = 5,
    tension: float = 0.5,
) -> VectorStroke:
    """Fit a smooth Catmull-Rom spline converted to cubic Bézier segments through control points."""
    pts = clean_points(stroke.points)
    if len(pts) < 3:
        return VectorStroke(
            points=pts,
            is_pen_down=stroke.is_pen_down,
            is_inferred=stroke.is_inferred,
            source=stroke.source,
        )

    # Pad endpoints by reflection for natural tangents
    padded = [
        Point2D(x=2 * pts[0].x - pts[1].x, y=2 * pts[0].y - pts[1].y),
        *pts,
        Point2D(x=2 * pts[-1].x - pts[-2].x, y=2 * pts[-1].y - pts[-2].y),
    ]

    output: list[Point2D] = []
    scale = tension / 3.0
    for i in range(1, len(padded) - 2):
        pm1, p0, p1, p2 = padded[i - 1], padded[i], padded[i + 1], padded[i + 2]
        c1 = Point2D(
            x=p0.x + (p1.x - pm1.x) * scale,
            y=p0.y + (p1.y - pm1.y) * scale,
        )
        c2 = Point2D(
            x=p1.x - (p2.x - p0.x) * scale,
            y=p1.y - (p2.y - p0.y) * scale,
        )
        seg = evaluate_cubic_bezier(p0, c1, c2, p1, steps=samples_per_segment)
        if output:
            output.extend(seg[1:])
        else:
            output.extend(seg)

    cleaned = clean_points(output)
    return VectorStroke(
        points=cleaned,
        is_pen_down=stroke.is_pen_down,
        is_inferred=stroke.is_inferred,
        source=stroke.source,
    )


def stroke_to_linestring(stroke: VectorStroke) -> LineString | None:
    """Convert a VectorStroke into a Shapely LineString if valid."""
    pts = clean_points(stroke.points)
    if len(pts) < 2:
        return None
    return LineString([(p.x, p.y) for p in pts])


def page_to_svg(
    page: PageTrajectories,
    *,
    stroke_color: str = "#1a237e",
    stroke_width_mm: float = 0.45,
    show_margins: bool = True,
    show_pen_up: bool = False,
) -> str:
    """Render a single PageTrajectories object to a clean, scalable SVG document."""
    w = page.width_mm
    h = page.height_mm
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.2f}mm" height="{h:.2f}mm" '
        f'viewBox="0 0 {w:.2f} {h:.2f}">',
        f'  <rect x="0" y="0" width="{w:.2f}" height="{h:.2f}" fill="#ffffff" stroke="#cbd5e1" stroke-width="0.4"/>',
    ]

    if show_margins:
        mw = max(0.0, w - page.margin_left_mm - page.margin_right_mm)
        mh = max(0.0, h - page.margin_top_mm - page.margin_bottom_mm)
        parts.append(
            f'  <rect x="{page.margin_left_mm:.2f}" y="{page.margin_top_mm:.2f}" '
            f'width="{mw:.2f}" height="{mh:.2f}" fill="none" stroke="#94a3b8" '
            f'stroke-width="0.25" stroke-dasharray="2,2"/>'
        )

    if show_pen_up and len(page.strokes) > 1:
        for prev, curr in zip(page.strokes, page.strokes[1:]):
            if prev.points and curr.points:
                p_end = prev.points[-1]
                c_start = curr.points[0]
                parts.append(
                    f'  <line x1="{p_end.x:.3f}" y1="{p_end.y:.3f}" '
                    f'x2="{c_start.x:.3f}" y2="{c_start.y:.3f}" '
                    f'stroke="#f97316" stroke-width="0.2" stroke-dasharray="1,1" opacity="0.65"/>'
                )

    for stroke in page.strokes:
        if len(stroke.points) < 2:
            continue
        d_cmds = [f"M {stroke.points[0].x:.3f} {stroke.points[0].y:.3f}"]
        d_cmds.extend(f"L {p.x:.3f} {p.y:.3f}" for p in stroke.points[1:])
        parts.append(
            f'  <path d="{" ".join(d_cmds)}" fill="none" stroke="{escape(stroke_color)}" '
            f'stroke-width="{stroke_width_mm:.2f}" stroke-linecap="round" stroke-linejoin="round"/>'
        )

    parts.append("</svg>")
    return "\n".join(parts)


def trajectories_to_svg_pages(trajectories: DocumentTrajectories, **kwargs) -> list[str]:
    """Render every page of DocumentTrajectories to an SVG string."""
    return [page_to_svg(page, **kwargs) for page in trajectories.pages]
