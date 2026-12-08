"""Line, word, character segmentation and skeleton-based centerline stroke reconstruction."""

from __future__ import annotations

from dataclasses import dataclass, field
import math

import cv2
import numpy as np
from skimage.morphology import skeletonize

from core.exceptions import SegmentationError
from core.geometry.curves import clean_strokes, simplify_polyline, smooth_stroke_bezier
from core.geometry.strokes import Point2D, VectorStroke


@dataclass
class SegmentedCharacter:
    """Single segmented character crop and reconstructed centerline strokes."""

    bbox: tuple[int, int, int, int]  # (x, y, w, h) in full sample coordinates
    line_index: int
    word_index: int
    char_index: int
    strokes: list[VectorStroke] = field(default_factory=list)
    width_norm: float = 0.5
    height_norm: float = 1.0
    assigned_char: str | None = None
    confidence: float = 0.5
    entry_point: Point2D | None = None
    exit_point: Point2D | None = None
    entry_tangent: tuple[float, float] = (1.0, 0.0)
    exit_tangent: tuple[float, float] = (1.0, 0.0)
    loop_roundness: float = 0.5
    junction_count: int = 0
    endpoint_count: int = 0


@dataclass
class SegmentationResult:
    """Complete hierarchical segmentation output for a handwriting sample."""

    line_boxes: list[tuple[int, int, int, int]] = field(default_factory=list)
    word_boxes: list[tuple[int, int, int, int]] = field(default_factory=list)
    characters: list[SegmentedCharacter] = field(default_factory=list)
    line_baselines_y: list[float] = field(default_factory=list)


_NEIGHBORS_8 = [
    (-1, -1), (0, -1), (1, -1),
    (-1, 0),           (1, 0),
    (-1, 1),  (0, 1),  (1, 1),
]


def _find_1d_runs(signal: np.ndarray, min_val: float, min_gap: int = 2) -> list[tuple[int, int]]:
    """Find [start, end) active intervals in a 1D projection signal, bridging small gaps."""
    active = signal > min_val
    n = len(active)
    runs: list[tuple[int, int]] = []
    start: int | None = None
    gap = 0
    for i in range(n):
        if active[i]:
            if start is None:
                start = i
            gap = 0
        else:
            if start is not None:
                gap += 1
                if gap > min_gap:
                    runs.append((start, i - gap + 1))
                    start = None
                    gap = 0
    if start is not None:
        runs.append((start, n - gap))
    return [(s, e) for s, e in runs if e - s >= 3]


def _unit_tangent(a: Point2D, b: Point2D) -> tuple[float, float]:
    dx, dy = b.x - a.x, b.y - a.y
    n = math.hypot(dx, dy)
    if n < 1e-6:
        return (1.0, 0.0)
    return (round(dx / n, 4), round(dy / n, 4))


@dataclass
class StrokeTopologyResult:
    """Rich topology analysis from a character skeleton mask."""

    strokes: list[VectorStroke]
    entry_point: Point2D | None
    exit_point: Point2D | None
    entry_tangent: tuple[float, float]
    exit_tangent: tuple[float, float]
    loop_roundness: float
    junction_count: int
    endpoint_count: int


def analyze_stroke_topology_from_mask(
    char_mask: np.ndarray,
    *,
    baseline_y_rel: float | None = None,
    norm_height_px: float | None = None,
) -> StrokeTopologyResult:
    """Reconstruct centerline vector strokes, endpoints, junctions, loops, and entry/exit anchors."""
    if char_mask is None or char_mask.size == 0 or not np.any(char_mask):
        return StrokeTopologyResult([], None, None, (1.0, 0.0), (1.0, 0.0), 0.5, 0, 0)

    h, w = char_mask.shape[:2]
    binary = char_mask > 0
    skel = skeletonize(binary)
    ys, xs = np.where(skel)
    if ys.size == 0:
        return StrokeTopologyResult([], None, None, (1.0, 0.0), (1.0, 0.0), 0.5, 0, 0)

    # Measure loop roundness from internal enclosed holes (e.g. a, b, d, e, g, o, p, q)
    contours, hierarchy = cv2.findContours(binary.astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    hole_roundness: list[float] = []
    if hierarchy is not None:
        for i, hier in enumerate(hierarchy[0]):
            if hier[3] >= 0:  # hole contour inside outer ink
                area = cv2.contourArea(contours[i])
                peri = cv2.arcLength(contours[i], True)
                if area >= 4.0 and peri > 4.0:
                    circ = min(1.0, (4.0 * math.pi * area) / (peri * peri))
                    hole_roundness.append(circ)
    loop_roundness = float(np.clip(np.median(hole_roundness) if hole_roundness else 0.5, 0.15, 0.96))

    nodes: set[tuple[int, int]] = {(int(x), int(y)) for x, y in zip(xs, ys)}
    adj: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for x, y in nodes:
        nbrs: list[tuple[int, int]] = []
        for dx, dy in _NEIGHBORS_8:
            nb = (x + dx, y + dy)
            if nb in nodes:
                nbrs.append(nb)
        adj[(x, y)] = nbrs

    visited_edges: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    raw_paths: list[list[tuple[int, int]]] = []

    def _edge_key(a: tuple[int, int], b: tuple[int, int]) -> tuple[tuple[int, int], tuple[int, int]]:
        return (a, b) if a <= b else (b, a)

    endpoints = sorted([n for n, nbrs in adj.items() if len(nbrs) == 1], key=lambda p: (p[0], p[1]))
    junctions = sorted([n for n, nbrs in adj.items() if len(nbrs) >= 3], key=lambda p: (p[0], p[1]))
    others = sorted([n for n, nbrs in adj.items() if len(nbrs) == 2], key=lambda p: (p[0], p[1]))

    for start in endpoints + junctions + others:
        for nb in adj[start]:
            ek = _edge_key(start, nb)
            if ek in visited_edges:
                continue
            path = [start, nb]
            visited_edges.add(ek)
            prev, curr = start, nb
            while True:
                unvisited = [
                    n for n in adj[curr] if n != prev and _edge_key(curr, n) not in visited_edges
                ]
                if not unvisited:
                    break
                if len(adj[curr]) == 2:
                    nxt = unvisited[0]
                else:
                    # Junction continuation: follow the branch with smoothest direction change
                    vx = curr[0] - prev[0]
                    vy = curr[1] - prev[1]
                    vn = math.hypot(vx, vy) or 1.0
                    best_n = None
                    best_cos = 0.35
                    for cand in unvisited:
                        cx = cand[0] - curr[0]
                        cy = cand[1] - curr[1]
                        cn = math.hypot(cx, cy) or 1.0
                        cos_a = (vx * cx + vy * cy) / (vn * cn)
                        if cos_a > best_cos:
                            best_cos = cos_a
                            best_n = cand
                    if best_n is None:
                        break
                    nxt = best_n
                visited_edges.add(_edge_key(curr, nxt))
                path.append(nxt)
                prev, curr = curr, nxt
            if len(path) >= 2:
                raw_paths.append(path)

    if not raw_paths and nodes:
        pt = next(iter(nodes))
        raw_paths.append([pt, (pt[0] + 1, pt[1])])

    # Order strokes naturally left-to-right so primary body leads before crossbars/dots
    raw_paths.sort(key=lambda p: (min(pt[0] for pt in p), min(pt[1] for pt in p)))

    if len(raw_paths) > 1:
        filtered = [p for p in raw_paths if len(p) >= 4]
        if filtered:
            raw_paths = filtered

    scale_h = float(norm_height_px if norm_height_px and norm_height_px > 4 else max(h, 8))
    base_y = float(baseline_y_rel if baseline_y_rel is not None else h * 0.85)

    strokes: list[VectorStroke] = []
    for path in raw_paths:
        pts = [Point2D(x=float(px) / scale_h, y=(float(py) - base_y) / scale_h) for px, py in path]
        # Moderate simplification preserves distinctive letter corners while removing staircases
        simp = simplify_polyline(pts, tolerance=0.009)
        if len(simp) >= 2:
            s = VectorStroke(
                points=simp,
                is_pen_down=True,
                is_inferred=True,
                source="extracted",
            )
            smoothed = smooth_stroke_bezier(s, samples_per_segment=3, tension=0.45)
            strokes.append(smoothed)

    cleaned = clean_strokes(strokes, min_distance=0.002, min_length=0.01)
    entry_pt: Point2D | None = None
    exit_pt: Point2D | None = None
    entry_tan = (1.0, 0.0)
    exit_tan = (1.0, 0.0)
    if cleaned:
        first = cleaned[0].points
        entry_pt = first[0]
        if len(first) >= 2:
            entry_tan = _unit_tangent(first[0], first[min(2, len(first) - 1)])
        # Pick rightmost non-dot primary stroke for exit anchor (e.g. avoid picking 'i' dot as exit!)
        primary = max(cleaned, key=lambda st: max(p.x for p in st.points))
        last = primary.points
        if last[0].x > last[-1].x and len(last) >= 2:
            exit_pt = last[0]
            exit_tan = _unit_tangent(last[min(2, len(last) - 1)], last[0])
        else:
            exit_pt = last[-1]
            exit_tan = _unit_tangent(last[max(0, len(last) - 3)], last[-1])

    return StrokeTopologyResult(
        strokes=cleaned,
        entry_point=entry_pt,
        exit_point=exit_pt,
        entry_tangent=entry_tan,
        exit_tangent=exit_tan,
        loop_roundness=round(loop_roundness, 3),
        junction_count=len(junctions),
        endpoint_count=len(endpoints),
    )


def extract_centerline_strokes_from_mask(
    char_mask: np.ndarray,
    *,
    baseline_y_rel: float | None = None,
    norm_height_px: float | None = None,
) -> list[VectorStroke]:
    """Reconstruct plausible centerline vector strokes from a binary character mask.

    Note: Static images do not contain ground-truth pen stroke order or timing.
    The resulting trajectories are marked `is_inferred=True`.
    """
    return analyze_stroke_topology_from_mask(
        char_mask,
        baseline_y_rel=baseline_y_rel,
        norm_height_px=norm_height_px,
    ).strokes


class HandwritingSegmenter:
    """Segments a preprocessed binary ink mask into lines, words, characters, and centerline strokes."""

    def segment(self, ink_mask: np.ndarray) -> SegmentationResult:
        if ink_mask is None or ink_mask.size == 0:
            raise SegmentationError("Cannot segment an empty ink mask.")

        h, w = ink_mask.shape[:2]
        if not np.any(ink_mask):
            return SegmentationResult()

        # 1. Line segmentation via horizontal projection
        horiz_proj = (ink_mask > 0).sum(axis=1).astype(np.float32)
        line_runs = _find_1d_runs(horiz_proj, min_val=max(1.0, w * 0.001), min_gap=max(4, h // 120))
        if not line_runs:
            ys, xs = np.where(ink_mask > 0)
            line_runs = [(int(ys.min()), int(ys.max()) + 1)]

        line_boxes: list[tuple[int, int, int, int]] = []
        word_boxes: list[tuple[int, int, int, int]] = []
        characters: list[SegmentedCharacter] = []
        line_baselines: list[float] = []

        for l_idx, (y0, y1) in enumerate(line_runs):
            line_slice = ink_mask[y0:y1, :]
            col_proj = (line_slice > 0).sum(axis=0).astype(np.float32)
            active_cols = np.where(col_proj > 0)[0]
            if active_cols.size == 0:
                continue
            lx0, lx1 = int(active_cols.min()), int(active_cols.max()) + 1
            lh = max(1, y1 - y0)
            line_boxes.append((lx0, y0, lx1 - lx0, lh))

            # Estimate baseline as 82nd percentile of lower ink pixel Y coordinates in this line
            l_ys, _ = np.where(line_slice > 0)
            baseline_abs = float(y0 + np.percentile(l_ys, 82)) if l_ys.size > 0 else float(y0 + lh * 0.8)
            line_baselines.append(baseline_abs)

            # 2. Word segmentation using word-gap threshold proportional to line height
            word_gap = max(6, int(lh * 0.35))
            word_runs = _find_1d_runs(col_proj, min_val=0.5, min_gap=word_gap)

            for w_idx, (wx0, wx1) in enumerate(word_runs):
                word_slice = line_slice[:, wx0:wx1]
                wy_active = np.where((word_slice > 0).sum(axis=1) > 0)[0]
                if wy_active.size == 0:
                    continue
                wy0 = y0 + int(wy_active.min())
                wy1 = y0 + int(wy_active.max()) + 1
                word_boxes.append((wx0, wy0, wx1 - wx0, wy1 - wy0))

                # 3. Character segmentation inside word
                char_crops = self._segment_word_into_chars(
                    ink_mask[wy0:wy1, wx0:wx1], wx0, wy0, lh
                )
                for c_idx, (cx, cy, cw, ch) in enumerate(char_crops):
                    char_mask = ink_mask[cy : cy + ch, cx : cx + cw]
                    rel_base = baseline_abs - cy
                    topo = analyze_stroke_topology_from_mask(
                        char_mask,
                        baseline_y_rel=rel_base,
                        norm_height_px=float(max(lh, 10)),
                    )
                    if not topo.strokes:
                        continue
                    characters.append(
                        SegmentedCharacter(
                            bbox=(cx, cy, cw, ch),
                            line_index=l_idx,
                            word_index=w_idx,
                            char_index=c_idx,
                            strokes=topo.strokes,
                            width_norm=round(cw / max(float(lh), 1.0), 3),
                            height_norm=round(ch / max(float(lh), 1.0), 3),
                            confidence=0.70 if len(topo.strokes) <= 4 else 0.52,
                            entry_point=topo.entry_point,
                            exit_point=topo.exit_point,
                            entry_tangent=topo.entry_tangent,
                            exit_tangent=topo.exit_tangent,
                            loop_roundness=topo.loop_roundness,
                            junction_count=topo.junction_count,
                            endpoint_count=topo.endpoint_count,
                        )
                    )

        return SegmentationResult(
            line_boxes=line_boxes,
            word_boxes=word_boxes,
            characters=characters,
            line_baselines_y=line_baselines,
        )

    def _segment_word_into_chars(
        self,
        word_mask: np.ndarray,
        offset_x: int,
        offset_y: int,
        line_height: int,
    ) -> list[tuple[int, int, int, int]]:
        num_labels, _, stats, _ = cv2.connectedComponentsWithStats(word_mask, connectivity=8)
        boxes: list[tuple[int, int, int, int]] = []
        for cid in range(1, num_labels):
            x, y, w, h, area = [int(v) for v in stats[cid]]
            if area < 4:
                continue
            boxes.append((offset_x + x, offset_y + y, w, h))

        if not boxes:
            return []

        # Sort left-to-right and merge vertically aligned components (e.g. 'i'/'j' dot + stem)
        boxes.sort(key=lambda b: b[0])
        merged: list[tuple[int, int, int, int]] = [boxes[0]]
        for bx, by, bw, bh in boxes[1:]:
            px, py, pw, ph = merged[-1]
            # Check horizontal overlap or very close horizontal center (like i dot or t bar)
            overlap_x = min(px + pw, bx + bw) - max(px, bx)
            if overlap_x > min(bw, pw) * 0.35 or abs((px + pw * 0.5) - (bx + bw * 0.5)) < max(3.0, line_height * 0.14):
                nx0 = min(px, bx)
                ny0 = min(py, by)
                nx1 = max(px + pw, bx + bw)
                ny1 = max(py + ph, by + bh)
                merged[-1] = (nx0, ny0, nx1 - nx0, ny1 - ny0)
            else:
                merged.append((bx, by, bw, bh))

        # Split overly wide cursive/touching chunks heuristically at vertical projection minima
        final_boxes: list[tuple[int, int, int, int]] = []
        max_single_char_w = max(12, int(line_height * 1.15))
        for bx, by, bw, bh in merged:
            if bw <= max_single_char_w:
                final_boxes.append((bx, by, bw, bh))
                continue
            # Split wide connected chunk into roughly char-sized slices at valley columns
            rel_x = bx - offset_x
            rel_y = by - offset_y
            sub = word_mask[rel_y : rel_y + bh, rel_x : rel_x + bw]
            col_sum = (sub > 0).sum(axis=0)
            est_splits = max(2, int(round(bw / max(line_height * 0.62, 8.0))))
            step = bw / est_splits
            cut_points = [0]
            for k in range(1, est_splits):
                center = int(k * step)
                lo = max(cut_points[-1] + 4, center - int(step * 0.28))
                hi = min(bw - 4, center + int(step * 0.28))
                if lo < hi:
                    min_col = lo + int(np.argmin(col_sum[lo:hi]))
                    cut_points.append(min_col)
            cut_points.append(bw)
            for c0, c1 in zip(cut_points, cut_points[1:]):
                if c1 - c0 >= 3:
                    final_boxes.append((bx + c0, by, c1 - c0, bh))

        return final_boxes
