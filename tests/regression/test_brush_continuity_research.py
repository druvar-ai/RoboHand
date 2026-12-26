"""Automated tests for the isolated BRUSH continuity research module (no dataset download required)."""

from __future__ import annotations

import numpy as np

from research.brush.continuity_model.adapter import ContinuityAdapterConfig, build_safe_intra_word_bridge
from research.brush.continuity_model.dataset import extract_transitions_from_sample
from research.brush.continuity_model.model import (
    TransitionQuery,
    build_cubic_hermite_bridge,
    evaluate_bridge_quality,
)
from research.brush.inspect_dataset import inspect_brush_dataset


def test_hermite_bridge_preserves_exact_endpoints_and_bounds() -> None:
    q = TransitionQuery(
        exit_x=10.0,
        exit_y=20.0,
        exit_dx=1.0,
        exit_dy=0.2,
        entry_x=14.0,
        entry_y=19.5,
        entry_dx=0.8,
        entry_dy=-0.4,
    )
    pts = build_cubic_hermite_bridge(q, num_points=8, tension=0.35)
    assert len(pts) == 8
    assert pts[0] == (10.0, 20.0)
    assert pts[-1] == (14.0, 19.5)
    metrics = evaluate_bridge_quality(pts, page_bounds=(0.0, 0.0, 148.0, 210.0))
    assert metrics["valid"] is True
    assert metrics["out_of_bounds"] is False
    assert metrics["max_turn_deg"] < 60.0


def test_extract_transitions_from_synthetic_brush_sample() -> None:
    """Validate [sentence, drawing(N,3), label(N,M)] transition extraction without touching spaces."""
    sentence = "hi there"
    # 2 points per char -> 16 points
    drawing = np.array(
        [[float(i * 2), 10.0 if i % 2 == 0 else 12.0, 1.0 if i in (3, 7) else 0.0] for i in range(16)],
        dtype=float,
    )
    label = np.zeros((16, len(sentence)), dtype=float)
    for i in range(16):
        label[i, i // 2] = 1.0

    trs = extract_transitions_from_sample(sentence, drawing, label)
    pairs = [(t.prev_char, t.next_char) for t in trs]
    assert ("h", "i") in pairs
    assert ("t", "h") in pairs
    assert all(not a.isspace() and not b.isspace() for a, b in pairs)
    # Disconnected flag on 'i' end should be recorded accurately
    hi = next(t for t in trs if t.prev_char == "h" and t.next_char == "i")
    assert hi.had_pen_lift is False


def test_adapter_disabled_and_oob_fallback() -> None:
    prev_pts = [(10.0, 20.0), (12.0, 20.0)]
    next_pts = [(15.0, 20.0), (17.0, 20.0)]
    off = build_safe_intra_word_bridge(prev_pts, next_pts, config=ContinuityAdapterConfig(enabled=False))
    assert off == [(12.0, 20.0), (15.0, 20.0)]

    on = build_safe_intra_word_bridge(
        prev_pts,
        next_pts,
        config=ContinuityAdapterConfig(enabled=True, num_bridge_points=6),
        page_bounds=(0.0, 0.0, 148.0, 210.0),
    )
    assert len(on) == 6
    assert on[0] == (12.0, 20.0)
    assert on[-1] == (15.0, 20.0)

    # Tight out-of-bounds triggers safe fallback without raising
    oob = build_safe_intra_word_bridge(
        prev_pts,
        next_pts,
        config=ContinuityAdapterConfig(enabled=True, num_bridge_points=6),
        page_bounds=(0.0, 0.0, 5.0, 5.0),
    )
    assert oob == [(12.0, 20.0), (15.0, 20.0)]


def test_inspector_handles_missing_dataset_cleanly(tmp_path) -> None:
    rep = inspect_brush_dataset(tmp_path / "does_not_exist")
    assert rep["status"] == "missing_dataset"
