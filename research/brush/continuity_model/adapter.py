"""Optional isolated integration adapter (disabled by default; never alters HandWrite Studio glyphs)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .model import TransitionQuery, build_cubic_hermite_bridge, evaluate_bridge_quality


@dataclass(frozen=True)
class ContinuityAdapterConfig:
    enabled: bool = False
    model_checkpoint: str | None = None
    num_bridge_points: int = 6
    tension: float = 0.35
    max_turn_deg: float = 165.0


def build_safe_intra_word_bridge(
    prev_points: Sequence[tuple[float, float]],
    next_points: Sequence[tuple[float, float]],
    *,
    config: ContinuityAdapterConfig,
    page_bounds: tuple[float, float, float, float] | None = None,
) -> list[tuple[float, float]]:
    """Build a bounded, smooth connecting path strictly inside a single source word.

    When ``config.enabled`` is False or no validated bridge can be produced within
    ``page_bounds``, falls back to a direct 2-point segment so the word-level pen-down
    invariant (zero pen lifts inside a word) is ALWAYS preserved.
    """
    if not prev_points or not next_points:
        return []
    p_exit = prev_points[-1]
    p_prev = prev_points[-2] if len(prev_points) >= 2 else p_exit
    p_entry = next_points[0]
    p_next = next_points[1] if len(next_points) >= 2 else p_entry

    if not config.enabled:
        return [p_exit, p_entry]

    q = TransitionQuery(
        exit_x=p_exit[0],
        exit_y=p_exit[1],
        exit_dx=p_exit[0] - p_prev[0],
        exit_dy=p_exit[1] - p_prev[1],
        entry_x=p_entry[0],
        entry_y=p_entry[1],
        entry_dx=p_next[0] - p_entry[0],
        entry_dy=p_next[1] - p_entry[1],
    )
    bridge = build_cubic_hermite_bridge(
        q,
        num_points=config.num_bridge_points,
        tension=config.tension,
    )
    metrics = evaluate_bridge_quality(bridge, page_bounds=page_bounds)
    if not metrics["valid"] or float(metrics["max_turn_deg"]) > config.max_turn_deg:
        return [p_exit, p_entry]
    return bridge
