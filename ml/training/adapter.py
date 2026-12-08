"""Checkpoint management and honest pretrained-model verification."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

import torch

from core.handwriting.features import HandwritingFeatures
from core.security import compute_sha256

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CheckpointStatus:
    """Reports whether a verified pretrained neural checkpoint is available locally."""

    available: bool
    checkpoint_path: Path | None
    message: str
    sha256: str | None = None


class ModelCheckpointManager:
    """Validates local model checkpoints without fabricating weights or training results."""

    DEFAULT_FILENAME = "style_trajectory_v1.pt"
    META_FILENAME = "style_trajectory_v1.meta.json"

    def __init__(self, checkpoints_dir: Path) -> None:
        self.checkpoints_dir = Path(checkpoints_dir)

    def inspect(self) -> CheckpointStatus:
        ckpt_path = self.checkpoints_dir / self.DEFAULT_FILENAME
        meta_path = self.checkpoints_dir / self.META_FILENAME
        if not ckpt_path.exists():
            return CheckpointStatus(
                available=False,
                checkpoint_path=None,
                message=(
                    "No verified pretrained PyTorch checkpoint found in ml/checkpoints/. "
                    "Using deterministic geometry-based handwriting synthesis fallback."
                ),
            )
        if not meta_path.exists():
            return CheckpointStatus(
                available=False,
                checkpoint_path=ckpt_path,
                message=(
                    f"Checkpoint '{ckpt_path.name}' is missing integrity metadata ({self.META_FILENAME}); "
                    "skipping unverified weights and using geometry-based fallback."
                ),
            )
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            expected_sha = meta.get("sha256")
            actual_sha = compute_sha256(ckpt_path)
            if not expected_sha or expected_sha != actual_sha:
                return CheckpointStatus(
                    available=False,
                    checkpoint_path=ckpt_path,
                    message="Checkpoint SHA-256 verification failed; falling back to geometry synthesis.",
                    sha256=actual_sha,
                )
            return CheckpointStatus(
                available=True,
                checkpoint_path=ckpt_path,
                message=f"Verified pretrained checkpoint loaded ({ckpt_path.name}).",
                sha256=actual_sha,
            )
        except Exception as exc:
            logger.warning("Failed inspecting checkpoint: %s", exc)
            return CheckpointStatus(
                available=False,
                checkpoint_path=ckpt_path,
                message=f"Failed verifying checkpoint ({exc}); using geometry fallback.",
            )


def features_to_style_tensor(features: HandwritingFeatures) -> torch.Tensor:
    """Convert HandwritingFeatures into a normalized 12-element float32 tensor."""
    vec = [
        features.aspect_ratio / 1.5,
        features.letter_spacing_ratio,
        features.word_spacing_ratio,
        features.slant_angle_deg / 30.0,
        features.baseline_variation_ratio * 5.0,
        features.ascender_height_ratio - 1.0,
        features.descender_depth_ratio,
        features.stroke_thickness_px / 10.0,
        features.curvature_index,
        features.shape_variation_index,
        features.word_alignment_slope_deg / 15.0,
        features.overall_confidence,
    ]
    return torch.tensor([vec], dtype=torch.float32)
