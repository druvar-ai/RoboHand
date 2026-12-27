"""Regression tests for debounced, non-blocking, latest-request-wins slider regeneration."""

from __future__ import annotations

import time

from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from ui.pages.handwriting_preview_page import HandwritingPreviewPage


def _setup_preview(qtbot, container) -> HandwritingPreviewPage:
    st = container.active_state
    pc = PageConfig(preset="A5", margin_left_mm=0.0, is_confirmed=True)
    st.page_config = pc
    st.synthesis_config = SynthesisConfig.from_page_config(pc)
    st.document_text = "Hello world slider test line."
    page = HandwritingPreviewPage(container)
    qtbot.addWidget(page)
    page.show()
    return page


def test_rapid_scale_slider_movement_is_debounced_and_non_blocking(qtbot, container, monkeypatch) -> None:
    """Dragging scale_slider rapidly from 50->200 must never call sync regeneration per tick."""
    page = _setup_preview(qtbot, container)
    calls: list[bool] = []
    monkeypatch.setattr(page, "_regenerate_from_controls", lambda *, async_mode=False: calls.append(async_mode))

    t0 = time.perf_counter()
    for val in range(50, 205, 5):
        page.scale_slider.setValue(val)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    # Zero synchronous regeneration calls during rapid drag; immediate label/config feedback preserved
    assert calls == []
    assert page._debounce_timer.isActive() is True
    assert page.scale_spin.value() == 200
    assert container.active_state.page_config.handwriting_scale_pct == 200
    assert elapsed_ms < 250.0, f"Rapid slider drag took {elapsed_ms:.1f} ms"


def test_rapid_hum_slider_movement_debounces_and_uses_async(qtbot, container, monkeypatch) -> None:
    """Moving a humanization slider repeatedly coalesces into a single async regeneration."""
    page = _setup_preview(qtbot, container)
    sl, lbl, _unit = page._hum_sliders["natural_variation_pct"]
    calls: list[bool] = []
    monkeypatch.setattr(page, "_regenerate_from_controls", lambda *, async_mode=False: calls.append(async_mode))

    for val in (10, 25, 50, 75, 90):
        sl.setValue(val)
    assert calls == []
    assert lbl.text() == "90%"
    assert container.active_state.synthesis_config.humanization.natural_variation_pct == 90
    assert page._debounce_timer.isActive() is True

    # Releasing slider flushes once in async mode
    page._on_hum_slider_released()
    assert calls == [True]
    assert page._debounce_timer.isActive() is False


def test_single_flight_and_latest_request_wins_prevents_concurrent_pileup(qtbot, container, monkeypatch) -> None:
    """While one background regeneration is in flight, additional requests collapse to pending."""
    page = _setup_preview(qtbot, container)
    started: list[int] = []

    def _fake_bg(work, *, busy_message="", on_success=None, on_error=None):
        started.append(page._regen_seq)

    monkeypatch.setattr(page, "run_background", _fake_bg)

    page._regen_seq = 1
    page._regenerate_from_controls(async_mode=True)
    assert page._regen_in_flight is True
    assert started == [1]

    # Trigger 3 more requests while worker #1 is still running
    page._regen_seq = 2
    page._regenerate_from_controls(async_mode=True)
    page._regen_seq = 3
    page._regenerate_from_controls(async_mode=True)
    page._regen_seq = 4
    page._regenerate_from_controls(async_mode=True)

    # Still only ONE background job launched; pending flag set cleanly
    assert started == [1]
    assert page._regen_pending is True
