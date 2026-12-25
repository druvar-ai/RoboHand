"""Stage 2: Color-aware horizontal ruled-line detection & crossing-stroke-preserving removal.

Designed specifically to distinguish repeating notebook ruling (light, dark, colored,
dotted, or slightly curved) from actual handwriting, handwritten underlines, arrows,
diagrams, punctuation, and mathematical notation.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import cv2
import numpy as np
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class RuledLineRemovalConfig(BaseModel):
    """User-adjustable parameters for Stage 2 ruled-line detection and removal."""

    enabled: bool = True
    sensitivity: float = Field(default=0.55, ge=0.0, le=1.0)
    min_line_width_ratio: float = Field(default=0.28, ge=0.10, le=0.90)
    max_line_thickness_px: int = Field(default=9, ge=2, le=24)
    periodicity_check: bool = True
    handle_dotted_lines: bool = True
    handle_curved_lines: bool = True
    preserve_colored_handwriting: bool = True
    inpaint_radius_px: int = Field(default=2, ge=1, le=8)


@dataclass
class RuledLineRemovalResult:
    """Intermediate and final outputs of Stage 2 ruled-line removal for one page."""

    original_bgr: np.ndarray
    ruled_line_mask: np.ndarray  # uint8 {0, 255} pixels removed as notebook ruling
    cleaned_bgr: np.ndarray
    detected_line_count: int = 0
    removed_pixel_count: int = 0
    line_positions_y: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _estimate_paper_background_bgr(bgr: np.ndarray) -> np.ndarray:
    """Estimate smooth local paper color/illumination robustly across shadows."""
    h, w = bgr.shape[:2]
    sigma = max(18.0, min(55.0, min(h, w) * 0.045))
    return cv2.GaussianBlur(bgr, (0, 0), sigmaX=sigma, sigmaY=sigma)


def _build_dark_and_color_residual(bgr: np.ndarray, sens: float) -> np.ndarray:
    """Return binary candidate mask highlighting ink & ruling of ANY color (gray, blue, cyan, pink, red)."""
    bg_bgr = _estimate_paper_background_bgr(bgr)
    # Per-channel absolute difference captures light colored ruling even when grayscale contrast is weak
    diff_bgr = cv2.absdiff(bg_bgr, bgr)
    max_diff = np.max(diff_bgr, axis=2).astype(np.uint8)

    # Also detect luminance darkening relative to local paper illumination
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    bg_gray = cv2.cvtColor(bg_bgr, cv2.COLOR_BGR2GRAY)
    dark_diff = cv2.subtract(bg_gray, gray)

    combined = cv2.max(max_diff, dark_diff)
    # Lower threshold when sensitivity is higher (range ~12..34 out of 255)
    thr = int(round(34.0 - 22.0 * max(0.0, min(1.0, sens))))
    _, mask = cv2.threshold(combined, thr, 255, cv2.THRESH_BINARY)
    return mask


def _detect_crossing_handwriting_mask(bgr: np.ndarray, fg_mask: np.ndarray) -> np.ndarray:
    """Identify handwriting strokes crossing or touching horizontal lines using vertical/diagonal energy."""
    h, w = fg_mask.shape[:2]
    # Vertical stroke openings detect stems, ascenders, descenders, and crossing ink above/below ruling
    v_k_len = max(5, min(13, int(round(h / 160.0))))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_k_len))
    v_strokes = cv2.morphologyEx(fg_mask, cv2.MORPH_OPEN, v_kernel, iterations=1)

    # Also check diagonal/strong local contrast strokes extending immediately above or below a line
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    # Vertical/diagonal edges have meaningful |gx| relative to |gy|
    abs_gx = np.abs(gx)
    abs_gy = np.abs(gy)
    cross_edge = ((abs_gx >= 38.0) & (abs_gx >= abs_gy * 0.45)).astype(np.uint8) * 255
    cross_edge = cv2.bitwise_and(cross_edge, fg_mask)

    protected = cv2.bitwise_or(v_strokes, cross_edge)
    # Slight dilation protects anti-aliased edges of crossing ink
    protected = cv2.dilate(protected, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)), iterations=1)
    return protected


def _filter_periodic_lines(
    candidates: list[tuple[int, int, int, int, int]],
    page_w: int,
    *,
    periodicity_check: bool,
) -> list[int]:
    """Select candidate label IDs representing genuine notebook ruling rather than underlines/diagrams.

    Each candidate is (label_id, y_center, span_w, mean_thickness, bbox_h).
    """
    if not candidates:
        return []

    # Very long, thin lines (>= 60% of page width) are almost always notebook ruling
    if not periodicity_check or len(candidates) < 3:
        return [c[0] for c in candidates]

    ys = sorted(c[1] for c in candidates)
    diffs = [b - a for a, b in zip(ys, ys[1:]) if (b - a) >= 12]
    if not diffs:
        return [c[0] for c in candidates]

    # Estimate dominant vertical spacing using median of positive gaps (robust to missing/extra lines)
    # Group gaps close to each other to pick the modal notebook line pitch
    best_pitch = float(np.median(diffs))
    best_support = 0
    for d in diffs:
        support = sum(1 for g in diffs if abs(g - d) <= max(6.0, d * 0.14))
        if support > best_support:
            best_support = support
            best_pitch = float(np.median([g for g in diffs if abs(g - d) <= max(6.0, d * 0.14)]))

    tol = max(7.0, best_pitch * 0.18)
    kept: list[int] = []
    for label_id, yc, span_w, _mean_t, _bh in candidates:
        # Very wide lines (>= 55% width) always qualify
        if span_w >= page_w * 0.55:
            kept.append(label_id)
            continue
        # Shorter lines must align with the repeating notebook pitch (multiples 1..3)
        aligned = False
        for other_y in ys:
            if other_y == yc:
                continue
            gap = abs(other_y - yc)
            if gap < best_pitch * 0.7:
                continue
            mult = round(gap / best_pitch)
            if 1 <= mult <= 3 and abs(gap - mult * best_pitch) <= tol:
                aligned = True
                break
        if aligned:
            kept.append(label_id)

    # If periodicity filter discarded everything unexpectedly, keep only wide lines (>= 45% width)
    if not kept:
        kept = [c[0] for c in candidates if c[2] >= page_w * 0.45]
    return kept


def _dominant_color_of_line(bgr: np.ndarray, line_pixels: np.ndarray) -> np.ndarray | None:
    """Estimate median BGR color of a candidate ruled line to protect contrasting handwriting."""
    ys, xs = np.where(line_pixels > 0)
    if ys.size < 20:
        return None
    samples = bgr[ys, xs].astype(np.float32)
    return np.median(samples, axis=0)


def detect_and_remove_ruled_lines(
    bgr: np.ndarray,
    config: RuledLineRemovalConfig | None = None,
) -> RuledLineRemovalResult:
    """Detect horizontal notebook ruling and reconstruct background without damaging crossing handwriting."""
    cfg = config or RuledLineRemovalConfig()
    if bgr is None or bgr.size == 0:
        raise ValueError("Cannot remove ruled lines from an empty image.")

    if not cfg.enabled:
        return RuledLineRemovalResult(
            original_bgr=bgr.copy(),
            ruled_line_mask=np.zeros(bgr.shape[:2], dtype=np.uint8),
            cleaned_bgr=bgr.copy(),
            detected_line_count=0,
            removed_pixel_count=0,
            line_positions_y=[],
        )

    h, w = bgr.shape[:2]
    if w < 80 or h < 80:
        return RuledLineRemovalResult(
            original_bgr=bgr.copy(),
            ruled_line_mask=np.zeros((h, w), dtype=np.uint8),
            cleaned_bgr=bgr.copy(),
        )

    fg_mask = _build_dark_and_color_residual(bgr, cfg.sensitivity)

    # 1. Extract thin horizontal line candidates
    # Opening with a wide horizontal kernel isolates ruling (and long horizontal strokes)
    open_w = max(36, min(w // 6, int(round(w * cfg.min_line_width_ratio * 0.25))))
    if cfg.handle_dotted_lines:
        # Bridge tiny gaps inside dotted/dashed ruled lines before horizontal opening
        bridge_k = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 1))
        bridged = cv2.morphologyEx(fg_mask, cv2.MORPH_CLOSE, bridge_k, iterations=1)
    else:
        bridged = fg_mask

    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (open_w, 1))
    horiz_raw = cv2.morphologyEx(bridged, cv2.MORPH_OPEN, h_kernel, iterations=1)

    # Optional slight-curve recovery: join nearby thin horizontal fragments along same row band
    if cfg.handle_curved_lines:
        curve_close_w = max(25, w // 18)
        curve_k = cv2.getStructuringElement(cv2.MORPH_RECT, (curve_close_w, 3))
        horiz_joined = cv2.morphologyEx(horiz_raw, cv2.MORPH_CLOSE, curve_k, iterations=1)
    else:
        horiz_joined = horiz_raw

    # 2. Connected-component filtering: enforce min width & max thickness
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(horiz_joined, connectivity=8)
    min_span_px = int(round(w * cfg.min_line_width_ratio))
    candidates: list[tuple[int, int, int, int, int]] = []
    max_curve_h = int(round(cfg.max_line_thickness_px * (2.6 if cfg.handle_curved_lines else 1.5)))

    for lbl in range(1, num_labels):
        bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        top = int(stats[lbl, cv2.CC_STAT_TOP])
        if bw < min_span_px or area < max(40, bw):
            continue
        mean_thick = area / max(1.0, float(bw))
        if mean_thick > cfg.max_line_thickness_px or bh > max_curve_h:
            continue
        # Reject thick text blocks or solid bars that merely happen to be wide
        if bh > 0 and (bw / float(bh)) < 12.0 and not cfg.handle_curved_lines:
            continue
        yc = top + bh // 2
        candidates.append((lbl, yc, bw, int(round(mean_thick)), bh))

    kept_labels = _filter_periodic_lines(candidates, w, periodicity_check=cfg.periodicity_check)
    if not kept_labels:
        return RuledLineRemovalResult(
            original_bgr=bgr.copy(),
            ruled_line_mask=np.zeros((h, w), dtype=np.uint8),
            cleaned_bgr=bgr.copy(),
            detected_line_count=0,
            removed_pixel_count=0,
            line_positions_y=[],
        )

    # Intersect kept horizontal line envelopes with the actual foreground pixels (never eat blank paper!)
    cand_mask = np.isin(labels, kept_labels).astype(np.uint8) * 255
    # Dilate slightly vertically only inside the candidate mask to catch anti-aliased fringe of ruling
    cand_mask_env = cv2.dilate(cand_mask, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 3)), iterations=1)
    line_mask = cv2.bitwise_and(cand_mask_env, fg_mask)

    # 3. Protect crossing handwriting strokes (black, blue, green, etc.)
    crossing_mask = _detect_crossing_handwriting_mask(bgr, fg_mask)
    safe_removal_mask = cv2.subtract(line_mask, crossing_mask)

    # Color-consistency guard: if ruling is light/colored and handwriting crossing it has very different color,
    # preserve pixels whose BGR color differs strongly from that line's median color.
    if cfg.preserve_colored_handwriting:
        for lbl in kept_labels:
            comp_raw = ((labels == lbl).astype(np.uint8) * 255) & line_mask
            med_col = _dominant_color_of_line(bgr, comp_raw)
            if med_col is None:
                continue
            ys, xs = np.where((safe_removal_mask > 0) & (cv2.dilate(comp_raw, np.ones((3, 1), np.uint8)) > 0))
            if ys.size == 0:
                continue
            px = bgr[ys, xs].astype(np.float32)
            color_dist = np.linalg.norm(px - med_col[None, :], axis=1)
            # Keep pixels that are significantly darker/differently colored than the ruling itself
            diff_idx = np.where(color_dist > 52.0)[0]
            if diff_idx.size > 0:
                safe_removal_mask[ys[diff_idx], xs[diff_idx]] = 0

    removed_px = int(cv2.countNonZero(safe_removal_mask))
    if removed_px == 0:
        cleaned = bgr.copy()
    else:
        cleaned = cv2.inpaint(
            bgr,
            safe_removal_mask,
            inpaintRadius=float(cfg.inpaint_radius_px),
            flags=cv2.INPAINT_TELEA,
        )

    kept_set = set(kept_labels)
    y_positions = sorted(c[1] for c in candidates if c[0] in kept_set)
    warnings: list[str] = []
    if removed_px > int(h * w * 0.12):
        warnings.append(
            "Large area flagged as ruled lines; inspect cleaned page and lower sensitivity if handwriting was affected."
        )

    return RuledLineRemovalResult(
        original_bgr=bgr.copy(),
        ruled_line_mask=safe_removal_mask,
        cleaned_bgr=cleaned,
        detected_line_count=len(y_positions),
        removed_pixel_count=removed_px,
        line_positions_y=y_positions,
        warnings=warnings,
    )
