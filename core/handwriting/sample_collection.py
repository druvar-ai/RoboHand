"""Multi-image handwriting sample collection, transformation, quality assessment, and processing."""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Sequence

import cv2
import numpy as np
from pydantic import BaseModel, Field

from core.geometry.strokes import CharacterTemplate
from core.handwriting.cursive import ConnectionPattern
from core.handwriting.features import HandwritingFeatureExtractor, HandwritingFeatures
from core.handwriting.preprocessing import (
    SUPPORTED_IMAGE_EXTENSIONS,
    PreprocessedSample,
    PreprocessingConfig,
    SamplePreprocessor,
    load_image_bgr,
)
from core.handwriting.profile import extract_connection_patterns_from_segments, map_segmented_chars_to_templates
from core.handwriting.segmentation import HandwritingSegmenter, SegmentationResult
from core.security import atomic_write_bytes, sanitize_filename

logger = logging.getLogger(__name__)

MAX_SAMPLES_PER_PROFILE = 7

SampleStatus = Literal["pending", "processed", "low_quality", "excluded", "error"]


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


class HandwritingSampleItem(BaseModel):
    """Metadata and analysis summary for one uploaded handwriting sample image."""

    sample_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    original_path: str
    processed_path: str | None = None
    transcript: str = ""
    rotation_deg: int = Field(default=0, ge=0, le=270)
    crop_rect: tuple[int, int, int, int] | None = None
    include_in_aggregation: bool = True
    status: SampleStatus = "pending"
    quality_score: float = Field(default=0.0, ge=0.0, le=1.0)
    blur_score: float = Field(default=0.0, ge=0.0)
    char_count: int = Field(default=0, ge=0)
    file_sha256: str = ""
    features: HandwritingFeatures | None = None
    warnings: list[str] = Field(default_factory=list)
    error_message: str = ""


@dataclass
class ProcessedSampleOutput:
    """In-memory processing artifacts for one HandwritingSampleItem."""

    item: HandwritingSampleItem
    display_bgr: np.ndarray | None = None
    preprocessed: PreprocessedSample | None = None
    segmentation: SegmentationResult | None = None
    templates: dict[str, list[CharacterTemplate]] = field(default_factory=dict)
    connection_patterns: list[ConnectionPattern] = field(default_factory=list)


class SampleCollection(BaseModel):
    """Validated collection of up to 7 handwriting sample images for one profile."""

    max_samples: int = Field(default=MAX_SAMPLES_PER_PROFILE, ge=1, le=20)
    samples: list[HandwritingSampleItem] = Field(default_factory=list)

    def count_label(self) -> str:
        return f"Handwriting samples: {len(self.samples)} / {self.max_samples}"

    def get(self, sample_id: str) -> HandwritingSampleItem | None:
        return next((s for s in self.samples if s.sample_id == sample_id), None)

    def index_of(self, sample_id: str) -> int:
        for i, s in enumerate(self.samples):
            if s.sample_id == sample_id:
                return i
        return -1

    def add_samples(
        self,
        paths: Sequence[str | Path],
        *,
        allow_duplicates: bool = False,
        max_bytes: int = 50 * 1024 * 1024,
        max_pixels: int = 40_000_000,
    ) -> tuple[list[HandwritingSampleItem], list[str]]:
        """Validate and add candidate sample images up to `max_samples` (default 7).

        Returns (added_items, rejected_messages). Never silently discards files exceeding capacity.
        """
        added: list[HandwritingSampleItem] = []
        rejected: list[str] = []
        existing_hashes = {s.file_sha256 for s in self.samples if s.file_sha256}
        existing_paths = {str(Path(s.original_path).resolve()) for s in self.samples if s.original_path}

        for raw_p in paths:
            p = Path(raw_p)
            if len(self.samples) >= self.max_samples:
                rejected.append(
                    f"'{p.name}' rejected: maximum of {self.max_samples} handwriting samples reached."
                )
                continue

            if not p.exists() or not p.is_file():
                rejected.append(f"'{p.name}' rejected: file not found.")
                continue

            if p.suffix.lower() not in SUPPORTED_IMAGE_EXTENSIONS:
                rejected.append(
                    f"'{p.name}' rejected: unsupported format '{p.suffix}' "
                    f"(supported: JPG, JPEG, PNG, TIFF, BMP)."
                )
                continue

            # Validate actual readability / integrity before admitting
            try:
                _ = load_image_bgr(p, max_bytes=max_bytes, max_pixels=max_pixels)
                digest = _file_sha256(p)
                resolved_str = str(p.resolve())
            except Exception as exc:
                rejected.append(f"'{p.name}' rejected (corrupt or invalid image): {exc}")
                continue

            if not allow_duplicates and (resolved_str in existing_paths or digest in existing_hashes):
                rejected.append(f"'{p.name}' rejected: duplicate image already added to this profile.")
                continue

            item = HandwritingSampleItem(
                original_path=str(p.resolve()),
                file_sha256=digest,
                status="pending",
            )
            self.samples.append(item)
            added.append(item)
            existing_hashes.add(digest)
            existing_paths.add(resolved_str)

        return added, rejected

    def remove_sample(self, sample_id: str) -> bool:
        idx = self.index_of(sample_id)
        if idx < 0:
            return False
        self.samples.pop(idx)
        return True

    def replace_sample(
        self,
        sample_id: str,
        new_path: str | Path,
        *,
        allow_duplicates: bool = False,
        max_bytes: int = 50 * 1024 * 1024,
        max_pixels: int = 40_000_000,
    ) -> tuple[HandwritingSampleItem | None, str | None]:
        """Replace an existing sample slot without exceeding capacity or discarding originals."""
        idx = self.index_of(sample_id)
        if idx < 0:
            return (None, "Sample slot not found.")
        p = Path(new_path)
        try:
            _ = load_image_bgr(p, max_bytes=max_bytes, max_pixels=max_pixels)
            digest = _file_sha256(p)
        except Exception as exc:
            return (None, f"'{p.name}' is invalid or corrupt: {exc}")

        if not allow_duplicates:
            for other in self.samples:
                if other.sample_id != sample_id and other.file_sha256 == digest:
                    return (None, f"'{p.name}' duplicates another sample in this collection.")

        old = self.samples[idx]
        replaced = HandwritingSampleItem(
            sample_id=old.sample_id,
            original_path=str(p.resolve()),
            transcript=old.transcript,
            rotation_deg=0,
            crop_rect=None,
            include_in_aggregation=True,
            status="pending",
            file_sha256=digest,
        )
        self.samples[idx] = replaced
        return (replaced, None)

    def rotate_sample(self, sample_id: str, delta_deg: int = 90) -> int | None:
        item = self.get(sample_id)
        if item is None:
            return None
        item.rotation_deg = (item.rotation_deg + int(delta_deg)) % 360
        item.status = "pending"
        return item.rotation_deg

    def set_crop(self, sample_id: str, crop_rect: tuple[int, int, int, int] | None) -> bool:
        item = self.get(sample_id)
        if item is None:
            return False
        item.crop_rect = crop_rect
        item.status = "pending"
        return True

    def move_sample(self, sample_id: str, delta: int) -> bool:
        idx = self.index_of(sample_id)
        if idx < 0:
            return False
        new_idx = max(0, min(len(self.samples) - 1, idx + delta))
        if new_idx == idx:
            return False
        item = self.samples.pop(idx)
        self.samples.insert(new_idx, item)
        return True

    def set_included(self, sample_id: str, included: bool) -> bool:
        item = self.get(sample_id)
        if item is None:
            return False
        item.include_in_aggregation = bool(included)
        if not included and item.status in {"pending", "processed", "low_quality"}:
            item.status = "excluded"
        elif included and item.status == "excluded":
            item.status = "processed" if item.features is not None else "pending"
        return True


def _apply_user_transform(bgr: np.ndarray, item: HandwritingSampleItem) -> np.ndarray:
    """Apply user rotation and crop in-memory without touching the original file on disk."""
    out = bgr
    rot = item.rotation_deg % 360
    if rot == 90:
        out = cv2.rotate(out, cv2.ROTATE_90_CLOCKWISE)
    elif rot == 180:
        out = cv2.rotate(out, cv2.ROTATE_180)
    elif rot == 270:
        out = cv2.rotate(out, cv2.ROTATE_90_COUNTERCLOCKWISE)

    if item.crop_rect is not None:
        h, w = out.shape[:2]
        cx, cy, cw, ch = item.crop_rect
        x0 = max(0, min(w - 1, cx))
        y0 = max(0, min(h - 1, cy))
        x1 = max(x0 + 4, min(w, x0 + cw))
        y1 = max(y0 + 4, min(h, y0 + ch))
        if x1 - x0 >= 16 and y1 - y0 >= 16:
            out = out[y0:y1, x0:x1]
    return out


def compute_sample_quality(
    normalized_gray: np.ndarray,
    ink_mask: np.ndarray,
    seg: SegmentationResult,
    feats: HandwritingFeatures,
) -> tuple[float, float, list[str]]:
    """Assess sharpness (blur), foreground ink ratio, and sample sufficiency [0..1]."""
    warnings: list[str] = []
    lap_var = float(cv2.Laplacian(normalized_gray, cv2.CV_64F).var())
    blur_factor = min(1.0, lap_var / 90.0)

    ink_ratio = float((ink_mask > 0).sum()) / max(1.0, float(ink_mask.size))
    char_factor = min(1.0, len(seg.characters) / 25.0)
    ink_factor = 1.0 if 0.004 <= ink_ratio <= 0.35 else 0.45

    if lap_var < 22.0:
        warnings.append(
            f"Image appears blurry or low-contrast (sharpness={lap_var:.1f}). Consider excluding or replacing it."
        )
    if len(seg.characters) < 4:
        warnings.append(
            f"Very few readable characters segmented ({len(seg.characters)}). Consider cropping closely or excluding."
        )
    if ink_ratio < 0.002:
        warnings.append("Minimal handwriting ink detected in sample.")

    quality = round(
        float(0.35 * blur_factor + 0.35 * char_factor + 0.15 * ink_factor + 0.15 * feats.overall_confidence),
        3,
    )
    return (max(0.0, min(1.0, quality)), round(lap_var, 2), warnings)


def process_sample_item(
    item: HandwritingSampleItem,
    *,
    preprocessor: SamplePreprocessor,
    segmenter: HandwritingSegmenter,
    extractor: HandwritingFeatureExtractor,
    prep_config: PreprocessingConfig,
    processed_output_dir: Path | None = None,
    max_bytes: int = 50 * 1024 * 1024,
    max_pixels: int = 40_000_000,
) -> ProcessedSampleOutput:
    """Run full 14-step preprocessing, segmentation, centerline extraction, and quality scoring."""
    try:
        raw_bgr = load_image_bgr(item.original_path, max_bytes=max_bytes, max_pixels=max_pixels)
        tx_bgr = _apply_user_transform(raw_bgr, item)
        prep = preprocessor.preprocess(tx_bgr, prep_config)
        seg = segmenter.segment(prep.ink_mask)
        feats = extractor.extract(prep.ink_mask, seg)

        quality, blur_val, q_warnings = compute_sample_quality(prep.normalized_gray, prep.ink_mask, seg, feats)

        # Save processed image copy without altering original file
        if processed_output_dir is not None:
            processed_output_dir.mkdir(parents=True, exist_ok=True)
            stem = sanitize_filename(Path(item.original_path).stem, fallback="sample")
            proc_file = processed_output_dir / f"{stem}_{item.sample_id}_processed.png"
            ok, buf = cv2.imencode(".png", prep.aligned_bgr)
            if ok:
                atomic_write_bytes(proc_file, buf.tobytes())
                item.processed_path = str(proc_file)

        # Build visual overlay showing segmented boxes & words
        vis = cv2.cvtColor(prep.normalized_gray, cv2.COLOR_GRAY2BGR)
        for wx, wy, ww, wh in seg.word_boxes:
            cv2.rectangle(vis, (wx, wy), (wx + ww, wy + wh), (210, 140, 40), 1)
        for ch in seg.characters:
            cx, cy, cw, ch_h = ch.bbox
            cv2.rectangle(vis, (cx, cy), (cx + cw, cy + ch_h), (48, 150, 72), 1)

        templates = (
            map_segmented_chars_to_templates(seg.characters, transcript=item.transcript, sample_id=item.sample_id)
            if item.transcript.strip()
            else {}
        )
        conn_patterns = (
            extract_connection_patterns_from_segments(seg.characters, transcript=item.transcript)
            if item.transcript.strip()
            else []
        )

        item.features = feats
        item.char_count = feats.sample_char_count
        item.quality_score = quality
        item.blur_score = blur_val
        item.warnings = list(dict.fromkeys([*prep.warnings, *feats.analysis_notes, *q_warnings]))
        item.error_message = ""
        if not item.include_in_aggregation:
            item.status = "excluded"
        elif quality < 0.35 or len(seg.characters) < 4:
            item.status = "low_quality"
        else:
            item.status = "processed"

        return ProcessedSampleOutput(
            item=item,
            display_bgr=vis,
            preprocessed=prep,
            segmentation=seg,
            templates=templates,
            connection_patterns=conn_patterns,
        )
    except Exception as exc:
        logger.warning("Failed processing handwriting sample '%s': %s", item.original_path, exc)
        item.status = "error"
        item.error_message = str(exc)
        item.quality_score = 0.0
        item.warnings = [f"Processing error: {exc}"]
        return ProcessedSampleOutput(item=item)

