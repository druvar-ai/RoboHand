"""OpenCV computer vision detector for shapes, connectors, arrows, and text regions in diagram images."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from core.diagram.diagram_models import BBox, DiagramConnector, DiagramShape, ShapeKind
from core.geometry.strokes import Point2D


@dataclass
class RasterDetectionOutput:
    """Raw shapes, connectors, and candidate text bounding boxes detected in a diagram image."""

    shapes: list[DiagramShape] = field(default_factory=list)
    connectors: list[DiagramConnector] = field(default_factory=list)
    text_boxes_px: list[BBox] = field(default_factory=list)
    is_valid_diagram: bool = False
    confidence: float = 0.0


class RasterDiagramDetector:
    """Detects shapes (rects, rounded rects, circles, diamonds, containers), lines, arrows, and text boxes."""

    def detect(self, bgr: np.ndarray) -> RasterDetectionOutput:
        if bgr is None or bgr.size == 0 or bgr.ndim != 3:
            return RasterDetectionOutput()

        h, w = bgr.shape[:2]
        if w < 50 or h < 40:
            return RasterDetectionOutput()

        # 1. Estimate background paper color from image border pixels
        border_pixels = np.concatenate(
            [bgr[0, :], bgr[-1, :], bgr[:, 0], bgr[:, -1]], axis=0
        )
        bg_bgr = np.median(border_pixels, axis=0).astype(np.int16)

        # 2. Dual-cue structure mask:
        #    (a) Edge/gradient mask catches thin light-gray borders (#b5b5ae on white)
        #    (b) Fill difference mask catches filled boxes (e.g. pale blue/gray fills)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        gx = cv2.Sobel(gray, cv2.CV_16S, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_16S, 0, 1, ksize=3)
        grad = np.maximum(np.abs(gx), np.abs(gy))
        edge_mask = np.where(grad > 24, 255, 0).astype(np.uint8)

        diff = np.max(np.abs(bgr.astype(np.int16) - bg_bgr[None, None, :]), axis=2)
        fill_mask = np.where(diff > 10, 255, 0).astype(np.uint8)

        shape_cue = cv2.bitwise_or(edge_mask, fill_mask)
        shape_cue = cv2.morphologyEx(shape_cue, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))

        # 3. Detect dark ink (text + strong lines/borders)
        dark_ink = self._detect_dark_ink(bgr, bg_bgr)

        # 4. Detect closed geometric shapes (filtering out small solid text blobs)
        shapes = self._detect_shapes(shape_cue, fill_mask, edge_mask, dark_ink, w, h)

        # 5. Detect candidate text boxes (excluding shape borders and thin connector stems)
        text_boxes = self._detect_text_boxes(dark_ink, shapes, w, h)

        # 6. Detect connecting lines and arrows (from non-shape, non-text residual edges)
        connectors = self._detect_connectors_and_arrows(edge_mask, dark_ink, shapes, text_boxes, w, h)

        # 7. Link nested hierarchy (containers)
        self._assign_containers(shapes)

        has_enough = len(shapes) >= 1 or len(connectors) >= 2
        conf = self._compute_detection_confidence(shapes, connectors, text_boxes)
        return RasterDetectionOutput(
            shapes=shapes,
            connectors=connectors,
            text_boxes_px=text_boxes,
            is_valid_diagram=has_enough,
            confidence=conf,
        )

    def _detect_dark_ink(self, bgr: np.ndarray, bg_bgr: np.ndarray) -> np.ndarray:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        adaptive = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 14
        )
        luma_diff = int(np.mean(bg_bgr)) - gray.astype(np.int16)
        dark = (adaptive > 0) & (luma_diff > 45)
        return np.where(dark, 255, 0).astype(np.uint8)

    def _detect_shapes(
        self,
        shape_cue: np.ndarray,
        fill_mask: np.ndarray,
        edge_mask: np.ndarray,
        dark_ink: np.ndarray,
        img_w: int,
        img_h: int,
    ) -> list[DiagramShape]:
        candidates: list[tuple[BBox, ShapeKind, float, float, float]] = []
        img_area = float(img_w * img_h)

        hollow_closed = cv2.morphologyEx(edge_mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        for source_mask in (fill_mask, hollow_closed, shape_cue):
            contours, _ = cv2.findContours(source_mask, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in contours:
                x, y, bw, bh = cv2.boundingRect(cnt)
                area = float(cv2.contourArea(cnt))
                if bw < max(36, int(img_w * 0.04)) or bh < max(24, int(img_h * 0.06)):
                    continue
                if area < 600 or (bw * bh) > 0.90 * img_area:
                    continue
                if min(bw, bh) < 16 and max(bw, bh) > 45:
                    continue

                bbox = BBox(x0=float(x), y0=float(y), x1=float(x + bw), y1=float(y + bh))
                box_area = float(bw * bh)
                fill_ratio = area / max(1.0, box_area)
                peri = max(1.0, cv2.arcLength(cnt, True))
                circularity = (4.0 * math.pi * area) / (peri * peri)
                approx = cv2.approxPolyDP(cnt, 0.025 * peri, True)
                n_verts = len(approx)

                if fill_ratio < 0.44:
                    continue

                # Reject solid text-letter blobs whose interior dark_ink density is very high and small
                if bw < img_w * 0.12 and bh < img_h * 0.18:
                    roi_ink = dark_ink[y : y + bh, x : x + bw]
                    ink_density = float(np.count_nonzero(roi_ink)) / max(1.0, box_area)
                    if ink_density > 0.35:
                        continue

                kind: ShapeKind
                corner_ratio = 0.0
                if circularity >= 0.78 and 0.72 <= (bw / max(1.0, float(bh))) <= 1.38:
                    kind = "circle"
                elif circularity >= 0.74 and n_verts >= 7 and fill_ratio < 0.85:
                    kind = "ellipse"
                elif n_verts == 4 and 0.45 <= fill_ratio <= 0.65:
                    kind = "diamond"
                elif fill_ratio >= 0.82:
                    if self._has_rounded_corners(source_mask[y : y + bh, x : x + bw], bw, bh) or n_verts >= 6:
                        kind = "rounded_rectangle"
                        corner_ratio = 0.15
                    else:
                        kind = "rectangle"
                else:
                    continue

                conf = min(0.96, 0.65 + 0.30 * fill_ratio)
                candidates.append((bbox, kind, corner_ratio, conf, box_area))

        # Deduplicate overlapping inner/outer border contours (IoU > 0.68)
        candidates.sort(key=lambda item: item[4], reverse=True)
        kept: list[tuple[BBox, ShapeKind, float, float]] = []
        for bbox, kind, cr, conf, _ in candidates:
            if any(_bbox_iou(bbox, kb) > 0.68 for kb, _, _, _ in kept):
                continue
            kept.append((bbox, kind, cr, conf))

        # Remove tiny phantom boxes that are smaller than 15% of an enclosing shape unless multiple siblings exist
        filtered: list[tuple[BBox, ShapeKind, float, float]] = []
        for i, item in enumerate(kept):
            b = item[0]
            enclosing = [
                other[0] for j, other in enumerate(kept)
                if i != j and other[0].contains_bbox(b, tol=4.0) and other[0].area > b.area * 1.5
            ]
            if enclosing and b.area < 0.12 * enclosing[0].area:
                # Check if sibling sub-boxes exist inside same container
                siblings = sum(
                    1 for j, other in enumerate(kept)
                    if i != j and enclosing[0].contains_bbox(other[0], tol=4.0)
                )
                if siblings < 2:
                    continue
            filtered.append(item)

        filtered.sort(key=lambda it: (round(it[0].y0 / max(10.0, img_h * 0.08)), it[0].x0))

        shapes: list[DiagramShape] = []
        for idx, (bbox, kind, cr, conf) in enumerate(filtered, start=1):
            norm_bbox = BBox(
                x0=round(bbox.x0 / img_w, 5),
                y0=round(bbox.y0 / img_h, 5),
                x1=round(bbox.x1 / img_w, 5),
                y1=round(bbox.y1 / img_h, 5),
            )
            shapes.append(
                DiagramShape(
                    id=f"shape_{idx}",
                    kind=kind,
                    bbox=norm_bbox,
                    corner_radius_ratio=cr,
                    is_container=(bbox.width >= 0.60 * img_w and bbox.height < 0.30 * img_h),
                    confidence=round(conf, 3),
                )
            )
        return shapes

    def _has_rounded_corners(self, roi_mask: np.ndarray, bw: int, bh: int) -> bool:
        """Check whether the 4 extreme corners of a bounding box are empty while edge midpoints are filled."""
        if bw < 20 or bh < 20:
            return False
        patch = max(2, min(5, min(bw, bh) // 10))
        corners = [
            roi_mask[0:patch, 0:patch],
            roi_mask[0:patch, bw - patch : bw],
            roi_mask[bh - patch : bh, 0:patch],
            roi_mask[bh - patch : bh, bw - patch : bw],
        ]
        empty_corners = sum(1 for c in corners if np.count_nonzero(c) == 0)
        return empty_corners >= 3

    def _assign_containers(self, shapes: list[DiagramShape]) -> None:
        for i, parent in enumerate(shapes):
            child_count = 0
            for j, child in enumerate(shapes):
                if i == j:
                    continue
                if parent.bbox.area > child.bbox.area * 1.4 and parent.bbox.contains_bbox(child.bbox, tol=0.015):
                    child.parent_id = parent.id
                    child_count += 1
            if child_count >= 2:
                parent.is_container = True
                parent.kind = "container"

    def _detect_text_boxes(
        self,
        dark_ink: np.ndarray,
        shapes: list[DiagramShape],
        img_w: int,
        img_h: int,
    ) -> list[BBox]:
        """Group dark ink glyphs into text line boxes while ignoring shape borders and thin connector stems."""
        ink_only = dark_ink.copy()
        for sh in shapes:
            x0 = int(sh.bbox.x0 * img_w)
            y0 = int(sh.bbox.y0 * img_h)
            x1 = int(sh.bbox.x1 * img_w)
            y1 = int(sh.bbox.y1 * img_h)
            cv2.rectangle(ink_only, (x0, y0), (x1, y1), 0, thickness=10)

        # Strip pure thin vertical connector stems (>= 14px tall, <= 4px wide) before horizontal text grouping
        vert_len = max(14, img_h // 24)
        vert_stems = cv2.morphologyEx(
            ink_only, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, vert_len))
        )
        # Only remove stems that are horizontally isolated (no adjacent glyph strokes within 3px)
        num_v, v_labels, v_stats, _ = cv2.connectedComponentsWithStats(vert_stems, connectivity=8)
        for cid in range(1, num_v):
            vx, vy, vw, vh, _ = [int(v) for v in v_stats[cid]]
            if vw <= 4 and vh >= vert_len:
                ink_only[v_labels == cid] = 0

        # Strip long thin horizontal lines
        horiz_len = max(30, img_w // 10)
        horiz_lines = cv2.morphologyEx(
            ink_only, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (horiz_len, 1))
        )
        ink_only = cv2.bitwise_and(ink_only, cv2.bitwise_not(horiz_lines))

        horiz_k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(10, img_w // 85), 2))
        grouped = cv2.dilate(ink_only, horiz_k, iterations=1)
        num_labels, _, stats, _ = cv2.connectedComponentsWithStats(grouped, connectivity=8)

        boxes: list[BBox] = []
        for cid in range(1, num_labels):
            x, y, bw, bh, area = [int(v) for v in stats[cid]]
            if bw < 8 or bh < 6 or area < 20:
                continue
            # Check pre-dilation ink width inside box to reject residual thin vertical stems
            sub_pre = ink_only[y : y + bh, x : x + bw]
            ys, xs = np.where(sub_pre > 0)
            if xs.size == 0:
                continue
            raw_w = int(xs.max() - xs.min() + 1)
            raw_h = int(ys.max() - ys.min() + 1)
            if raw_w <= 5 and raw_h >= 14:
                continue
            boxes.append(
                BBox(
                    x0=float(x + int(xs.min())),
                    y0=float(y + int(ys.min())),
                    x1=float(x + int(xs.max()) + 1),
                    y1=float(y + int(ys.max()) + 1),
                )
            )

        boxes.sort(key=lambda b: (round(b.y0 / 12.0), b.x0))
        return boxes

    def _detect_connectors_and_arrows(
        self,
        edge_mask: np.ndarray,
        dark_ink: np.ndarray,
        shapes: list[DiagramShape],
        text_boxes: list[BBox],
        img_w: int,
        img_h: int,
    ) -> list[DiagramConnector]:
        """Detect lines and arrows outside shape borders and text regions."""
        residual = cv2.bitwise_or(edge_mask, dark_ink)

        # Erase shape border bands cleanly (10px) so stroked box edges never become phantom lines
        for sh in shapes:
            x0 = int(sh.bbox.x0 * img_w)
            y0 = int(sh.bbox.y0 * img_h)
            x1 = int(sh.bbox.x1 * img_w)
            y1 = int(sh.bbox.y1 * img_h)
            cv2.rectangle(residual, (x0, y0), (x1, y1), 0, thickness=10)

        for tb in text_boxes:
            cv2.rectangle(
                residual,
                (max(0, int(tb.x0) - 2), max(0, int(tb.y0) - 2)),
                (min(img_w - 1, int(tb.x1) + 2), min(img_h - 1, int(tb.y1) + 2)),
                0,
                thickness=-1,
            )

        raw_segments: list[tuple[float, float, float, float]] = []
        lines_p = cv2.HoughLinesP(
            residual,
            rho=1,
            theta=np.pi / 180.0,
            threshold=14,
            minLineLength=14,
            maxLineGap=5,
        )
        if lines_p is not None:
            for item in lines_p.reshape(-1, 4):
                raw_segments.append((float(item[0]), float(item[1]), float(item[2]), float(item[3])))

        # Extract linear connected components (catches thin low-contrast vertical/horizontal stems)
        num_labels, _, stats, _ = cv2.connectedComponentsWithStats(residual, connectivity=8)
        for cid in range(1, num_labels):
            x, y, bw, bh, area = [int(v) for v in stats[cid]]
            if max(bw, bh) < 12 or min(bw, bh) > 16:
                continue
            aspect = max(bw, bh) / max(1.0, float(min(bw, bh)))
            if aspect >= 2.8 and area >= 15:
                if bh >= bw:
                    cx = x + bw * 0.5
                    raw_segments.append((cx, float(y), cx, float(y + bh)))
                else:
                    cy = y + bh * 0.5
                    raw_segments.append((float(x), cy, float(x + bw), cy))

        merged = self._merge_nearby_segments(raw_segments)

        connectors: list[DiagramConnector] = []
        for idx, (x0, y0, x1, y1) in enumerate(merged, start=1):
            end_arrow = self._has_arrowhead_near(residual, x1, y1, x0, y0, img_w, img_h)
            start_arrow = self._has_arrowhead_near(residual, x0, y0, x1, y1, img_w, img_h)

            if start_arrow and end_arrow:
                ckind = "double_arrow"
            elif start_arrow or end_arrow:
                ckind = "arrow"
            else:
                ckind = "line"

            nx0, ny0 = x0 / img_w, y0 / img_h
            nx1, ny1 = x1 / img_w, y1 / img_h
            src_id = self._nearest_shape_id(nx0, ny0, shapes)
            dst_id = self._nearest_shape_id(nx1, ny1, shapes)

            connectors.append(
                DiagramConnector(
                    id=f"conn_{idx}",
                    kind=ckind,
                    points=[Point2D(x=round(nx0, 5), y=round(ny0, 5)), Point2D(x=round(nx1, 5), y=round(ny1, 5))],
                    has_start_arrow=start_arrow,
                    has_end_arrow=end_arrow,
                    source_shape_id=src_id,
                    target_shape_id=dst_id,
                    confidence=0.82 if (src_id or dst_id) else 0.65,
                )
            )
        return connectors

    def _merge_nearby_segments(
        self,
        segments: list[tuple[float, float, float, float]],
    ) -> list[tuple[float, float, float, float]]:
        kept: list[tuple[float, float, float, float]] = []
        ordered = sorted(
            segments,
            key=lambda s: math.hypot(s[2] - s[0], s[3] - s[1]),
            reverse=True,
        )
        for seg in ordered:
            x0, y0, x1, y1 = seg
            if math.hypot(x1 - x0, y1 - y0) < 12.0:
                continue
            mx, my = (x0 + x1) * 0.5, (y0 + y1) * 0.5
            ang = math.atan2(y1 - y0, x1 - x0) % math.pi
            dup = False
            for kx0, ky0, kx1, ky1 in kept:
                kmx, kmy = (kx0 + kx1) * 0.5, (ky0 + ky1) * 0.5
                kang = math.atan2(ky1 - ky0, kx1 - kx0) % math.pi
                ang_diff = min(abs(ang - kang), math.pi - abs(ang - kang))
                if ang_diff < 0.25 and math.hypot(mx - kmx, my - kmy) < 14.0:
                    dup = True
                    break
            if not dup:
                kept.append(seg)
        return kept

    def _has_arrowhead_near(
        self,
        residual: np.ndarray,
        tip_x: float,
        tip_y: float,
        tail_x: float,
        tail_y: float,
        img_w: int,
        img_h: int,
    ) -> bool:
        dx = tip_x - tail_x
        dy = tip_y - tail_y
        length = math.hypot(dx, dy)
        if length < 12.0:
            return False
        ux, uy = dx / length, dy / length
        px, py = -uy, ux
        spread_hits = 0
        for back in (4.0, 7.0, 10.0):
            bx = tip_x - ux * back
            by = tip_y - uy * back
            left_hit = False
            right_hit = False
            for offset in range(3, 9):
                lx = int(round(bx + px * offset))
                ly = int(round(by + py * offset))
                rx = int(round(bx - px * offset))
                ry = int(round(by - py * offset))
                if 0 <= lx < img_w and 0 <= ly < img_h and residual[ly, lx] > 0:
                    left_hit = True
                if 0 <= rx < img_w and 0 <= ry < img_h and residual[ry, rx] > 0:
                    right_hit = True
            if left_hit and right_hit:
                spread_hits += 1
        return spread_hits >= 2

    def _nearest_shape_id(
        self,
        nx: float,
        ny: float,
        shapes: list[DiagramShape],
        max_dist: float = 0.08,
    ) -> str | None:
        best_id: str | None = None
        best_d = max_dist
        for sh in shapes:
            dx = max(sh.bbox.x0 - nx, 0.0, nx - sh.bbox.x1)
            dy = max(sh.bbox.y0 - ny, 0.0, ny - sh.bbox.y1)
            d = math.hypot(dx, dy)
            if d <= best_d:
                best_d = d
                best_id = sh.id
        return best_id

    def _compute_detection_confidence(
        self,
        shapes: list[DiagramShape],
        connectors: list[DiagramConnector],
        text_boxes: list[BBox],
    ) -> float:
        if not shapes and not connectors:
            return 0.1
        shape_score = min(1.0, len(shapes) / 4.0) * 0.55
        conn_score = min(1.0, len(connectors) / 3.0) * 0.25
        text_score = min(1.0, len(text_boxes) / 4.0) * 0.20
        return round(min(0.95, max(0.35, shape_score + conn_score + text_score)), 3)


def _bbox_iou(a: BBox, b: BBox) -> float:
    ix0 = max(a.x0, b.x0)
    iy0 = max(a.y0, b.y0)
    ix1 = min(a.x1, b.x1)
    iy1 = min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = a.area + b.area - inter
    return inter / max(1e-6, union)
