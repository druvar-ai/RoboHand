"""Handwriting-specific OCR pipeline powered by Microsoft TrOCR (with offline cache & CPU/GPU support).

Includes:
- Page preprocessing for scanned handwritten documents (90-degree orientation check, deskew,
  uneven-lighting flattening, gentle denoising, faint-ink contrast enhancement preserving strokes).
- Ruled-line suppression for segmentation masks so notebook lines do not merge adjacent text rows.
- Projection-based text-line detection/segmentation with tall-band splitting and diacritic merging.
- Thread-safe lazy-loaded TrOCR inference with offline-first model cache detection, batching,
  GPU acceleration (with CPU fallback), token-probability confidence scoring, progress reporting,
  and cooperative cancellation.
"""

from __future__ import annotations

import importlib.util
import logging
import math
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

import cv2
import numpy as np
from PIL import Image

from core.exceptions import DocumentProcessingError, OCRUnavailableError

logger = logging.getLogger(__name__)

DEFAULT_HANDWRITING_OCR_MODEL = "microsoft/trocr-base-handwritten"
REVIEW_CONFIDENCE_THRESHOLD = 0.65

PreprocessVariant = Literal["natural_color", "gentle_contrast", "adaptive_gray"]

SUPPORTED_OCR_MODELS: dict[str, dict[str, str]] = {
    "microsoft/trocr-base-handwritten": {
        "label": "TrOCR Base Handwritten (recommended offline, ~1.3 GB)",
        "size": "~1.33 GB",
        "license": "MIT",
    },
    "microsoft/trocr-large-handwritten": {
        "label": "TrOCR Large Handwritten (higher capacity, ~2.2 GB download)",
        "size": "~2.2 GB",
        "license": "MIT",
    },
}


@dataclass(frozen=True)
class SegmentationConfig:
    """Adjustable handwriting-line segmentation parameters."""

    use_cc_layout: bool = True
    tight_crop_ink: bool = True
    min_ink_px: int = 25
    pad_x_ratio: float = 0.14
    pad_y_ratio: float = 0.14
    model_border_px: int = 8
    merge_gap_ratio: float = 0.65
    split_tall_lines: bool = True


@dataclass(frozen=True)
class DecodingConfig:
    """TrOCR autoregressive decoding configuration."""

    num_beams: int = 1
    max_new_tokens: int = 128
    batch_size: int | None = None

ProgressCallback = Callable[[int, str], None]

_MATH_REVIEW_CHARS = set("=+-*/^_{}[]\\<>~|")
_MODEL_LOCK = threading.Lock()
_LOADED_RECOGNIZERS: dict[tuple[str, str | None], tuple[Any, Any, Any, Any]] = {}


class OCRCancelledError(DocumentProcessingError):
    """Raised when a user cancels an in-progress OCR or model setup operation."""


class HandwritingOCRModelUnavailableError(OCRUnavailableError):
    """Raised when TrOCR dependencies or locally cached model weights are unavailable."""


@dataclass(frozen=True)
class HandwritingOCRStatus:
    """Dependency, device, and local offline cache readiness report for TrOCR."""

    dependencies_installed: bool
    missing_dependencies: list[str]
    model_id: str
    model_cached_locally: bool
    cache_dir: str | None
    device: str
    device_name: str
    ready_offline: bool
    message: str


@dataclass(frozen=True)
class PreprocessedPage:
    """Result of preprocessing a scanned handwritten page image."""

    enhanced_gray: np.ndarray
    enhanced_bgr: np.ndarray
    seg_mask: np.ndarray
    skew_angle_deg: float
    rotation_applied_deg: int
    has_ink: bool
    variant: PreprocessVariant = "natural_color"


@dataclass(frozen=True)
class HandwrittenLineCrop:
    """Single detected text line ready for handwriting OCR."""

    line_index: int
    bbox_px: tuple[int, int, int, int]  # (x0, y0, x1, y1)
    image_rgb: Image.Image
    paragraph_break_before: bool = False
    raw_crop_rgb: Image.Image | None = None


@dataclass(frozen=True)
class RecognizedLineResult:
    """OCR prediction and confidence metadata for a single handwritten text line."""

    line_index: int
    text: str
    confidence: float
    bbox_px: tuple[int, int, int, int]
    paragraph_break_before: bool = False
    needs_review: bool = False
    review_reason: str | None = None
    raw_model_text: str = ""

    def to_metadata_dict(self) -> dict[str, Any]:
        return {
            "line_index": self.line_index,
            "text": self.text,
            "raw_model_text": self.raw_model_text or self.text,
            "confidence": round(float(self.confidence), 4),
            "bbox_px": list(self.bbox_px),
            "needs_review": bool(self.needs_review),
            "review_reason": self.review_reason,
        }


@dataclass
class PageOCRResult:
    """Complete OCR output for one scanned handwritten page."""

    text: str
    paragraphs: list[str] = field(default_factory=list)
    lines: list[RecognizedLineResult] = field(default_factory=list)
    average_confidence: float | None = None
    requires_manual_review: bool = False
    warnings: list[str] = field(default_factory=list)
    skew_angle_deg: float = 0.0
    rotation_applied_deg: int = 0
    is_blank: bool = False


def _detect_device() -> tuple[str, str]:
    try:
        import torch

        if torch.cuda.is_available():
            try:
                name = str(torch.cuda.get_device_name(0))
            except Exception:
                name = "CUDA GPU"
            return "cuda", name
    except Exception:
        pass
    return "cpu", "CPU"


def _missing_ocr_dependencies() -> list[str]:
    required = ("torch", "transformers", "huggingface_hub", "PIL", "cv2", "numpy")
    return [pkg for pkg in required if importlib.util.find_spec(pkg) is None]


def is_model_cached_locally(
    model_id: str = DEFAULT_HANDWRITING_OCR_MODEL,
    cache_dir: str | Path | None = None,
) -> bool:
    """Check whether required TrOCR weights & config files already exist in local cache without network."""
    if importlib.util.find_spec("huggingface_hub") is None:
        return False
    try:
        from huggingface_hub import snapshot_download

        kwargs: dict[str, Any] = {"local_files_only": True}
        if cache_dir:
            kwargs["cache_dir"] = str(cache_dir)
        snap = Path(snapshot_download(model_id, **kwargs))
        has_weights = (snap / "model.safetensors").exists() or (snap / "pytorch_model.bin").exists()
        has_cfg = (snap / "config.json").exists() and (snap / "preprocessor_config.json").exists()
        return has_weights and has_cfg
    except Exception:
        return False


def check_handwriting_ocr_status(
    model_id: str = DEFAULT_HANDWRITING_OCR_MODEL,
    cache_dir: str | Path | None = None,
) -> HandwritingOCRStatus:
    """Return dependency, GPU/CPU device, and local offline cache status without downloading."""
    missing = _missing_ocr_dependencies()
    device, dev_name = _detect_device()
    cache_str = str(Path(cache_dir).resolve()) if cache_dir else None

    if missing:
        msg = (
            f"Missing handwriting OCR package(s): {', '.join(missing)}. "
            "Install with: uv pip install transformers huggingface_hub safetensors"
        )
        return HandwritingOCRStatus(
            dependencies_installed=False,
            missing_dependencies=missing,
            model_id=model_id,
            model_cached_locally=False,
            cache_dir=cache_str,
            device=device,
            device_name=dev_name,
            ready_offline=False,
            message=msg,
        )

    cached = is_model_cached_locally(model_id, cache_dir=cache_dir)
    if not cached and cache_dir:
        cached = is_model_cached_locally(model_id, cache_dir=None)
    if cached:
        msg = f"TrOCR Handwriting OCR READY OFFLINE ({model_id} on {dev_name})"
    else:
        msg = (
            f"TrOCR dependencies OK ({dev_name}), but model '{model_id}' is not cached locally yet. "
            "Click 'Setup / Cache OCR Model' (or import online once) to cache for offline use."
        )
    return HandwritingOCRStatus(
        dependencies_installed=True,
        missing_dependencies=[],
        model_id=model_id,
        model_cached_locally=cached,
        cache_dir=cache_str,
        device=device,
        device_name=dev_name,
        ready_offline=cached,
        message=msg,
    )


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise OCRCancelledError("Handwriting OCR cancelled by user.")


def _rotate_image_90(img: np.ndarray, k: int) -> np.ndarray:
    k_mod = k % 4
    if k_mod == 1:
        return cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    if k_mod == 2:
        return cv2.rotate(img, cv2.ROTATE_180)
    if k_mod == 3:
        return cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return img


def _projection_variance(mask: np.ndarray) -> float:
    proj = np.sum(mask > 0, axis=1).astype(np.float64)
    if proj.size == 0 or np.sum(proj) < 1.0:
        return 0.0
    proj /= float(np.sum(proj))
    return float(np.var(proj))


def _rotate_with_bg(img: np.ndarray, angle_deg: float, bg_value: int | tuple[int, int, int]) -> np.ndarray:
    h, w = img.shape[:2]
    center = (w * 0.5, h * 0.5)
    mat = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
    cos_a = abs(mat[0, 0])
    sin_a = abs(mat[0, 1])
    new_w = int(round(h * sin_a + w * cos_a))
    new_h = int(round(h * cos_a + w * sin_a))
    mat[0, 2] += (new_w * 0.5) - center[0]
    mat[1, 2] += (new_h * 0.5) - center[1]
    return cv2.warpAffine(
        img,
        mat,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=bg_value,
    )


def _estimate_skew_angle(seg_mask: np.ndarray) -> float:
    """Estimate small page skew angle in [-15, 15] deg using projection-profile variance."""
    h, w = seg_mask.shape[:2]
    if h < 40 or w < 40 or cv2.countNonZero(seg_mask) < 120:
        return 0.0

    # Downsample aggressively for fast, robust skew estimation
    target_w = min(900, w)
    scale = target_w / float(w)
    small = (
        cv2.resize(seg_mask, (target_w, max(20, int(h * scale))), interpolation=cv2.INTER_AREA)
        if scale < 1.0
        else seg_mask
    )
    _, small_bin = cv2.threshold(small, 32, 255, cv2.THRESH_BINARY)

    def _score(angle: float) -> float:
        rot = _rotate_with_bg(small_bin, angle, 0)
        return _projection_variance(rot)

    # Coarse scan (-15..+15 deg step 1.0)
    base_score = _score(0.0)
    best_angle = 0.0
    best_score = base_score
    for angle in np.arange(-15.0, 15.01, 1.0):
        a = float(angle)
        if abs(a) < 1e-6:
            continue
        sc = _score(a)
        if sc > best_score:
            best_score = sc
            best_angle = a

    # Fine scan (best +- 1.25 deg step 0.25)
    for angle in np.arange(best_angle - 1.25, best_angle + 1.26, 0.25):
        a = float(angle)
        if a < -15.0 or a > 15.0:
            continue
        sc = _score(a)
        if sc > best_score:
            best_score = sc
            best_angle = a

    # Require meaningful variance improvement before rotating so flat pages stay exact
    if abs(best_angle) < 0.4 or best_score <= base_score * 1.03:
        return 0.0
    return round(best_angle, 2)


def _suppress_ruled_lines(binary_inv: np.ndarray) -> np.ndarray:
    """Remove long horizontal ruled notebook lines from the segmentation mask only."""
    h, w = binary_inv.shape[:2]
    if w < 100:
        return binary_inv
    k_w = max(40, w // 12)
    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k_w, 1))
    detected_lines = cv2.morphologyEx(binary_inv, cv2.MORPH_OPEN, h_kernel, iterations=1)
    # Dilate slightly vertically so faint anti-aliased fringe of ruled lines is also cleared in mask
    v_dil = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 3))
    detected_lines = cv2.dilate(detected_lines, v_dil, iterations=1)
    cleaned = cv2.subtract(binary_inv, detected_lines)
    # Remove isolated 1-2 px speckles from mask
    open_k = cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2))
    return cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, open_k, iterations=1)


def _build_enhanced_grayscale(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Flatten uneven lighting, denoise gently, boost faint ink, and build binary ink mask."""
    h, w = gray.shape[:2]
    # Illumination background estimate via large blur (robust to shadows and phone photos)
    bg_sigma = max(18.0, min(55.0, min(h, w) * 0.045))
    bg = cv2.GaussianBlur(gray, (0, 0), sigmaX=bg_sigma, sigmaY=bg_sigma)
    bg = np.clip(bg, 15, 255)
    flattened = cv2.divide(gray, bg, scale=255)

    # Light denoising preserves thin strokes, punctuation dots, and faint handwriting
    denoised = cv2.fastNlMeansDenoising(flattened, None, h=6, templateWindowSize=7, searchWindowSize=15)

    # Mild CLAHE contrast boost keeping smooth grayscale antialiasing for TrOCR's ViT encoder
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    enhanced = clahe.apply(denoised)
    # Push bright background paper near pure white without clipping delicate ink tails
    enhanced = np.where(enhanced > 232, 255, enhanced).astype(np.uint8)

    # Adaptive binary mask (ink=255, paper=0) used only for skew + line segmentation
    block = max(21, (min(h, w) // 35) | 1)
    mask = cv2.adaptiveThreshold(
        denoised,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        blockSize=min(block, 61),
        C=11,
    )
    # Ignore narrow scanner border shadows
    border = max(2, min(12, min(h, w) // 120))
    mask[:border, :] = 0
    mask[-border:, :] = 0
    mask[:, :border] = 0
    mask[:, -border:] = 0

    seg_mask = _suppress_ruled_lines(mask)
    return enhanced, seg_mask


def _apply_preprocess_variant(
    bgr: np.ndarray,
    gray: np.ndarray,
    variant: PreprocessVariant,
) -> tuple[np.ndarray, np.ndarray]:
    """Produce (model_bgr, model_gray) without destroying thin or colored strokes.

    Empirically verified on microsoft/trocr-base-handwritten:
    - ``natural_color`` preserves RGB ink & anti-aliasing (no blur/CLAHE/white-clip).
    - ``gentle_contrast`` applies mild illumination normalization in RGB.
    - ``adaptive_gray`` is the legacy grayscale CLAHE path for comparison/faint scans.
    """
    if variant == "natural_color":
        return bgr.copy(), gray.copy()

    h, w = bgr.shape[:2]
    sigma = max(20.0, min(55.0, min(h, w) * 0.045))
    if variant == "gentle_contrast":
        bg = cv2.GaussianBlur(bgr, (0, 0), sigmaX=sigma, sigmaY=sigma)
        bg = np.clip(bg, 20, 255).astype(np.float32)
        norm_bgr = np.clip((bgr.astype(np.float32) / bg) * 248.0, 0, 255).astype(np.uint8)
        return norm_bgr, cv2.cvtColor(norm_bgr, cv2.COLOR_BGR2GRAY)

    # adaptive_gray (legacy fallback)
    bg_g = cv2.GaussianBlur(gray, (0, 0), sigmaX=sigma, sigmaY=sigma)
    bg_g = np.clip(bg_g, 15, 255)
    flattened = cv2.divide(gray, bg_g, scale=255)
    denoised = cv2.fastNlMeansDenoising(flattened, None, h=6, templateWindowSize=7, searchWindowSize=15)
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    enhanced = clahe.apply(denoised)
    enhanced = np.where(enhanced > 232, 255, enhanced).astype(np.uint8)
    return cv2.cvtColor(enhanced, cv2.COLOR_GRAY2BGR), enhanced


def _build_segmentation_mask(gray: np.ndarray) -> np.ndarray:
    """Build binary ink mask (ink=255, paper=0) used ONLY for skew and line segmentation."""
    h, w = gray.shape[:2]
    bg_sigma = max(18.0, min(55.0, min(h, w) * 0.045))
    bg = cv2.GaussianBlur(gray, (0, 0), sigmaX=bg_sigma, sigmaY=bg_sigma)
    bg = np.clip(bg, 15, 255)
    flattened = cv2.divide(gray, bg, scale=255)
    block = max(21, (min(h, w) // 35) | 1)
    mask = cv2.adaptiveThreshold(
        flattened,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        blockSize=min(block, 61),
        C=11,
    )
    border = max(2, min(12, min(h, w) // 120))
    mask[:border, :] = 0
    mask[-border:, :] = 0
    mask[:, :border] = 0
    mask[:, -border:] = 0
    return _suppress_ruled_lines(mask)


def preprocess_handwritten_page(
    img_bgr: np.ndarray,
    *,
    variant: PreprocessVariant = "natural_color",
    skip_orientation_deskew: bool = False,
    cancel_event: threading.Event | None = None,
) -> PreprocessedPage:
    """Preprocess a scanned handwritten page while preserving ink color and thin strokes."""
    _check_cancel(cancel_event)
    if img_bgr is None or img_bgr.size == 0:
        raise DocumentProcessingError("Cannot preprocess empty page image.")

    color_bgr = img_bgr.copy() if img_bgr.ndim == 3 else cv2.cvtColor(img_bgr, cv2.COLOR_GRAY2BGR)
    gray = cv2.cvtColor(color_bgr, cv2.COLOR_BGR2GRAY)
    seg_mask = _build_segmentation_mask(gray)
    model_bgr, model_gray = _apply_preprocess_variant(color_bgr, gray, variant)
    _check_cancel(cancel_event)

    ink_px = int(cv2.countNonZero(seg_mask))
    total_px = max(1, seg_mask.shape[0] * seg_mask.shape[1])
    if ink_px < max(60, int(total_px * 0.00015)):
        return PreprocessedPage(
            enhanced_gray=model_gray,
            enhanced_bgr=model_bgr,
            seg_mask=seg_mask,
            skew_angle_deg=0.0,
            rotation_applied_deg=0,
            has_ink=False,
            variant=variant,
        )

    rotation_applied = 0
    skew_deg = 0.0
    if not skip_orientation_deskew:
        h_var = _projection_variance(seg_mask)
        v_var = _projection_variance(cv2.rotate(seg_mask, cv2.ROTATE_90_CLOCKWISE))
        if v_var > max(h_var * 2.2, 1e-6):
            model_gray = _rotate_image_90(model_gray, 1)
            model_bgr = _rotate_image_90(model_bgr, 1)
            seg_mask = _rotate_image_90(seg_mask, 1)
            rotation_applied = 90
        _check_cancel(cancel_event)

        skew_deg = _estimate_skew_angle(seg_mask)
        if abs(skew_deg) >= 0.4:
            orig_h, orig_w = seg_mask.shape[:2]
            valid_mask = np.full((orig_h, orig_w), 255, dtype=np.uint8)
            border = max(8, min(28, min(orig_h, orig_w) // 80))
            valid_mask[:border, :] = 0
            valid_mask[-border:, :] = 0
            valid_mask[:, :border] = 0
            valid_mask[:, -border:] = 0

            model_gray = _rotate_with_bg(model_gray, skew_deg, 255)
            model_bgr = _rotate_with_bg(model_bgr, skew_deg, (255, 255, 255))
            seg_mask = _rotate_with_bg(seg_mask, skew_deg, 0)
            valid_rot = _rotate_with_bg(valid_mask, skew_deg, 0)
            _, seg_mask = cv2.threshold(seg_mask, 32, 255, cv2.THRESH_BINARY)
            _, valid_rot = cv2.threshold(valid_rot, 200, 255, cv2.THRESH_BINARY)
            seg_mask = cv2.bitwise_and(seg_mask, valid_rot)
            seg_mask = _suppress_ruled_lines(seg_mask)

    return PreprocessedPage(
        enhanced_gray=model_gray,
        enhanced_bgr=model_bgr,
        seg_mask=seg_mask,
        skew_angle_deg=skew_deg,
        rotation_applied_deg=rotation_applied,
        has_ink=bool(cv2.countNonZero(seg_mask) >= 60),
        variant=variant,
    )


def _find_bands_from_profile(
    profile: np.ndarray,
    *,
    min_gap: int = 3,
    min_band_height: int = 8,
    threshold_ratio: float = 0.04,
) -> list[tuple[int, int]]:
    if profile.size == 0 or float(np.max(profile)) <= 0.0:
        return []
    thresh = max(1.0, float(np.max(profile)) * threshold_ratio)
    active = profile >= thresh
    raw: list[tuple[int, int]] = []
    start: int | None = None
    for y, flag in enumerate(active):
        if flag and start is None:
            start = y
        elif not flag and start is not None:
            raw.append((start, y))
            start = None
    if start is not None:
        raw.append((start, len(active)))

    # Merge bands separated by tiny gaps (descender/accent gaps)
    merged: list[tuple[int, int]] = []
    for y0, y1 in raw:
        if merged and (y0 - merged[-1][1]) <= min_gap:
            merged[-1] = (merged[-1][0], y1)
        else:
            merged.append((y0, y1))

    return [(y0, y1) for y0, y1 in merged if (y1 - y0) >= min_band_height]


def _split_tall_band(
    seg_mask: np.ndarray,
    y0: int,
    y1: int,
    median_h: float,
) -> list[tuple[int, int]]:
    """Recursively split merged multi-line bands at deep internal horizontal projection valleys."""
    band_h = y1 - y0
    if band_h <= max(45.0, median_h * 2.15):
        return [(y0, y1)]
    sub = seg_mask[y0:y1, :]
    proj = np.sum(sub > 0, axis=1).astype(np.float64)
    # Smooth slightly so single noisy pixel strokes don't create false valleys
    k = max(5, int(round(band_h * 0.04)) | 1)
    kernel = np.ones(k, dtype=np.float64) / float(k)
    smooth = np.convolve(proj, kernel, mode="same")
    # Search interior region away from top/bottom edges
    margin = max(12, int(round(median_h * 0.45)))
    if 2 * margin >= band_h:
        return [(y0, y1)]
    interior = smooth[margin : band_h - margin]
    if interior.size == 0:
        return [(y0, y1)]
    min_rel = int(np.argmin(interior))
    min_val = float(interior[min_rel])
    peak_val = float(np.max(smooth))
    if peak_val <= 0.0 or min_val > peak_val * 0.35:
        return [(y0, y1)]
    split_y = y0 + margin + min_rel
    if (split_y - y0) < 12 or (y1 - split_y) < 12:
        return [(y0, y1)]
    return _split_tall_band(seg_mask, y0, split_y, median_h) + _split_tall_band(
        seg_mask, split_y, y1, median_h
    )


def _cluster_components_into_lines(mask: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Group connected components into slanted/irregular handwritten lines without merging rows.

    Unlike naive horizontal projection, connected-component vertical-overlap clustering
    preserves ascenders, descenders, punctuation dots, and mildly slanted notebook rows.
    """
    h, w = mask.shape[:2]
    # Mild horizontal dilation bridges intra-word gaps while keeping vertical rows separate
    dil_w = max(5, min(19, w // 90))
    conn_mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_RECT, (dil_w, 1)), iterations=1)
    num_labels, _labels, stats, _centroids = cv2.connectedComponentsWithStats(conn_mask, connectivity=8)

    boxes: list[tuple[int, int, int, int, int]] = []  # (x0, y0, x1, y1, area)
    for lbl in range(1, num_labels):
        x = int(stats[lbl, cv2.CC_STAT_LEFT])
        y = int(stats[lbl, cv2.CC_STAT_TOP])
        bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        area = int(stats[lbl, cv2.CC_STAT_AREA])
        if area < 18 or (bw < 5 and bh < 5):
            continue
        # Skip single ultra-thin horizontal ruled-line fragments before clustering
        if bh <= 10 and (bw / max(1.0, float(bh))) > 14.0:
            continue
        boxes.append((x, y, x + bw, y + bh, area))
    if not boxes:
        return []

    # Sort left-to-right so adjacent words on a slanted line chain smoothly
    boxes.sort(key=lambda b: (b[0], b[1]))
    # Each cluster: [x0, y0, x1, y1, center_y_weighted, total_area]
    clusters: list[list[float]] = []
    for x0, y0, x1, y1, area in boxes:
        bh = float(y1 - y0)
        cy = (y0 + y1) * 0.5
        best_idx = -1
        best_dist = 1e18
        for idx, cl in enumerate(clusters):
            c_y0, c_y1, c_cy = cl[1], cl[3], cl[4]
            c_h = max(8.0, c_y1 - c_y0)
            overlap = min(y1, c_y1) - max(y0, c_y0)
            min_h = max(6.0, min(bh, c_h))
            # Match if vertical overlap >= 28% of smaller box OR centers within 42% of cluster height
            if overlap >= 0.28 * min_h or abs(cy - c_cy) <= 0.42 * max(bh, c_h):
                dist = abs(cy - c_cy)
                if dist < best_dist:
                    best_dist = dist
                    best_idx = idx
        if best_idx >= 0:
            cl = clusters[best_idx]
            new_area = cl[5] + area
            cl[4] = (cl[4] * cl[5] + cy * area) / max(1.0, new_area)
            cl[0] = min(cl[0], float(x0))
            cl[1] = min(cl[1], float(y0))
            cl[2] = max(cl[2], float(x1))
            cl[3] = max(cl[3], float(y1))
            cl[5] = new_area
        else:
            clusters.append([float(x0), float(y0), float(x1), float(y1), cy, float(area)])

    # Sort top-to-bottom by weighted baseline center
    clusters.sort(key=lambda cl: cl[4])
    return [
        (max(0, int(cl[0])), max(0, int(cl[1])), min(w, int(cl[2])), min(h, int(cl[3])))
        for cl in clusters
    ]


def segment_handwritten_lines(
    pre: PreprocessedPage,
    config: SegmentationConfig | None = None,
) -> list[HandwrittenLineCrop]:
    """Detect and crop handwritten text lines sorted top-to-bottom for TrOCR recognition."""
    if not pre.has_ink:
        return []

    cfg = config or SegmentationConfig()
    model_bgr = pre.enhanced_bgr
    mask = pre.seg_mask
    h, w = mask.shape[:2]

    raw_boxes: list[tuple[int, int, int, int]] = []
    if cfg.use_cc_layout:
        raw_boxes = _cluster_components_into_lines(mask)

    if not raw_boxes:
        dil_w = max(9, min(35, w // 70))
        line_mask = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_RECT, (dil_w, 3)), iterations=1)
        raw_proj = np.sum(line_mask > 0, axis=1).astype(np.float64)
        smooth_k = max(3, min(11, (h // 320) | 1))
        proj = np.convolve(raw_proj, np.ones(smooth_k) / float(smooth_k), mode="same")
        bands = _find_bands_from_profile(
            proj,
            min_gap=max(2, int(round(h * 0.002))),
            min_band_height=max(10, int(round(h * 0.006))),
            threshold_ratio=0.05,
        )
        if not bands:
            nz = cv2.findNonZero(mask)
            if nz is None:
                return []
            x, y, bw, bh = cv2.boundingRect(nz)
            if bw < 10 or bh < 8:
                return []
            bands = [(y, y + bh)]
        raw_boxes = [(0, y0, w, y1) for y0, y1 in bands]

    heights = [b[3] - b[1] for b in raw_boxes]
    median_h = float(np.median(heights)) if heights else 32.0

    # Split any accidentally merged multi-line tall bands
    refined_boxes: list[tuple[int, int, int, int]] = []
    for bx0, y0, bx1, y1 in raw_boxes:
        if cfg.split_tall_lines:
            parts = _split_tall_band(mask[:, bx0:bx1], y0, y1, median_h)
            for py0, py1 in parts:
                refined_boxes.append((bx0, py0, bx1, py1))
        else:
            refined_boxes.append((bx0, y0, bx1, y1))

    # Re-estimate median line height and merge tiny orphan accent/dot slivers
    if len(refined_boxes) > 1:
        heights2 = [b[3] - b[1] for b in refined_boxes if (b[3] - b[1]) >= 12]
        med2 = float(np.median(heights2)) if heights2 else median_h
        merged_boxes: list[tuple[int, int, int, int]] = []
        for bx0, y0, bx1, y1 in refined_boxes:
            bh = y1 - y0
            if (
                bh < med2 * 0.35
                and merged_boxes
                and (y0 - merged_boxes[-1][3]) <= med2 * cfg.merge_gap_ratio
            ):
                px0, py0, px1, py1 = merged_boxes[-1]
                merged_boxes[-1] = (min(px0, bx0), min(py0, y0), max(px1, bx1), max(py1, y1))
            else:
                merged_boxes.append((bx0, y0, bx1, y1))
        refined_boxes = merged_boxes
        median_h = med2

    # Gather valid raw line candidates so tiny stray specks / ruled-line slivers
    # cannot be sent alone to TrOCR (which hallucinates text on empty slivers).
    candidates: list[tuple[int, int, int, int, int]] = []  # (x0, y0, x1, y1, ink_count)
    for bx0, y0, bx1, y1 in refined_boxes:
        band_mask = mask[y0:y1, bx0:bx1]
        ink_count = int(cv2.countNonZero(band_mask))
        if ink_count < cfg.min_ink_px:
            continue
        nz = cv2.findNonZero(band_mask)
        if nz is None:
            continue
        rx, ry, bw, bh = cv2.boundingRect(nz)
        x0_raw = bx0 + rx
        x1_raw = bx0 + rx + bw
        y0_raw = y0 + ry
        y1_raw = y0 + ry + bh
        if bw < 12 or bh < 8:
            continue
        # Filter residual ultra-thin straight ruled-line fragments
        if bh <= 20 and (bw / max(1.0, float(bh))) > 12.0:
            col_sums = np.sum(mask[y0_raw:y1_raw, x0_raw:x1_raw] > 0, axis=0)
            col_fill = float(np.count_nonzero(col_sums > 0)) / max(1.0, float(bw))
            if col_fill > 0.70:
                continue
        candidates.append((x0_raw, y0_raw, x1_raw, y1_raw, ink_count))

    if len(candidates) > 1:
        max_ink = max(c[4] for c in candidates)
        cand_heights = [c[3] - c[1] for c in candidates]
        ref_h = float(np.percentile(cand_heights, 75))
        filtered: list[tuple[int, int, int, int, int]] = []
        for c in candidates:
            bw = c[2] - c[0]
            bh = max(1, c[3] - c[1])
            aspect = bw / float(bh)
            is_thin_ruling_residual = bh <= 30 and aspect > 22.0 and c[4] < max_ink * 0.15
            is_tiny_low_ink_sliver = (
                max_ink >= 500
                and c[4] < max(120, int(max_ink * 0.10))
                and bh < ref_h * 0.65
            )
            if not is_thin_ruling_residual and not is_tiny_low_ink_sliver:
                filtered.append(c)
        if filtered:
            candidates = filtered

    crops: list[HandwrittenLineCrop] = []
    prev_y1: int | None = None
    for x0_raw, y0_raw, x1_raw, y1_raw, _ink_count in candidates:
        bh = y1_raw - y0_raw

        # Tight ink-anchored padding prevents TrOCR right-margin hallucinations
        pad_x = max(6, int(round(bh * cfg.pad_x_ratio)))
        pad_y = max(5, int(round(bh * cfg.pad_y_ratio)))
        cx0 = max(0, x0_raw - pad_x)
        cx1 = min(w, x1_raw + pad_x)
        cy0 = max(0, y0_raw - pad_y)
        cy1 = min(h, y1_raw + pad_y)

        raw_crop_bgr = model_bgr[cy0:cy1, cx0:cx1]
        raw_crop_rgb = Image.fromarray(cv2.cvtColor(raw_crop_bgr, cv2.COLOR_BGR2RGB))

        if cfg.tight_crop_ink:
            b = max(2, int(cfg.model_border_px))
            crop_padded = cv2.copyMakeBorder(
                raw_crop_bgr, b, b, b + 2, b + 2, borderType=cv2.BORDER_CONSTANT, value=(255, 255, 255)
            )
            model_rgb = Image.fromarray(cv2.cvtColor(crop_padded, cv2.COLOR_BGR2RGB))
        else:
            crop_padded = cv2.copyMakeBorder(
                raw_crop_bgr, 10, 10, 16, 16, borderType=cv2.BORDER_CONSTANT, value=(255, 255, 255)
            )
            model_rgb = Image.fromarray(cv2.cvtColor(crop_padded, cv2.COLOR_BGR2RGB))

        para_break = False
        if prev_y1 is not None:
            gap = y0_raw - prev_y1
            if gap > max(20.0, median_h * 1.35):
                para_break = True
        prev_y1 = y1_raw

        crops.append(
            HandwrittenLineCrop(
                line_index=len(crops),
                bbox_px=(cx0, cy0, cx1, cy1),
                image_rgb=model_rgb,
                paragraph_break_before=para_break,
                raw_crop_rgb=raw_crop_rgb,
            )
        )

    return crops


def _needs_line_review(text: str, confidence: float) -> tuple[bool, str | None]:
    stripped = text.strip()
    if not stripped:
        return True, "No text recognized from non-empty handwritten ink region."
    if confidence < REVIEW_CONFIDENCE_THRESHOLD:
        return True, f"Low handwriting OCR confidence ({confidence:.0%})."
    math_hits = sum(1 for ch in stripped if ch in _MATH_REVIEW_CHARS)
    if math_hits >= 2:
        return True, "Contains mathematical notation/operators; verify formatting manually."
    return False, None


class TrOCRHandwritingRecognizer:
    """Lazy-cached Microsoft TrOCR handwriting recognizer with offline-first loading & GPU/CPU fallback."""

    def __init__(
        self,
        model_id: str = DEFAULT_HANDWRITING_OCR_MODEL,
        *,
        cache_dir: str | Path | None = None,
        allow_download: bool = True,
        batch_size: int | None = None,
    ) -> None:
        self.model_id = model_id
        self.cache_dir = str(Path(cache_dir).resolve()) if cache_dir else None
        self.allow_download = allow_download
        self._explicit_batch_size = batch_size

    def status(self) -> HandwritingOCRStatus:
        return check_handwriting_ocr_status(self.model_id, cache_dir=self.cache_dir)

    def ensure_loaded(
        self,
        *,
        progress_callback: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[Any, Any, Any, Any]:
        _check_cancel(cancel_event)
        key = (self.model_id, self.cache_dir)
        with _MODEL_LOCK:
            if key in _LOADED_RECOGNIZERS:
                return _LOADED_RECOGNIZERS[key]

            missing = _missing_ocr_dependencies()
            if missing:
                raise HandwritingOCRModelUnavailableError(
                    f"Handwriting OCR requires missing package(s): {', '.join(missing)}. "
                    "Install with: uv pip install transformers huggingface_hub safetensors"
                )

            import torch
            from transformers import TrOCRProcessor, VisionEncoderDecoderModel

            device_str, dev_name = _detect_device()
            device = torch.device(device_str)
            dtype = torch.float16 if device_str == "cuda" else torch.float32

            # Try offline cache first (custom cache_dir, then default HF hub cache)
            candidates: list[dict[str, Any]] = []
            if self.cache_dir:
                candidates.append({"cache_dir": self.cache_dir, "local_files_only": True})
            candidates.append({"local_files_only": True})

            loaded_pair: tuple[Any, Any] | None = None
            for kw in candidates:
                _check_cancel(cancel_event)
                try:
                    if progress_callback:
                        progress_callback(5, f"Loading cached TrOCR model ({self.model_id}) on {dev_name}...")
                    proc = TrOCRProcessor.from_pretrained(self.model_id, **kw)
                    mdl = VisionEncoderDecoderModel.from_pretrained(
                        self.model_id,
                        use_safetensors=True,
                        **kw,
                    )
                    loaded_pair = (proc, mdl)
                    break
                except Exception:
                    continue

            if loaded_pair is None:
                if not self.allow_download:
                    raise HandwritingOCRModelUnavailableError(
                        f"Handwriting OCR model '{self.model_id}' is not cached locally for offline use. "
                        "Click 'Setup / Cache OCR Model' while online once to download and cache it locally."
                    )
                _check_cancel(cancel_event)
                if progress_callback:
                    progress_callback(
                        5,
                        f"Downloading '{self.model_id}' (~1.3 GB one-time setup) for offline caching...",
                    )
                dl_kw: dict[str, Any] = {}
                if self.cache_dir:
                    dl_kw["cache_dir"] = self.cache_dir
                try:
                    proc = TrOCRProcessor.from_pretrained(self.model_id, **dl_kw)
                    mdl = VisionEncoderDecoderModel.from_pretrained(
                        self.model_id,
                        use_safetensors=True,
                        **dl_kw,
                    )
                    loaded_pair = (proc, mdl)
                except OCRCancelledError:
                    raise
                except Exception as exc:
                    raise HandwritingOCRModelUnavailableError(
                        f"Failed to download/load handwriting OCR model '{self.model_id}': {exc}. "
                        "Check network access once to cache the model for offline use."
                    ) from exc

            proc, mdl = loaded_pair
            mdl.to(device=device, dtype=dtype)
            mdl.eval()
            bundle = (proc, mdl, device, dtype)
            _LOADED_RECOGNIZERS[key] = bundle
            logger.info("Loaded TrOCR model '%s' on %s (%s)", self.model_id, dev_name, dtype)
            return bundle

    def download_model(
        self,
        *,
        progress_callback: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> HandwritingOCRStatus:
        """Download and cache the TrOCR model locally for offline use."""
        old = self.allow_download
        self.allow_download = True
        try:
            if progress_callback:
                progress_callback(0, f"Checking/downloading TrOCR model '{self.model_id}'...")
            self.ensure_loaded(progress_callback=progress_callback, cancel_event=cancel_event)
            if progress_callback:
                progress_callback(100, f"TrOCR model '{self.model_id}' cached and ready offline.")
            return self.status()
        finally:
            self.allow_download = old

    def recognize_lines(
        self,
        line_crops: Sequence[HandwrittenLineCrop],
        *,
        decoding: DecodingConfig | None = None,
        progress_callback: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[RecognizedLineResult]:
        """Run batched TrOCR inference across detected line crops with confidence & cancellation."""
        if not line_crops:
            return []

        proc, mdl, device, dtype = self.ensure_loaded(
            progress_callback=progress_callback,
            cancel_event=cancel_event,
        )
        import torch

        dec = decoding or DecodingConfig()
        batch_size = dec.batch_size or self._explicit_batch_size or (8 if device.type == "cuda" else 4)
        num_beams = max(1, min(6, int(dec.num_beams)))
        max_new_tokens = max(32, min(256, int(dec.max_new_tokens)))
        total = len(line_crops)
        results: list[RecognizedLineResult] = []
        gen_cfg = getattr(mdl, "generation_config", None)
        tok = getattr(proc, "tokenizer", None)

        raw_eos = getattr(gen_cfg, "eos_token_id", None)
        if raw_eos is None:
            raw_eos = getattr(mdl.config, "eos_token_id", None)
        if raw_eos is None and tok is not None:
            raw_eos = getattr(tok, "eos_token_id", None)
        eos_ids = (
            {int(x) for x in raw_eos}
            if isinstance(raw_eos, (list, tuple, set))
            else ({int(raw_eos)} if raw_eos is not None else set())
        )
        pad_id = getattr(gen_cfg, "pad_token_id", None)
        if pad_id is None:
            pad_id = getattr(tok, "pad_token_id", None)
        pad_ids = {int(pad_id)} if pad_id is not None else set()

        for start in range(0, total, batch_size):
            _check_cancel(cancel_event)
            batch = list(line_crops[start : start + batch_size])
            images = [lc.image_rgb for lc in batch]
            inputs = proc(images=images, return_tensors="pt")
            pixel_values = inputs.pixel_values.to(device=device, dtype=dtype)

            gen_kwargs: dict[str, Any] = {
                "max_new_tokens": max_new_tokens,
                "num_beams": num_beams,
                "output_scores": True,
                "return_dict_in_generate": True,
            }
            if num_beams > 1:
                gen_kwargs["early_stopping"] = True

            with torch.inference_mode():
                gen_out = mdl.generate(pixel_values, **gen_kwargs)

            sequences = gen_out.sequences
            scores = gen_out.scores or ()
            decoded = proc.batch_decode(sequences, skip_special_tokens=True)

            # Real sequence confidence using compute_transition_scores (aligns scores & tokens exactly)
            trans_scores = None
            if scores and hasattr(mdl, "compute_transition_scores"):
                try:
                    trans_scores = mdl.compute_transition_scores(
                        sequences, scores, normalize_logits=True
                    )
                except Exception:
                    trans_scores = None

            step_log_probs: list[torch.Tensor] = []
            if trans_scores is None:
                for step_idx, step_logits in enumerate(scores):
                    token_col_idx = step_idx + 1
                    if token_col_idx >= sequences.shape[1]:
                        break
                    log_p = torch.log_softmax(step_logits.float(), dim=-1)
                    chosen = sequences[:, token_col_idx].unsqueeze(-1)
                    step_log_probs.append(log_p.gather(-1, chosen).squeeze(-1))

            for bi, lc in enumerate(batch):
                raw_model_text = str(decoded[bi])
                raw_text = raw_model_text.strip()
                valid_lps: list[float] = []
                n_steps = int(trans_scores.shape[1]) if trans_scores is not None else len(step_log_probs)
                for step_idx in range(n_steps):
                    tok_id = int(sequences[bi, step_idx + 1].item())
                    if tok_id in eos_ids:
                        break
                    if tok_id in pad_ids:
                        continue
                    lp_val = (
                        float(trans_scores[bi, step_idx].item())
                        if trans_scores is not None
                        else float(step_log_probs[step_idx][bi].item())
                    )
                    if math.isfinite(lp_val):
                        valid_lps.append(lp_val)
                if valid_lps:
                    avg_lp = sum(valid_lps) / float(len(valid_lps))
                    conf = max(0.0, min(1.0, math.exp(avg_lp)))
                else:
                    conf = 0.0 if not raw_text else 0.5

                needs_rev, reason = _needs_line_review(raw_text, conf)
                results.append(
                    RecognizedLineResult(
                        line_index=lc.line_index,
                        text=raw_text,
                        confidence=conf,
                        bbox_px=lc.bbox_px,
                        paragraph_break_before=lc.paragraph_break_before,
                        needs_review=needs_rev,
                        review_reason=reason,
                        raw_model_text=raw_model_text,
                    )
                )

            if progress_callback:
                done = min(total, start + len(batch))
                pct = int(round((done / float(total)) * 100.0))
                progress_callback(pct, f"Recognized handwritten line {done}/{total}...")

        return results

    def recognize_page(
        self,
        img_bgr: np.ndarray,
        *,
        variant: PreprocessVariant = "natural_color",
        segmentation: SegmentationConfig | None = None,
        decoding: DecodingConfig | None = None,
        skip_orientation_deskew: bool = False,
        progress_callback: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> PageOCRResult:
        """Preprocess, segment lines, and recognize a full scanned handwritten page."""
        _check_cancel(cancel_event)
        pre = preprocess_handwritten_page(
            img_bgr,
            variant=variant,
            skip_orientation_deskew=skip_orientation_deskew,
            cancel_event=cancel_event,
        )
        if not pre.has_ink:
            return PageOCRResult(
                text="",
                paragraphs=[],
                lines=[],
                average_confidence=None,
                requires_manual_review=False,
                warnings=[],
                skew_angle_deg=0.0,
                rotation_applied_deg=0,
                is_blank=True,
            )

        crops = segment_handwritten_lines(pre, config=segmentation)
        _check_cancel(cancel_event)
        if not crops:
            return PageOCRResult(
                text="",
                paragraphs=[],
                lines=[],
                average_confidence=0.0,
                requires_manual_review=True,
                warnings=["Ink detected on page, but no readable text lines could be segmented; manual review required."],
                skew_angle_deg=pre.skew_angle_deg,
                rotation_applied_deg=pre.rotation_applied_deg,
                is_blank=False,
            )

        recognized = self.recognize_lines(
            crops,
            decoding=decoding,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
        )

        # Group recognized lines into paragraphs preserving line breaks
        paragraphs: list[str] = []
        current_para_lines: list[str] = []
        for lr in recognized:
            if lr.paragraph_break_before and current_para_lines:
                paragraphs.append("\n".join(current_para_lines))
                current_para_lines = []
            if lr.text.strip():
                current_para_lines.append(lr.text.strip())
        if current_para_lines:
            paragraphs.append("\n".join(current_para_lines))

        full_text = "\n\n".join(paragraphs)
        non_empty = [lr for lr in recognized if lr.text.strip()]
        avg_conf = (
            sum(lr.confidence for lr in non_empty) / float(len(non_empty))
            if non_empty
            else 0.0
        )
        warnings: list[str] = []
        if abs(pre.skew_angle_deg) >= 0.4:
            warnings.append(f"Auto-deskewed scanned page by {pre.skew_angle_deg:+.1f} deg.")
        if pre.rotation_applied_deg:
            warnings.append(f"Auto-rotated scanned page by {pre.rotation_applied_deg} deg.")
        low_lines = [lr for lr in recognized if lr.needs_review]
        requires_review = bool(low_lines) or not full_text.strip()
        if low_lines:
            warnings.append(
                f"{len(low_lines)}/{len(recognized)} handwritten line(s) flagged for manual review."
            )

        return PageOCRResult(
            text=full_text,
            paragraphs=paragraphs,
            lines=recognized,
            average_confidence=round(avg_conf, 4),
            requires_manual_review=requires_review,
            warnings=warnings,
            skew_angle_deg=pre.skew_angle_deg,
            rotation_applied_deg=pre.rotation_applied_deg,
            is_blank=False,
        )
