"""Handwriting sample image loading, validation, normalization, and ink segmentation."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from core.exceptions import ImageProcessingError
from core.security import validate_existing_file

logger = logging.getLogger(__name__)

SUPPORTED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".tif"}


class PreprocessingConfig(BaseModel):
    """Configurable parameters for handwriting sample preprocessing."""

    auto_perspective: bool = True
    auto_deskew: bool = True
    normalize_lighting: bool = True
    denoise_strength: float = Field(default=6.0, ge=0.0, le=30.0)
    remove_ruled_lines: bool = True
    max_dimension_px: int = Field(default=3200, ge=400, le=8000)


@dataclass
class PreprocessedSample:
    """Intermediate and final outputs of the sample preprocessing pipeline."""

    original_bgr: np.ndarray
    aligned_bgr: np.ndarray
    normalized_gray: np.ndarray
    ink_mask: np.ndarray  # uint8 binary {0, 255} where 255 = ink foreground
    ruled_lines_mask: np.ndarray
    deskew_angle_deg: float = 0.0
    perspective_corrected: bool = False
    warnings: list[str] = field(default_factory=list)


def load_image_bgr(
    path: str | Path,
    *,
    max_bytes: int = 50 * 1024 * 1024,
    max_pixels: int = 40_000_000,
    max_dimension_px: int = 3200,
) -> np.ndarray:
    """Safely load an image, apply EXIF orientation, validate pixel budget, and return BGR array."""
    valid_path = validate_existing_file(
        path,
        allowed_extensions=SUPPORTED_IMAGE_EXTENSIONS,
        max_bytes=max_bytes,
    )
    try:
        with Image.open(valid_path) as pil_img:
            pil_img = ImageOps.exif_transpose(pil_img)
            w, h = pil_img.size
            if w <= 0 or h <= 0:
                raise ImageProcessingError(f"Invalid image dimensions: {w}x{h}")
            if w * h > max_pixels:
                raise ImageProcessingError(
                    f"Image resolution ({w}x{h} = {w*h} px) exceeds limit ({max_pixels} px)."
                )
            rgb = pil_img.convert("RGB")
            arr = np.array(rgb, dtype=np.uint8)
    except ImageProcessingError:
        raise
    except Exception as exc:
        raise ImageProcessingError(f"Failed to decode image '{valid_path.name}': {exc}") from exc

    bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    h, w = bgr.shape[:2]
    max_dim = max(w, h)
    if max_dim > max_dimension_px:
        scale = max_dimension_px / float(max_dim)
        bgr = cv2.resize(bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    return bgr


def _order_quad_points(pts: np.ndarray) -> np.ndarray:
    rect = np.zeros((4, 2), dtype=np.float32)
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]
    rect[2] = pts[np.argmax(s)]
    diff = np.diff(pts, axis=1)
    rect[1] = pts[np.argmin(diff)]
    rect[3] = pts[np.argmax(diff)]
    return rect


def attempt_perspective_correction(bgr: np.ndarray) -> tuple[np.ndarray, bool]:
    """Warp a photographed paper sheet to top-down if a clear outer paper quadrilateral exists."""
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    blurred = cv2.GaussianBlur(gray, (7, 7), 0)
    edges = cv2.Canny(blurred, 50, 150)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)

    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return bgr, False

    img_area = float(h * w)
    contours = sorted(contours, key=cv2.contourArea, reverse=True)
    for cnt in contours[:5]:
        area = cv2.contourArea(cnt)
        # Only warp if contour looks like an outer sheet occupying 25%..92% of the photo
        if area < 0.25 * img_area or area > 0.92 * img_area:
            continue
        peri = cv2.arcLength(cnt, True)
        approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            pts = _order_quad_points(approx.reshape(4, 2).astype(np.float32))
            width_a = np.linalg.norm(pts[2] - pts[3])
            width_b = np.linalg.norm(pts[1] - pts[0])
            height_a = np.linalg.norm(pts[1] - pts[2])
            height_b = np.linalg.norm(pts[0] - pts[3])
            max_w = int(max(width_a, width_b))
            max_h = int(max(height_a, height_b))
            if max_w < 100 or max_h < 100:
                continue
            dst = np.array(
                [[0, 0], [max_w - 1, 0], [max_w - 1, max_h - 1], [0, max_h - 1]],
                dtype=np.float32,
            )
            matrix = cv2.getPerspectiveTransform(pts, dst)
            warped = cv2.warpPerspective(bgr, matrix, (max_w, max_h))
            return warped, True

    return bgr, False


def estimate_skew_angle(gray: np.ndarray) -> float:
    """Estimate dominant horizontal text line skew angle in degrees within [-20, +20]."""
    inv = 255 - gray
    _, thresh = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # Connect characters horizontally to reveal line angles
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (25, 3))
    dilated = cv2.dilate(thresh, kernel, iterations=1)

    best_angle = 0.0
    best_var = -1.0
    h, w = dilated.shape
    center = (w / 2.0, h / 2.0)

    # Coarse-to-fine projection profile variance maximization
    for angle in np.linspace(-12.0, 12.0, 49):
        rot = cv2.getRotationMatrix2D(center, float(angle), 1.0)
        rotated = cv2.warpAffine(dilated, rot, (w, h), flags=cv2.INTER_NEAREST)
        proj = rotated.sum(axis=1, dtype=np.float64)
        var = float(np.var(proj))
        if var > best_var:
            best_var = var
            best_angle = float(angle)

    for angle in np.linspace(best_angle - 0.8, best_angle + 0.8, 17):
        rot = cv2.getRotationMatrix2D(center, float(angle), 1.0)
        rotated = cv2.warpAffine(dilated, rot, (w, h), flags=cv2.INTER_NEAREST)
        proj = rotated.sum(axis=1, dtype=np.float64)
        var = float(np.var(proj))
        if var > best_var:
            best_var = var
            best_angle = float(angle)

    return round(best_angle, 2)


def rotate_bgr_keep_white(bgr: np.ndarray, angle_deg: float) -> np.ndarray:
    if abs(angle_deg) < 0.25:
        return bgr
    h, w = bgr.shape[:2]
    mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle_deg, 1.0)
    return cv2.warpAffine(
        bgr,
        mat,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(255, 255, 255),
    )


def normalize_lighting_and_background(bgr: np.ndarray) -> np.ndarray:
    """Correct uneven shadows/lighting and return normalized 8-bit grayscale (paper ~255)."""
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr.copy()
    ksize = max(31, (min(gray.shape[:2]) // 18) | 1)
    bg = cv2.GaussianBlur(gray, (ksize, ksize), 0)
    bg = np.maximum(bg, 1)
    normalized = np.clip((gray.astype(np.float32) / bg.astype(np.float32)) * 245.0, 0, 255).astype(
        np.uint8
    )
    return normalized


def detect_and_remove_ruled_lines(ink_mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Detect horizontal notebook ruled lines and remove them while preserving crossing ink."""
    h, w = ink_mask.shape
    horiz_len = max(35, w // 12)
    # Bridge 1px vertical step aliasing from sub-degree deskew before horizontal opening
    bridged = cv2.dilate(ink_mask, np.ones((2, 1), np.uint8), iterations=1)
    horiz_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (horiz_len, 1))
    detected_lines = cv2.morphologyEx(bridged, cv2.MORPH_OPEN, horiz_kernel)
    detected_lines = cv2.bitwise_and(detected_lines, ink_mask)

    # Identify vertical/angled strokes crossing the ruled lines
    vert_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 5))
    vertical_ink = cv2.morphologyEx(ink_mask, cv2.MORPH_OPEN, vert_kernel)
    vertical_dilated = cv2.dilate(vertical_ink, np.ones((3, 3), np.uint8), iterations=1)

    removable = cv2.bitwise_and(detected_lines, cv2.bitwise_not(vertical_dilated))
    cleaned_ink = cv2.bitwise_and(ink_mask, cv2.bitwise_not(removable))
    return cleaned_ink, detected_lines


class SamplePreprocessor:
    """Runs full preprocessing pipeline on a cleaned or raw handwriting sample image."""

    def preprocess(
        self,
        bgr: np.ndarray,
        config: PreprocessingConfig | None = None,
    ) -> PreprocessedSample:
        cfg = config or PreprocessingConfig()
        if bgr is None or bgr.size == 0:
            raise ImageProcessingError("Input image is empty.")

        warnings: list[str] = []
        working = bgr.copy()
        perspective_done = False

        if cfg.auto_perspective:
            working, perspective_done = attempt_perspective_correction(working)

        gray_for_skew = cv2.cvtColor(working, cv2.COLOR_BGR2GRAY) if working.ndim == 3 else working
        skew = 0.0
        if cfg.auto_deskew:
            skew = estimate_skew_angle(gray_for_skew)
            if abs(skew) >= 0.3:
                working = rotate_bgr_keep_white(working, skew)

        if cfg.normalize_lighting:
            norm_gray = normalize_lighting_and_background(working)
        else:
            norm_gray = cv2.cvtColor(working, cv2.COLOR_BGR2GRAY) if working.ndim == 3 else working.copy()

        if cfg.denoise_strength > 0:
            norm_gray = cv2.fastNlMeansDenoising(
                norm_gray,
                None,
                h=float(cfg.denoise_strength),
                templateWindowSize=7,
                searchWindowSize=21,
            )

        # Combine Otsu and adaptive thresholding for crisp ink segmentation
        _, otsu = cv2.threshold(norm_gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        adaptive = cv2.adaptiveThreshold(
            norm_gray,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY_INV,
            25,
            10,
        )
        ink_mask = cv2.bitwise_and(otsu, adaptive)
        # Clean tiny 1px noise
        ink_mask = cv2.morphologyEx(ink_mask, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))

        ruled_mask = np.zeros_like(ink_mask)
        if cfg.remove_ruled_lines:
            ink_mask, ruled_mask = detect_and_remove_ruled_lines(ink_mask)

        ink_ratio = float(np.count_nonzero(ink_mask)) / float(ink_mask.size)
        if ink_ratio < 0.0005:
            warnings.append("Very little handwriting ink detected in sample image.")
        elif ink_ratio > 0.45:
            warnings.append("Unusually high foreground ratio detected; check image lighting or threshold.")

        return PreprocessedSample(
            original_bgr=bgr,
            aligned_bgr=working,
            normalized_gray=norm_gray,
            ink_mask=ink_mask,
            ruled_lines_mask=ruled_mask,
            deskew_angle_deg=skew,
            perspective_corrected=perspective_done,
            warnings=warnings,
        )
