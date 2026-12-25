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

    def __init__(self, checkpoints_dir: Path, *, device: str | None = None) -> None:
        self.checkpoint_manager = ModelCheckpointManager(checkpoints_dir)
        self._model: StyleConditionedTrajectoryNet | None = None
        self._device: torch.device = torch.device("cpu")
        if device is not None:
            requested = str(device)
        else:
            from core.compute.device import detect_compute_device

            requested = detect_compute_device().device
        self._status = self.checkpoint_manager.inspect()
        if self._status.available and self._status.checkpoint_path is not None:
            try:
                model = StyleConditionedTrajectoryNet()
                state = torch.load(self._status.checkpoint_path, map_location="cpu", weights_only=True)
                model.load_state_dict(state)
                target_dev = torch.device(requested if requested == "cuda" and torch.cuda.is_available() else "cpu")
                try:
                    model.to(target_dev)
                    self._device = target_dev
                except Exception as exc:
                    logger.warning("Failed moving ML model to %s; falling back to CPU: %s", target_dev, exc)
                    model.to("cpu")
                    self._device = torch.device("cpu")
                model.eval()
                self._model = model
                logger.info(
                    "Loaded verified neural trajectory model from %s on %s",
                    self._status.checkpoint_path,
                    self._device,
                )
            except Exception as exc:
                logger.warning("Could not load verified checkpoint; using geometry fallback: %s", exc)
                self._model = None

    @property
    def device(self) -> str:
        return self._device.type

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
        batch_size: int = 256,
    ) -> MLRefinementResult:
        """Refine strokes in batches on active device (CUDA with CPU fallback) preserving exact geometry."""
        if not enabled or self._model is None or not strokes:
            return MLRefinementResult(
                strokes=strokes,
                confidence=features.overall_confidence,
                used_neural_model=False,
                status_message=self._status.message if enabled else "ML refinement disabled in settings.",
            )

        style_cpu = features_to_style_tensor(features)  # (1, 12)
        valid_indices: list[int] = []
        valid_resampled: list[np.ndarray] = []
        for idx, stroke in enumerate(strokes):
            if len(stroke.points) >= 2:
                valid_indices.append(idx)
                valid_resampled.append(resample_stroke_fixed(stroke, num_points=32))

        if not valid_indices:
            return MLRefinementResult(
                strokes=list(strokes),
                confidence=features.overall_confidence,
                used_neural_model=False,
                status_message="No multi-point strokes available for neural refinement.",
            )

        # Stack once on CPU to minimize host<->device transfers
        stacked_np = np.stack(valid_resampled, axis=0)  # (M, 32, 2)
        total = len(valid_indices)
        out_chunks: list[np.ndarray] = []
        conf_chunks: list[np.ndarray] = []

        eff_batch = max(1, int(batch_size))
        t_src = np.linspace(0.0, 1.0, 32)
        with torch.inference_mode():
            for start in range(0, total, eff_batch):
                arr_chunk = stacked_np[start : start + eff_batch]
                n_b = arr_chunk.shape[0]
                try:
                    inp = torch.from_numpy(arr_chunk).to(self._device, non_blocking=(self._device.type == "cuda"))
                    style_batch = style_cpu.expand(n_b, -1).to(self._device, non_blocking=(self._device.type == "cuda"))
                    residual, conf = self._model(inp, style_batch)
                    out_chunks.append((inp + residual).detach().cpu().numpy())
                    conf_chunks.append(conf.squeeze(-1).detach().cpu().numpy())
                except Exception as exc:
                    if self._device.type == "cuda":
                        logger.warning("CUDA inference failed; falling back to CPU for remainder: %s", exc)
                        self._model.to("cpu")
                        self._device = torch.device("cpu")
                        inp = torch.from_numpy(arr_chunk)
                        style_batch = style_cpu.expand(n_b, -1)
                        residual, conf = self._model(inp, style_batch)
                        out_chunks.append((inp + residual).detach().numpy())
                        conf_chunks.append(conf.squeeze(-1).detach().numpy())
                    else:
                        raise

        out_all = np.concatenate(out_chunks, axis=0)
        conf_all = np.concatenate(conf_chunks, axis=0)
        refined: list[VectorStroke] = list(strokes)
        for j, orig_idx in enumerate(valid_indices):
            stroke = strokes[orig_idx]
            out_arr = out_all[j]
            n_pts = len(stroke.points)
            t_dst = np.linspace(0.0, 1.0, n_pts)
            nx = np.interp(t_dst, t_src, out_arr[:, 0])
            ny = np.interp(t_dst, t_src, out_arr[:, 1])
            pts = [Point2D(x=float(x), y=float(y)) for x, y in zip(nx, ny)]
            refined[orig_idx] = VectorStroke(
                points=pts,
                is_pen_down=stroke.is_pen_down,
                is_inferred=True,
                source="ml_refined",
            )

        mean_conf = float(np.mean(conf_all)) if conf_all.size > 0 else features.overall_confidence
        return MLRefinementResult(
            strokes=refined,
            confidence=round(mean_conf, 3),
            used_neural_model=True,
            status_message=f"Applied verified neural trajectory style refinement on {self._device.type.upper()}.",
        )
