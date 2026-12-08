"""PyTorch Dataset utilities for vector stroke sequences and user style features."""

from __future__ import annotations

import numpy as np
import torch
from torch.utils.data import Dataset

from core.geometry.strokes import CharacterTemplate, Point2D, VectorStroke


def resample_stroke_fixed(stroke: VectorStroke, num_points: int = 32) -> np.ndarray:
    """Resample a VectorStroke to `num_points` evenly spaced (x, y) coordinates."""
    pts = stroke.points
    if not pts:
        return np.zeros((num_points, 2), dtype=np.float32)
    if len(pts) == 1:
        arr = np.array([[pts[0].x, pts[0].y]], dtype=np.float32)
        return np.repeat(arr, num_points, axis=0)

    coords = np.array([[p.x, p.y] for p in pts], dtype=np.float32)
    diffs = np.diff(coords, axis=0)
    seg_lens = np.hypot(diffs[:, 0], diffs[:, 1])
    cum = np.concatenate([[0.0], np.cumsum(seg_lens)])
    total = float(cum[-1])
    if total < 1e-6:
        return np.repeat(coords[:1], num_points, axis=0)

    target_t = np.linspace(0.0, total, num_points, dtype=np.float32)
    rx = np.interp(target_t, cum, coords[:, 0])
    ry = np.interp(target_t, cum, coords[:, 1])
    return np.stack([rx, ry], axis=-1).astype(np.float32)


class StrokeTemplateDataset(Dataset):
    """Dataset yielding resampled stroke tensors from a list of CharacterTemplates."""

    def __init__(self, templates: list[CharacterTemplate], points_per_stroke: int = 32) -> None:
        self.samples: list[tuple[str, np.ndarray]] = []
        self.points_per_stroke = points_per_stroke
        for tpl in templates:
            for stroke in tpl.strokes:
                if len(stroke.points) >= 2:
                    self.samples.append(
                        (tpl.character, resample_stroke_fixed(stroke, points_per_stroke))
                    )

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, idx: int) -> tuple[str, torch.Tensor]:
        ch, arr = self.samples[idx]
        return ch, torch.from_numpy(arr)
