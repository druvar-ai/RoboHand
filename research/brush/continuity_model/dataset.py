"""BRUSH transition extraction & isolated training dataset loader (research only)."""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import pickle
from typing import Any


@dataclass(frozen=True)
class TransitionSample:
    """One consecutive character-to-character transition extracted from a BRUSH sample."""

    prev_char: str
    next_char: str
    exit_xy: tuple[float, float]
    exit_dir: tuple[float, float]
    entry_xy: tuple[float, float]
    entry_dir: tuple[float, float]
    had_pen_lift: bool
    bridge_points: list[tuple[float, float]]


def _safe_dir(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = math.hypot(dx, dy)
    if n < 1e-6:
        return (1.0, 0.0)
    return (dx / n, dy / n)


def extract_transitions_from_sample(
    sentence: str,
    drawing: Any,
    label: Any,
) -> list[TransitionSample]:
    """Extract consecutive within-word character transition pairs from one BRUSH pickle."""
    n = len(drawing)
    m = len(sentence)
    if n < 2 or m < 2 or drawing.shape != (n, 3) or label.shape != (n, m):
        return []

    # Map each character index c in 0..m-1 to its ordered trajectory point indices
    char_pts: dict[int, list[int]] = {}
    for i in range(n):
        row = label[i]
        c_idx = int(row.argmax())
        if row[c_idx] > 0.5:
            char_pts.setdefault(c_idx, []).append(i)

    out: list[TransitionSample] = []
    for c in range(m - 1):
        ch_a, ch_b = sentence[c], sentence[c + 1]
        if ch_a.isspace() or ch_b.isspace():
            continue
        idxs_a = char_pts.get(c)
        idxs_b = char_pts.get(c + 1)
        if not idxs_a or not idxs_b:
            continue
        end_a = idxs_a[-1]
        start_b = idxs_b[0]
        if start_b <= end_a:
            continue
        exit_xy = (float(drawing[end_a, 0]), float(drawing[end_a, 1]))
        prev_xy = (float(drawing[max(0, end_a - 1), 0]), float(drawing[max(0, end_a - 1), 1]))
        entry_xy = (float(drawing[start_b, 0]), float(drawing[start_b, 1]))
        next_xy = (float(drawing[min(n - 1, start_b + 1), 0]), float(drawing[min(n - 1, start_b + 1), 1]))
        had_lift = bool(drawing[end_a, 2] > 0.5)
        bridge = [
            (float(drawing[k, 0]), float(drawing[k, 1]))
            for k in range(end_a, start_b + 1)
        ]
        out.append(
            TransitionSample(
                prev_char=ch_a,
                next_char=ch_b,
                exit_xy=exit_xy,
                exit_dir=_safe_dir(prev_xy, exit_xy),
                entry_xy=entry_xy,
                entry_dir=_safe_dir(entry_xy, next_xy),
                had_pen_lift=had_lift,
                bridge_points=bridge,
            )
        )
    return out


def load_brush_transitions(data_dir: Path, *, max_files: int = 200) -> list[TransitionSample]:
    """Load up to ``max_files`` valid BRUSH samples, skipping any corrupted files safely."""
    if not data_dir.exists():
        return []
    samples: list[TransitionSample] = []
    seen = 0
    for wdir in sorted(p for p in data_dir.iterdir() if p.is_dir()):
        for fpath in sorted(wdir.iterdir()):
            if not fpath.is_file() or "_resample" in fpath.name:
                continue
            if seen >= max_files:
                return samples
            seen += 1
            try:
                with fpath.open("rb") as f:
                    sentence, drawing, label = pickle.load(f)
                samples.extend(extract_transitions_from_sample(sentence, drawing, label))
            except Exception:
                continue
    return samples
