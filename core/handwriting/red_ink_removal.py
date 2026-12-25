"""Dedicated Red Ink Detection, Classification, Conservative Removal, and Interactive Correction."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from pydantic import BaseModel, Field

from core.exceptions import RedInkRemovalError

logger = logging.getLogger(__name__)


class RedInkConfig(BaseModel):
    """Configurable HSV wraparound, Lab chroma, and morphological parameters for red ink removal."""

    # OpenCV HSV hue range [0..179] with wraparound for red
    hue_low_max: int = Field(default=14, ge=0, le=45)
    hue_high_min: int = Field(default=162, ge=130, le=179)
    min_saturation: int = Field(default=48, ge=10, le=255)
    min_value: int = Field(default=40, ge=0, le=255)

    # Faded red / pinkish annotation recovery via Lab a* and RGB red dominance
    enable_faded_red_detection: bool = True
    faded_lab_a_min: int = Field(default=142, ge=128, le=220)
    faded_red_excess_min: int = Field(default=28, ge=10, le=180)

    # Component filtering and overlap safety
    min_component_area: int = Field(default=6, ge=1, le=500)
    proximity_link_px: int = Field(default=8, ge=0, le=40)
    remove_red_ruled_lines: bool = True
    protect_black_blue_ink: bool = True
    inpaint_radius_px: int = Field(default=3, ge=1, le=12)
    dilate_removal_px: int = Field(default=1, ge=0, le=5)


@dataclass
class RedComponentInfo:
    """Metadata for a single detected red connected component."""

    component_id: int
    category: Literal["tick", "cross", "signature", "annotation", "red_line", "small_speck"]
    bbox: tuple[int, int, int, int]  # (x, y, w, h)
    area_px: int
    overlaps_ink: bool
    removed: bool


@dataclass
class RedInkRemovalResult:
    """Output of automated red ink detection and conservative background reconstruction."""

    original_bgr: np.ndarray
    cleaned_bgr: np.ndarray
    red_mask: np.ndarray  # uint8 {0, 255}
    removal_mask: np.ndarray  # uint8 {0, 255} actually removed pixels
    protected_ink_mask: np.ndarray  # uint8 {0, 255} black/blue ink
    uncertain_overlap_mask: np.ndarray  # uint8 {0, 255} flagged regions
    uncertain_regions: list[tuple[int, int, int, int]] = field(default_factory=list)
    components: list[RedComponentInfo] = field(default_factory=list)
    removed_pixel_count: int = 0
    flagged_overlap_count: int = 0
    summary_by_category: dict[str, int] = field(default_factory=dict)


class RedInkRemover:
    """Detects and removes red ink markings while preserving black and blue handwriting."""

    def detect_and_remove(
        self,
        bgr: np.ndarray,
        config: RedInkConfig | None = None,
    ) -> RedInkRemovalResult:
        if bgr is None or bgr.size == 0 or bgr.ndim != 3:
            raise RedInkRemovalError("Expected a valid 3-channel BGR image for red ink removal.")

        cfg = config or RedInkConfig()
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)

        h_ch, s_ch, v_ch = cv2.split(hsv)
        b_ch, g_ch, r_ch = cv2.split(bgr)
        _, a_ch, _ = cv2.split(lab)

        # 1. Hue wraparound red mask: H in [0..hue_low_max] OR [hue_high_min..179]
        # Include Lab a* >= 134 to prevent false positives on warm/yellowed paper shadows
        hue_wrap_mask = ((h_ch <= cfg.hue_low_max) | (h_ch >= cfg.hue_high_min))
        red_excess = r_ch.astype(np.int16) - np.maximum(g_ch, b_ch).astype(np.int16)
        strong_red = (
            hue_wrap_mask
            & (s_ch >= cfg.min_saturation)
            & (v_ch >= cfg.min_value)
            & (red_excess >= 15)
            & (a_ch >= 134)
        )

        # 2. Faded red ink detection using Lab a* + RGB red excess
        if cfg.enable_faded_red_detection:
            faded_red = (
                hue_wrap_mask
                & (a_ch >= cfg.faded_lab_a_min)
                & (red_excess >= cfg.faded_red_excess_min)
                & (v_ch >= cfg.min_value)
            )
            raw_red = np.where(strong_red | faded_red, 255, 0).astype(np.uint8)
        else:
            raw_red = np.where(strong_red, 255, 0).astype(np.uint8)

        # 3. Identify non-red handwriting (black/dark gray and blue ink)
        non_red_ink = self._detect_non_red_handwriting(bgr, hsv, a_ch)

        # 4. Connected-component analysis & classification
        num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(raw_red, connectivity=8)

        # Determine which small specks sit near larger red annotations so broken pen strokes are kept together
        major_mask = np.zeros_like(raw_red)
        for cid in range(1, num_labels):
            if int(stats[cid, cv2.CC_STAT_AREA]) >= max(cfg.min_component_area * 3, 24):
                major_mask[labels == cid] = 255

        if cfg.proximity_link_px > 0 and np.any(major_mask):
            link_k = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (2 * cfg.proximity_link_px + 1, 2 * cfg.proximity_link_px + 1)
            )
            major_vicinity = cv2.dilate(major_mask, link_k)
        else:
            major_vicinity = np.zeros_like(raw_red)

        dilated_ink = cv2.dilate(non_red_ink, np.ones((3, 3), np.uint8), iterations=1)
        filtered_red_mask = np.zeros_like(raw_red)
        components: list[RedComponentInfo] = []
        summary: dict[str, int] = {}

        for cid in range(1, num_labels):
            x, y, w, h, area = [int(v) for v in stats[cid]]
            comp_mask = labels == cid
            near_major = bool(np.any(major_vicinity[comp_mask]))
            if area < cfg.min_component_area and not near_major:
                continue

            category = self._classify_component(comp_mask[y : y + h, x : x + w], w, h, area)
            if category == "red_line" and not cfg.remove_red_ruled_lines:
                components.append(
                    RedComponentInfo(
                        component_id=cid,
                        category=category,
                        bbox=(x, y, w, h),
                        area_px=area,
                        overlaps_ink=False,
                        removed=False,
                    )
                )
                summary[category] = summary.get(category, 0) + 1
                continue

            overlaps = bool(np.any(dilated_ink[comp_mask]))
            filtered_red_mask[comp_mask] = 255
            components.append(
                RedComponentInfo(
                    component_id=cid,
                    category=category,
                    bbox=(x, y, w, h),
                    area_px=area,
                    overlaps_ink=overlaps,
                    removed=True,
                )
            )
            summary[category] = summary.get(category, 0) + 1

        # 5. Conservative overlap handling: never erase core black/blue handwriting pixels
        if cfg.dilate_removal_px > 0:
            dk = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (2 * cfg.dilate_removal_px + 1, 2 * cfg.dilate_removal_px + 1)
            )
            expanded_red = cv2.dilate(filtered_red_mask, dk)
        else:
            expanded_red = filtered_red_mask.copy()

        if cfg.protect_black_blue_ink:
            # Core dark/blue ink pixels that are NOT strongly chromatic red are protected
            pure_vivid_red = (s_ch > 120) & (r_ch.astype(np.int16) - np.maximum(g_ch, b_ch).astype(np.int16) > 55)
            protected = cv2.bitwise_and(non_red_ink, np.where(pure_vivid_red, 0, 255).astype(np.uint8))
            removal_mask = cv2.bitwise_and(expanded_red, cv2.bitwise_not(protected))
            uncertain_mask = cv2.bitwise_and(filtered_red_mask, dilated_ink)
        else:
            protected = np.zeros_like(non_red_ink)
            removal_mask = expanded_red
            uncertain_mask = np.zeros_like(non_red_ink)

        # 6. Reconstruct background via inpainting
        cleaned_bgr = self._reconstruct_background(bgr, removal_mask, cfg.inpaint_radius_px)

        # Collect bounding boxes of uncertain overlap regions for manual review UI
        uncertain_regions: list[tuple[int, int, int, int]] = []
        if np.any(uncertain_mask):
            u_dilated = cv2.dilate(uncertain_mask, np.ones((9, 9), np.uint8))
            u_cnts, _ = cv2.findContours(u_dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in u_cnts:
                ux, uy, uw, uh = cv2.boundingRect(cnt)
                if uw * uh >= 8:
                    uncertain_regions.append((int(ux), int(uy), int(uw), int(uh)))

        removed_px = int(np.count_nonzero(removal_mask))
        logger.info(
            "Red ink removal complete: components=%d, removed_px=%d, uncertain_regions=%d",
            len(components),
            removed_px,
            len(uncertain_regions),
        )

        return RedInkRemovalResult(
            original_bgr=bgr,
            cleaned_bgr=cleaned_bgr,
            red_mask=filtered_red_mask,
            removal_mask=removal_mask,
            protected_ink_mask=protected,
            uncertain_overlap_mask=uncertain_mask,
            uncertain_regions=uncertain_regions,
            components=components,
            removed_pixel_count=removed_px,
            flagged_overlap_count=len(uncertain_regions),
            summary_by_category=summary,
        )

    def _detect_non_red_handwriting(
        self,
        bgr: np.ndarray,
        hsv: np.ndarray,
        lab_a: np.ndarray,
    ) -> np.ndarray:
        """Identify dark black/gray and blue handwriting ink distinct from red."""
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        h_ch, s_ch, v_ch = cv2.split(hsv)
        b_ch, g_ch, r_ch = cv2.split(bgr)

        # Local adaptive dark pixels
        adaptive = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 11
        )
        red_excess = r_ch.astype(np.int16) - np.maximum(g_ch, b_ch).astype(np.int16)
        # Protect both neutral dark ink (lab_a < 138) and very dark achromatic overlap cores (V < 95, low red excess)
        neutral_dark = (adaptive > 0) & (
            ((lab_a < 138) & (v_ch < 170))
            | ((v_ch < 95) & (red_excess < 22))
        )
        # Blue ink: hue around 90..138 and blue > red
        blue_ink = (
            (adaptive > 0)
            & (h_ch >= 88)
            & (h_ch <= 140)
            & (s_ch >= 25)
            & (b_ch.astype(np.int16) >= r_ch.astype(np.int16))
        )
        return np.where(neutral_dark | blue_ink, 255, 0).astype(np.uint8)

    def _classify_component(
        self,
        submask: np.ndarray,
        w: int,
        h: int,
        area: int,
    ) -> Literal["tick", "cross", "signature", "annotation", "red_line", "small_speck"]:
        if area < 20:
            return "small_speck"
        aspect = w / max(1.0, float(h))
        if aspect >= 8.0 and h <= 12:
            return "red_line"
        fill_ratio = area / max(1.0, float(w * h))
        # Diagonal ticks/crosses typically have moderate size and sparse fill
        if 12 <= w <= 180 and 12 <= h <= 180:
            # Check diagonal / corner distribution for tick vs cross
            contours, _ = cv2.findContours(
                np.where(submask, 255, 0).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )
            if contours:
                hull = cv2.convexHull(contours[0])
                hull_area = max(1.0, cv2.contourArea(hull))
                solidity = area / hull_area
                if 0.6 <= aspect <= 1.6 and solidity < 0.35 and fill_ratio < 0.35:
                    return "cross"
                if 0.6 <= aspect <= 2.2 and solidity < 0.45 and area < 2500:
                    return "tick"
        if w > 120 and h > 40 and fill_ratio < 0.28:
            return "signature"
        return "annotation"

    def _reconstruct_background(
        self,
        bgr: np.ndarray,
        removal_mask: np.ndarray,
        inpaint_radius: int,
    ) -> np.ndarray:
        if not np.any(removal_mask):
            return bgr.copy()
        return cv2.inpaint(bgr, removal_mask, inpaintRadius=float(inpaint_radius), flags=cv2.INPAINT_TELEA)


class RedInkEditorSession:
    """Interactive correction state supporting brush, eraser/restore, region selection, and undo."""

    def __init__(self, result: RedInkRemovalResult, inpaint_radius: int = 3) -> None:
        self.original_bgr = result.original_bgr.copy()
        self.auto_cleaned_bgr = result.cleaned_bgr.copy()
        self.current_bgr = result.cleaned_bgr.copy()
        self.removal_mask = result.removal_mask.copy()
        self.uncertain_regions = list(result.uncertain_regions)
        self.inpaint_radius = inpaint_radius
        self._undo_stack: list[tuple[np.ndarray, np.ndarray]] = []
        self._max_undo = 25

    def _push_undo(self) -> None:
        self._undo_stack.append((self.current_bgr.copy(), self.removal_mask.copy()))
        if len(self._undo_stack) > self._max_undo:
            self._undo_stack.pop(0)

    def can_undo(self) -> bool:
        return len(self._undo_stack) > 0

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self.current_bgr, self.removal_mask = self._undo_stack.pop()
        return True

    def reset_to_auto(self) -> None:
        self._push_undo()
        self.current_bgr = self.auto_cleaned_bgr.copy()

    def apply_brush(
        self,
        x: int,
        y: int,
        radius: int,
        mode: Literal["erase_red", "restore_original"],
    ) -> None:
        """Apply circular brush stroke at pixel (x, y) to remove or restore pixels."""
        h, w = self.current_bgr.shape[:2]
        if x < 0 or y < 0 or x >= w or y >= h:
            return
        self._push_undo()
        brush_mask = np.zeros((h, w), dtype=np.uint8)
        cv2.circle(brush_mask, (int(x), int(y)), max(1, int(radius)), 255, thickness=-1)
        self._apply_mask_action(brush_mask, mode)

    def apply_stroke_points(
        self,
        points: list[tuple[int, int]],
        radius: int,
        mode: Literal["erase_red", "restore_original"],
    ) -> None:
        """Apply continuous brush stroke across multiple drag points as a single undo step."""
        if not points:
            return
        h, w = self.current_bgr.shape[:2]
        self._push_undo()
        brush_mask = np.zeros((h, w), dtype=np.uint8)
        r = max(1, int(radius))
        if len(points) == 1:
            cv2.circle(brush_mask, (int(points[0][0]), int(points[0][1])), r, 255, thickness=-1)
        else:
            for p0, p1 in zip(points, points[1:]):
                cv2.line(brush_mask, (int(p0[0]), int(p0[1])), (int(p1[0]), int(p1[1])), 255, thickness=r * 2)
        self._apply_mask_action(brush_mask, mode)

    def apply_region_rect(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
        mode: Literal["erase_red", "restore_original"],
    ) -> None:
        """Apply removal or restoration over a rectangular selection."""
        img_h, img_w = self.current_bgr.shape[:2]
        x0 = max(0, min(img_w - 1, int(x)))
        y0 = max(0, min(img_h - 1, int(y)))
        x1 = max(x0 + 1, min(img_w, int(x + w)))
        y1 = max(y0 + 1, min(img_h, int(y + h)))
        self._push_undo()
        rect_mask = np.zeros((img_h, img_w), dtype=np.uint8)
        rect_mask[y0:y1, x0:x1] = 255
        self._apply_mask_action(rect_mask, mode)

    def _apply_mask_action(
        self,
        mask: np.ndarray,
        mode: Literal["erase_red", "restore_original"],
    ) -> None:
        if mode == "restore_original":
            sel = mask > 0
            self.current_bgr[sel] = self.original_bgr[sel]
            self.removal_mask[sel] = 0
        else:
            # Inpaint locally around ROI for speed and quality
            ys, xs = np.where(mask > 0)
            if ys.size == 0:
                return
            pad = max(12, self.inpaint_radius * 4)
            h, w = self.current_bgr.shape[:2]
            y0 = max(0, int(ys.min()) - pad)
            y1 = min(h, int(ys.max()) + pad + 1)
            x0 = max(0, int(xs.min()) - pad)
            x1 = min(w, int(xs.max()) + pad + 1)
            roi_bgr = self.current_bgr[y0:y1, x0:x1]
            roi_mask = mask[y0:y1, x0:x1]
            repaired = cv2.inpaint(
                roi_bgr, roi_mask, inpaintRadius=float(self.inpaint_radius), flags=cv2.INPAINT_TELEA
            )
            self.current_bgr[y0:y1, x0:x1] = repaired
            self.removal_mask = cv2.bitwise_or(self.removal_mask, mask)


def render_pdf_pages_for_red_ink(
    pdf_path: str | Path,
    *,
    dpi: int = 250,
    max_pages: int = 200,
    max_bytes: int = 50 * 1024 * 1024,
    progress_callback=None,
    cancel_event=None,
) -> list[tuple[np.ndarray, float, float]]:
    """Render each PDF page to BGR image preserving exact page dimensions (pt) and orientation."""
    import pymupdf

    from core.security import validate_existing_file

    path = validate_existing_file(
        pdf_path,
        allowed_extensions={".pdf"},
        max_bytes=max_bytes,
    )
    rendered: list[tuple[np.ndarray, float, float]] = []
    try:
        with pymupdf.open(str(path)) as pdf:
            page_count = len(pdf)
            if page_count <= 0:
                raise RedInkRemovalError(f"PDF '{path.name}' contains 0 pages.")
            if page_count > max_pages:
                raise RedInkRemovalError(
                    f"PDF '{path.name}' has {page_count} pages, exceeding the safety limit ({max_pages} pages)."
                )
            for idx, page in enumerate(pdf):
                if cancel_event is not None and cancel_event.is_set():
                    raise RedInkRemovalError("PDF rendering cancelled by user.")
                if progress_callback:
                    pct = int(round((idx / max(1, page_count)) * 100.0))
                    progress_callback(pct, f"Rendering PDF page {idx + 1}/{page_count}...")
                rect = page.rect
                pix = page.get_pixmap(dpi=dpi, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                if pix.n == 3:
                    bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
                elif pix.n == 1:
                    bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
                else:
                    bgr = cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
                rendered.append((bgr.copy(), float(rect.width), float(rect.height)))
            if progress_callback:
                progress_callback(100, f"Rendered {page_count} PDF page(s).")
    except RedInkRemovalError:
        raise
    except Exception as exc:
        raise RedInkRemovalError(f"Failed rendering PDF '{path.name}': {exc}") from exc
    return rendered


def export_pages_to_pdf(
    pages_with_size: list[tuple[np.ndarray, float, float]],
    output_path: str | Path,
    *,
    jpeg_quality: int = 92,
) -> Path:
    """Export cleaned BGR page images into one multi-page PDF preserving order, size, and orientation."""
    import pymupdf

    from core.security import atomic_write_bytes

    if not pages_with_size:
        raise RedInkRemovalError("No processed pages available to export as PDF.")
    target = Path(output_path)
    if target.suffix.lower() != ".pdf":
        target = target.with_suffix(".pdf")

    q = max(50, min(100, int(jpeg_quality)))
    out_pdf = pymupdf.open()
    try:
        for bgr, w_pt, h_pt in pages_with_size:
            ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
            if not ok:
                raise RedInkRemovalError("Failed encoding processed page image for PDF export.")
            page = out_pdf.new_page(width=max(1.0, float(w_pt)), height=max(1.0, float(h_pt)))
            page.insert_image(page.rect, stream=buf.tobytes())
        pdf_bytes = out_pdf.tobytes(deflate=True)
    finally:
        out_pdf.close()

    return atomic_write_bytes(target, pdf_bytes)


def export_pages_to_jpegs(
    pages_bgr: list[np.ndarray],
    output_dir: str | Path,
    *,
    stem: str,
    jpeg_quality: int = 92,
) -> list[Path]:
    """Export cleaned BGR page images as individual numbered JPEG files in exact order."""
    from core.security import atomic_write_bytes, sanitize_filename

    if not pages_bgr:
        raise RedInkRemovalError("No processed pages available to export as JPEG.")
    out_d = Path(output_dir)
    out_d.mkdir(parents=True, exist_ok=True)
    clean_stem = sanitize_filename(stem or "cleaned_document")
    q = max(50, min(100, int(jpeg_quality)))
    saved: list[Path] = []
    for idx, bgr in enumerate(pages_bgr, start=1):
        ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
        if not ok:
            raise RedInkRemovalError(f"Failed encoding page {idx} as JPEG.")
        dest = out_d / f"{clean_stem}_page_{idx:03d}.jpg"
        saved.append(atomic_write_bytes(dest, buf.tobytes()))
    return saved
