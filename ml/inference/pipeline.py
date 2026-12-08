"""ML inference pipeline with confidence scoring and deterministic geometry fallback."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import torch

from core.geometry.strokes import Point2D, VectorStroke
from core.handwriting.features import HandwritingFeatures
from ml.datasets.stroke_dataset import resample_stroke_fixed
from ml.models.style_encoder import StyleConditionedTrajectoryNet
from ml.training.adapter import ModelCheckpointManager, features_to_style_tensor

logger = logging.getLogger(__name__)


@dataclass
class MLRefinementResult:
    """Result of running optional neural stroke style refinement."""

    strokes: list[VectorStroke]
    confidence: float
    used_neural_model: bool
    status_message: str


class HandwritingMLInferencePipeline:
    """Applies verified PyTorch style refinement when available, else transparent fallback."""

    def __init__(self, checkpoints_dir: Path) -> None:
        self.checkpoint_manager = ModelCheckpointManager(checkpoints_dir)
        self._model: StyleConditionedTrajectoryNet | None = None
        self._status = self.checkpoint_manager.inspect()
        if self._status.available and self._status.checkpoint_path is not None:
            try:
                model = StyleConditionedTrajectoryNet()
                state = torch.load(self._status.checkpoint_path, map_location="cpu", weights_only=True)
                model.load_state_dict(state)
                model.eval()
                self._model = model
                logger.info("Loaded verified neural trajectory model from %s", self._status.checkpoint_path)
            except Exception as exc:
                logger.warning("Could not load verified checkpoint; using geometry fallback: %s", exc)
                self._model = None

    @property
    def is_neural_model_ready(self) -> bool:
        return self._model is not None

    @property
    def status_message(self) -> str:
        return self._status.message

    def refine_strokes(
        self,
        strokes: list[VectorStroke],
        features: HandwritingFeatures,
        *,
        enabled: bool = True,
    ) -> MLRefinementResult:
        """Refine strokes using verified neural model if available and enabled; otherwise pass through."""
        if not enabled or self._model is None or not strokes:
            return MLRefinementResult(
                strokes=strokes,
                confidence=features.overall_confidence,
                used_neural_model=False,
                status_message=self._status.message if enabled else "ML refinement disabled in settings.",
            )

        style_tensor = features_to_style_tensor(features)
        refined: list[VectorStroke] = []
        confs: list[float] = []

        with torch.no_grad():
            for stroke in strokes:
                if len(stroke.points) < 2:
                    refined.append(stroke)
                    continue
                n_pts = len(stroke.points)
                resampled = resample_stroke_fixed(stroke, num_points=32)
                inp = torch.from_numpy(resampled).unsqueeze(0)  # (1, 32, 2)
                residual, conf = self._model(inp, style_tensor)
                out_arr = (inp + residual).squeeze(0).numpy()
                # Interpolate back to original point density
                t_src = np.linspace(0.0, 1.0, 32)
                t_dst = np.linspace(0.0, 1.0, n_pts)
                nx = np.interp(t_dst, t_src, out_arr[:, 0])
                ny = np.interp(t_dst, t_src, out_arr[:, 1])
                pts = [Point2D(x=float(x), y=float(y)) for x, y in zip(nx, ny)]
                refined.append(
                    VectorStroke(
                        points=pts,
                        is_pen_down=stroke.is_pen_down,
                        is_inferred=True,
                        source="ml_refined",
                    )
                )
                confs.append(float(conf.item()))

        mean_conf = float(sum(confs) / len(confs)) if confs else features.overall_confidence
        return MLRefinementResult(
            strokes=refined,
            confidence=round(mean_conf, 3),
            used_neural_model=True,
            status_message="Applied verified neural trajectory style refinement.",
        )
