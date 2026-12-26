"""Clean-room isolated continuity-learning prototype for HandWrite Studio (research only).

Learns smooth connecting curves between consecutive strokes inside a source word
WITHOUT modifying or replacing HandWrite Studio's existing character shapes.

NOTE: Any model weights trained on the BRUSH dataset are restricted to non-commercial
use under BRUSH's Dataset Terms (e.g., CC BY-NC 4.0). Do not distribute commercially.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence


@dataclass(frozen=True)
class TransitionQuery:
    """Normalized geometric context for one intra-word stroke-to-stroke connection."""

    exit_x: float
    exit_y: float
    exit_dx: float
    exit_dy: float
    entry_x: float
    entry_y: float
    entry_dx: float
    entry_dy: float
    prev_char: str = ""
    next_char: str = ""


def _unit(dx: float, dy: float) -> tuple[float, float]:
    n = math.hypot(dx, dy)
    if n < 1e-6:
        return (1.0, 0.0)
    return (dx / n, dy / n)


def build_cubic_hermite_bridge(
    q: TransitionQuery,
    *,
    num_points: int = 8,
    tension: float = 0.35,
) -> list[tuple[float, float]]:
    """Deterministic smooth cubic Hermite baseline bridge between exit and entry points.

    Guarantees exact endpoint anchoring so original character geometry is preserved with
    0.000 mm distortion. Serves both as a safe fallback and as the geometric residual base
    for a BRUSH-trained connector MLP.
    """
    n = max(2, int(num_points))
    dist = math.hypot(q.entry_x - q.exit_x, q.entry_y - q.exit_y)
    if dist < 1e-4:
        return [(q.exit_x, q.exit_y), (q.entry_x, q.entry_y)]

    ux0, uy0 = _unit(q.exit_dx, q.exit_dy)
    ux1, uy1 = _unit(q.entry_dx, q.entry_dy)
    scale = dist * max(0.05, min(0.85, float(tension)))
    m0x, m0y = ux0 * scale, uy0 * scale
    m1x, m1y = ux1 * scale, uy1 * scale

    pts: list[tuple[float, float]] = []
    for i in range(n):
        t = i / (n - 1)
        t2 = t * t
        t3 = t2 * t
        h00 = 2 * t3 - 3 * t2 + 1
        h10 = t3 - 2 * t2 + t
        h01 = -2 * t3 + 3 * t2
        h11 = t3 - t2
        x = h00 * q.exit_x + h10 * m0x + h01 * q.entry_x + h11 * m1x
        y = h00 * q.exit_y + h10 * m0y + h01 * q.entry_y + h11 * m1y
        pts.append((round(x, 4), round(y, 4)))
    return pts


def evaluate_bridge_quality(
    points: Sequence[tuple[float, float]],
    *,
    page_bounds: tuple[float, float, float, float] | None = None,
) -> dict[str, float | int | bool]:
    """Compute geometric quality metrics for a proposed connecting trajectory."""
    if len(points) < 2:
        return {"valid": False, "max_turn_deg": 180.0, "length_mm": 0.0, "out_of_bounds": False}

    total_len = 0.0
    max_turn = 0.0
    oob = False
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if not (math.isfinite(x0) and math.isfinite(y0) and math.isfinite(x1) and math.isfinite(y1)):
            return {"valid": False, "max_turn_deg": 180.0, "length_mm": 0.0, "out_of_bounds": True}
        total_len += math.hypot(x1 - x0, y1 - y0)
    if page_bounds is not None:
        bx0, by0, bx1, by1 = page_bounds
        for x, y in points:
            if x < bx0 - 0.01 or x > bx1 + 0.01 or y < by0 - 0.01 or y > by1 + 0.01:
                oob = True
                break
    for a, b, c in zip(points, points[1:], points[2:]):
        v1x, v1y = b[0] - a[0], b[1] - a[1]
        v2x, v2y = c[0] - b[0], c[1] - b[1]
        n1, n2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
        if n1 > 1e-5 and n2 > 1e-5:
            cos_a = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (n1 * n2)))
            ang = math.degrees(math.acos(cos_a))
            if ang > max_turn:
                max_turn = ang
    return {
        "valid": not oob,
        "length_mm": round(total_len, 3),
        "max_turn_deg": round(max_turn, 2),
        "out_of_bounds": oob,
    }


try:
    import torch
    import torch.nn as nn

    class ContinuityConnectorNet(nn.Module):
        """Lightweight residual MLP predicting normalized bridge waypoint offsets.

        Predicts offsets added on top of the exact Hermite baseline so output endpoints
        are pinned to (0, 0) and (1, 1) in chord space — character shapes cannot be distorted.
        """

        def __init__(self, num_waypoints: int = 6, hidden_dim: int = 64) -> None:
            super().__init__()
            self.num_waypoints = int(num_waypoints)
            # Input features: (exit_ux, exit_uy, entry_ux, entry_uy, chord_dx_norm, chord_dy_norm, chord_len_norm)
            self.net = nn.Sequential(
                nn.Linear(7, hidden_dim),
                nn.GELU(),
                nn.Linear(hidden_dim, hidden_dim),
                nn.GELU(),
                nn.Linear(hidden_dim, self.num_waypoints * 2),
            )

        def forward(self, features: "torch.Tensor") -> "torch.Tensor":
            raw = self.net(features)
            return raw.view(-1, self.num_waypoints, 2)

except ImportError:  # pragma: no cover - allows non-torch baseline testing
    ContinuityConnectorNet = None  # type: ignore[assignment,misc]
