"""Converts detected diagrams into real centerline VectorStrokes and handwritten labels."""

from __future__ import annotations

import math
import random

from core.diagram.diagram_models import (
    BBox,
    DetectedDiagram,
    DiagramConnector,
    DiagramLabel,
    DiagramShape,
    DrawingDiagramBlock,
)
from core.geometry.curves import clean_stroke, evaluate_cubic_bezier, smooth_stroke_bezier
from core.geometry.strokes import Point2D, VectorStroke
from core.geometry.transforms import transform_stroke
from core.handwriting.profile import HandwritingProfile


def _subdivide_for_hand_drawn(points: list[Point2D], max_seg_mm: float = 12.0) -> list[Point2D]:
    """Insert evenly spaced intermediate vertices along long straight diagram segments."""
    if len(points) < 2:
        return list(points)
    out = [points[0]]
    for a, b in zip(points, points[1:]):
        dist = a.distance_to(b)
        if dist > max_seg_mm:
            steps = max(2, min(10, int(math.ceil(dist / max_seg_mm))))
            for k in range(1, steps):
                t = k / steps
                out.append(Point2D(x=a.x + (b.x - a.x) * t, y=a.y + (b.y - a.y) * t))
        out.append(b)
    return out


def _humanize_outline_stroke(
    stroke: VectorStroke,
    *,
    style: str,
    rng: random.Random,
) -> VectorStroke:
    """Apply subtle deterministic hand-drawn variation to outline-only diagram strokes."""
    if style == "precise" or len(stroke.points) < 2:
        return stroke
    is_closed = len(stroke.points) >= 4 and stroke.points[0].distance_to(stroke.points[-1]) < 0.25
    pts = _subdivide_for_hand_drawn(stroke.points, max_seg_mm=10.0)
    amp = 0.20 if style == "natural_hand_drawn" else 0.42
    bow = rng.uniform(-amp * 0.7, amp * 0.7)

    warped: list[Point2D] = []
    n = len(pts)
    for i, pt in enumerate(pts):
        if i == 0 or i == n - 1:
            # Tiny corner hand-finish jitter (never breaking closure if closed!)
            dx = rng.uniform(-amp * 0.25, amp * 0.25)
            dy = rng.uniform(-amp * 0.25, amp * 0.25)
            warped.append(Point2D(x=pt.x + dx, y=pt.y + dy))
            continue
        p_prev, p_next = pts[i - 1], pts[i + 1]
        tx, ty = p_next.x - p_prev.x, p_next.y - p_prev.y
        tlen = math.hypot(tx, ty) or 1.0
        nx, ny = -ty / tlen, tx / tlen
        offset = bow * math.sin(math.pi * (i / max(1, n - 1))) + rng.uniform(-amp * 0.45, amp * 0.45)
        warped.append(Point2D(x=pt.x + nx * offset, y=pt.y + ny * offset))

    if is_closed:
        warped[-1] = Point2D(x=warped[0].x, y=warped[0].y)

    smoothed = smooth_stroke_bezier(
        VectorStroke(
            points=warped,
            is_pen_down=True,
            is_inferred=stroke.is_inferred,
            is_diagram=True,
            source="diagram",
        ),
        samples_per_segment=2,
        tension=0.22 if style == "natural_hand_drawn" else 0.30,
    )
    cleaned = clean_stroke(smoothed, min_distance=0.02)
    if cleaned is not None:
        cleaned.is_diagram = True
        cleaned.source = "diagram"
        return cleaned
    return stroke


def _rotate_stroke_around(stroke: VectorStroke, cx: float, cy: float, angle_deg: float) -> VectorStroke:
    if abs(angle_deg) < 1e-3:
        return stroke
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    rot_pts = [
        Point2D(
            x=cx + (p.x - cx) * c - (p.y - cy) * s,
            y=cy + (p.x - cx) * s + (p.y - cy) * c,
        )
        for p in stroke.points
    ]
    return VectorStroke(
        points=rot_pts,
        is_pen_down=stroke.is_pen_down,
        is_inferred=stroke.is_inferred,
        is_diagram=stroke.is_diagram,
        source=stroke.source,
    )


class DiagramVectorizer:
    """Reconstructs outline-only vector pen trajectories for shapes, connectors, arrows, and labels."""

    def vectorize_diagram(
        self,
        diagram: DetectedDiagram,
        *,
        origin_x_mm: float,
        origin_y_mm: float,
        target_width_mm: float,
        target_height_mm: float,
        profile: HandwritingProfile | None = None,
        seed: int | None = None,
        override_style: str | None = None,
    ) -> DrawingDiagramBlock:
        ox = origin_x_mm + diagram.offset_x_mm
        oy = origin_y_mm + diagram.offset_y_mm
        w = max(10.0, target_width_mm * diagram.scale)
        h = max(10.0, target_height_mm * diagram.scale)
        style = override_style or getattr(diagram, "drawing_style", "natural_hand_drawn")
        use_seed = int(seed if seed is not None else getattr(diagram, "diagram_seed", 42))
        rng = random.Random(use_seed)

        # Outline-only: never emit filled or hatched regions
        raw_shapes: list[VectorStroke] = []
        for sh in diagram.active_shapes():
            for st in self._vectorize_shape(sh, ox, oy, w, h):
                raw_shapes.append(_humanize_outline_stroke(st, style=style, rng=rng))

        raw_connectors: list[VectorStroke] = []
        for conn in diagram.active_connectors():
            for st in self._vectorize_connector(conn, ox, oy, w, h):
                raw_connectors.append(_humanize_outline_stroke(st, style=style, rng=rng))

        active_profile = profile or HandwritingProfile(name="Default Parametric Style")
        shape_map = {sh.id: sh for sh in diagram.active_shapes()}
        label_strokes: list[VectorStroke] = []
        for lbl in diagram.active_labels():
            enclosing_sh = shape_map.get(lbl.shape_id) if lbl.shape_id else None
            label_strokes.extend(
                self._vectorize_label(
                    lbl,
                    ox,
                    oy,
                    w,
                    h,
                    active_profile,
                    rng,
                    enclosing_shape=enclosing_sh,
                )
            )

        rot_deg = float(getattr(diagram, "rotation_deg", 0.0))
        if abs(rot_deg) >= 1e-3:
            cx, cy = ox + w * 0.5, oy + h * 0.5
            raw_shapes = [_rotate_stroke_around(s, cx, cy, rot_deg) for s in raw_shapes]
            raw_connectors = [_rotate_stroke_around(s, cx, cy, rot_deg) for s in raw_connectors]
            label_strokes = [_rotate_stroke_around(s, cx, cy, rot_deg) for s in label_strokes]

        shape_strokes = optimize_stroke_order(raw_shapes)
        connector_strokes = optimize_stroke_order(raw_connectors)

        return DrawingDiagramBlock(
            diagram_id=diagram.id,
            diagram_type=diagram.diagram_type,
            bbox_mm=BBox(x0=ox, y0=oy, x1=ox + w, y1=oy + h),
            shape_strokes=shape_strokes,
            connector_strokes=connector_strokes,
            label_strokes=label_strokes,
        )

    def _vectorize_shape(
        self,
        sh: DiagramShape,
        ox: float,
        oy: float,
        w_mm: float,
        h_mm: float,
    ) -> list[VectorStroke]:
        x0 = ox + sh.bbox.x0 * w_mm
        y0 = oy + sh.bbox.y0 * h_mm
        x1 = ox + sh.bbox.x1 * w_mm
        y1 = oy + sh.bbox.y1 * h_mm
        sw = max(0.5, x1 - x0)
        sh_h = max(0.5, y1 - y0)

        if sh.kind in {"circle", "ellipse"}:
            cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
            rx, ry = sw * 0.5, sh_h * 0.5
            steps = 32
            pts = [
                Point2D(
                    x=cx + rx * math.cos(2.0 * math.pi * i / steps),
                    y=cy + ry * math.sin(2.0 * math.pi * i / steps),
                )
                for i in range(steps + 1)
            ]
            return [VectorStroke(points=pts, is_pen_down=True, is_inferred=False, is_diagram=True, source="diagram")]

        if sh.kind == "diamond":
            cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
            pts = [
                Point2D(x=cx, y=y0),
                Point2D(x=x1, y=cy),
                Point2D(x=cx, y=y1),
                Point2D(x=x0, y=cy),
                Point2D(x=cx, y=y0),
            ]
            return [VectorStroke(points=pts, is_pen_down=True, is_inferred=False, is_diagram=True, source="diagram")]

        if sh.kind in {"rounded_rectangle", "container"} and sh.corner_radius_ratio > 0:
            r = min(sw, sh_h) * min(0.35, sh.corner_radius_ratio)
            k = 0.55228475  # cubic Bezier circle kappa
            pts: list[Point2D] = []
            # Top edge -> Top-right arc -> Right edge -> Bottom-right arc -> Bottom edge -> Bottom-left -> Left -> Top-left
            pts.append(Point2D(x=x0 + r, y=y0))
            pts.append(Point2D(x=x1 - r, y=y0))
            pts.extend(
                evaluate_cubic_bezier(
                    Point2D(x=x1 - r, y=y0),
                    Point2D(x=x1 - r + r * k, y=y0),
                    Point2D(x=x1, y=y0 + r - r * k),
                    Point2D(x=x1, y=y0 + r),
                    steps=5,
                )[1:]
            )
            pts.append(Point2D(x=x1, y=y1 - r))
            pts.extend(
                evaluate_cubic_bezier(
                    Point2D(x=x1, y=y1 - r),
                    Point2D(x=x1, y=y1 - r + r * k),
                    Point2D(x=x1 - r + r * k, y=y1),
                    Point2D(x=x1 - r, y=y1),
                    steps=5,
                )[1:]
            )
            pts.append(Point2D(x=x0 + r, y=y1))
            pts.extend(
                evaluate_cubic_bezier(
                    Point2D(x=x0 + r, y=y1),
                    Point2D(x=x0 + r - r * k, y=y1),
                    Point2D(x=x0, y=y1 - r + r * k),
                    Point2D(x=x0, y=y1 - r),
                    steps=5,
                )[1:]
            )
            pts.append(Point2D(x=x0, y=y0 + r))
            pts.extend(
                evaluate_cubic_bezier(
                    Point2D(x=x0, y=y0 + r),
                    Point2D(x=x0, y=y0 + r - r * k),
                    Point2D(x=x0 + r - r * k, y=y0),
                    Point2D(x=x0 + r, y=y0),
                    steps=5,
                )[1:]
            )
            cleaned = clean_stroke(
                VectorStroke(points=pts, is_pen_down=True, is_inferred=False, is_diagram=True, source="diagram"),
                min_distance=0.05,
            )
            return [cleaned] if cleaned else []

        # Standard crisp rectangle: 4 connected edges in one continuous stroke
        pts = [
            Point2D(x=x0, y=y0),
            Point2D(x=x1, y=y0),
            Point2D(x=x1, y=y1),
            Point2D(x=x0, y=y1),
            Point2D(x=x0, y=y0),
        ]
        return [VectorStroke(points=pts, is_pen_down=True, is_inferred=False, is_diagram=True, source="diagram")]

    def _vectorize_connector(
        self,
        conn: DiagramConnector,
        ox: float,
        oy: float,
        w_mm: float,
        h_mm: float,
    ) -> list[VectorStroke]:
        if len(conn.points) < 2:
            return []
        shaft_pts = [Point2D(x=ox + p.x * w_mm, y=oy + p.y * h_mm) for p in conn.points]
        strokes = [
            VectorStroke(
                points=shaft_pts,
                is_pen_down=True,
                is_inferred=False,
                is_diagram=True,
                source="diagram",
            )
        ]

        if conn.has_end_arrow or conn.kind in {"arrow", "double_arrow"}:
            strokes.extend(self._build_arrowhead(shaft_pts[-2], shaft_pts[-1]))
        if conn.has_start_arrow or conn.kind == "double_arrow":
            strokes.extend(self._build_arrowhead(shaft_pts[1], shaft_pts[0]))
        return strokes

    def _build_arrowhead(self, tail: Point2D, tip: Point2D, barb_len_mm: float = 2.2) -> list[VectorStroke]:
        dx = tip.x - tail.x
        dy = tip.y - tail.y
        dist = math.hypot(dx, dy)
        if dist < 1e-3:
            return []
        ux, uy = dx / dist, dy / dist
        angle = math.radians(26.0)
        cos_a, sin_a = math.cos(angle), math.sin(angle)
        b1 = Point2D(
            x=tip.x - barb_len_mm * (ux * cos_a - uy * sin_a),
            y=tip.y - barb_len_mm * (ux * sin_a + uy * cos_a),
        )
        b2 = Point2D(
            x=tip.x - barb_len_mm * (ux * cos_a + uy * sin_a),
            y=tip.y - barb_len_mm * (-ux * sin_a + uy * cos_a),
        )
        # Single continuous V stroke: b1 -> tip -> b2
        return [
            VectorStroke(
                points=[b1, tip, b2],
                is_pen_down=True,
                is_inferred=False,
                is_diagram=True,
                source="diagram",
            )
        ]

    def _vectorize_label(
        self,
        lbl: DiagramLabel,
        ox: float,
        oy: float,
        w_mm: float,
        h_mm: float,
        profile: HandwritingProfile,
        rng: random.Random,
        *,
        enclosing_shape: DiagramShape | None = None,
    ) -> list[VectorStroke]:
        text = lbl.text.strip()
        if not text:
            return []
        if lbl.source == "manual_placeholder" and text.startswith("[") and text.endswith("]"):
            return []

        bx0 = ox + lbl.bbox.x0 * w_mm
        by0 = oy + lbl.bbox.y0 * h_mm
        bw = max(4.0, lbl.bbox.width * w_mm)
        bh = max(2.2, lbl.bbox.height * h_mm)

        clamp_x0, clamp_y0, clamp_x1, clamp_y1 = ox, oy, ox + w_mm, oy + h_mm
        if enclosing_shape is not None:
            sx0 = ox + enclosing_shape.bbox.x0 * w_mm + 0.6
            sy0 = oy + enclosing_shape.bbox.y0 * h_mm + 0.5
            sx1 = ox + enclosing_shape.bbox.x1 * w_mm - 0.6
            sy1 = oy + enclosing_shape.bbox.y1 * h_mm - 0.5
            if sx1 > sx0 + 2.0 and sy1 > sy0 + 2.0:
                clamp_x0, clamp_y0, clamp_x1, clamp_y1 = sx0, sy0, sx1, sy1
                bx0 = max(sx0, min(sx1 - 3.0, bx0))
                bw = min(bw, max(3.0, sx1 - bx0))

        # Estimate normalized width sum of characters so text fits inside its label/shape box
        templates = []
        total_adv = 0.0
        for ch in text:
            if ch == " ":
                templates.append(None)
                total_adv += 0.45
            else:
                tpl = rng.choice(profile.get_templates_for_char(ch))
                templates.append(tpl)
                total_adv += tpl.advance_width

        if total_adv <= 0.0:
            return []

        font_h = min(bh * 0.88, max(1.6, (bw * 0.94) / total_adv))
        rendered_w = total_adv * font_h
        cursor_x = bx0 + max(0.0, (bw - rendered_w) * 0.5)
        baseline_y = by0 + (bh + font_h * 0.72) * 0.5

        slant = profile.features.slant_angle_deg * 0.5
        out_strokes: list[VectorStroke] = []
        for ch, tpl in zip(text, templates):
            if tpl is None:
                cursor_x += 0.45 * font_h
                continue
            use_slant = 0.0 if tpl.source == "extracted" else slant
            for s in tpl.strokes:
                ts = transform_stroke(
                    s,
                    scale_x=font_h,
                    scale_y=font_h,
                    slant_deg=use_slant,
                    translate_x=cursor_x,
                    translate_y=baseline_y,
                )
                ts.is_diagram = True
                ts.source = "diagram"
                pts = [
                    Point2D(
                        x=max(clamp_x0, min(clamp_x1, pt.x)),
                        y=max(clamp_y0, min(clamp_y1, pt.y)),
                    )
                    for pt in ts.points
                ]
                cleaned = clean_stroke(
                    VectorStroke(points=pts, is_pen_down=True, is_inferred=True, is_diagram=True, source="diagram"),
                    min_distance=0.02,
                )
                if cleaned is not None:
                    out_strokes.append(cleaned)
            cursor_x += tpl.advance_width * font_h
        return out_strokes


def optimize_stroke_order(strokes: list[VectorStroke]) -> list[VectorStroke]:
    """Reorder discontinuous strokes via nearest-neighbor endpoint distance to minimize pen-up travel."""
    if len(strokes) <= 2:
        return strokes
    remaining = list(strokes)
    ordered = [remaining.pop(0)]
    while remaining:
        cur_end = ordered[-1].points[-1]
        best_idx = min(
            range(len(remaining)),
            key=lambda i: cur_end.distance_to(remaining[i].points[0]),
        )
        ordered.append(remaining.pop(best_idx))
    return ordered
