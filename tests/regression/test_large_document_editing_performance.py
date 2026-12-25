"""Regression tests for large-document (1, 3, 10, 19+ pages) editing responsiveness and page-scoped undo/redo."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.container import ServiceContainer
from core.diagram.diagram_models import DrawingDocument
from core.document.editor_session import (
    _snapshot_state,
    move_text_block,
    redo_edit,
    undo_edit,
)
from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile
from ui.pages.handwriting_preview_page import HandwritingPreviewPage


def _build_n_page_drawing_state(container: ServiceContainer, n_pages: int) -> None:
    pc = PageConfig(preset="A5", is_confirmed=True)
    # Build crisp per-page blocks without paying excessive synthesis time in tests
    base_traj = container.synthesizer.synthesize(
        "Line one test.\nLine two test.",
        config=SynthesisConfig.from_page_config(pc),
    )
    base_pg = base_traj.pages[0]
    pages = [
        base_pg.model_copy(
            deep=True,
            update={"page_index": i, "text_content": f"Page {i + 1}\nLine one test.\nLine two test."},
        )
        for i in range(n_pages)
    ]
    from core.geometry.strokes import DocumentTrajectories

    traj = DocumentTrajectories(pages=pages, seed=42, profile_name=base_traj.profile_name)
    doc = DrawingDocument.from_document_trajectories(traj)
    st = container.active_state
    st.page_config = pc
    st.document_text = "\f".join(p.text_content for p in doc.pages)
    st.trajectories = traj
    st.drawing_document = doc
    st.active_machine = MachineProfile(name="Large Doc Perf Test")
    st.editor_undo_stack.clear()
    st.editor_redo_stack.clear()


@pytest.mark.regression
@pytest.mark.parametrize("n_pages", [1, 3, 10, 19])
def test_page_scoped_move_undo_redo_and_gcode_export(
    container: ServiceContainer, n_pages: int
) -> None:
    _build_n_page_drawing_state(container, n_pages)
    st = container.active_state
    doc = st.drawing_document
    assert doc is not None and len(doc.pages) == n_pages

    target_page = n_pages - 1
    tb = doc.pages[target_page].text_blocks[0]
    orig_x0, orig_y0 = tb.bbox_mm.x0, tb.bbox_mm.y0

    t0 = time.perf_counter()
    res = move_text_block(st, target_page, tb.id, 6.0, 4.0, machine=st.active_machine)
    move_ms = (time.perf_counter() - t0) * 1000.0
    assert res.ok
    assert move_ms < 500.0, f"move_text_block on {n_pages} pages took {move_ms:.1f} ms"

    # Verify undo snapshot is strictly page-scoped (excludes untouched pages and flat duplicate strokes)
    snap = st.editor_undo_stack[-1]
    assert snap.get("scope") == "pages"
    assert list(snap["pages"].keys()) == [str(target_page)]
    assert "handwriting_strokes" not in snap["pages"][str(target_page)]
    assert "diagram_strokes" not in snap["pages"][str(target_page)]

    moved_x0 = doc.pages[target_page].text_blocks[0].bbox_mm.x0
    moved_y0 = doc.pages[target_page].text_blocks[0].bbox_mm.y0
    assert moved_x0 != pytest.approx(orig_x0, abs=0.1) or moved_y0 != pytest.approx(orig_y0, abs=0.1)

    # Undo restores exact coordinates and stays page-scoped for redo
    assert undo_edit(st).ok
    assert st.editor_redo_stack[-1].get("scope") == "pages"
    assert doc.pages[target_page].text_blocks[0].bbox_mm.x0 == pytest.approx(orig_x0, abs=1e-4)
    assert doc.pages[target_page].text_blocks[0].bbox_mm.y0 == pytest.approx(orig_y0, abs=1e-4)

    # Redo reapplies exact moved coordinates
    assert redo_edit(st).ok
    assert doc.pages[target_page].text_blocks[0].bbox_mm.x0 == pytest.approx(moved_x0, abs=1e-4)
    assert doc.pages[target_page].text_blocks[0].bbox_mm.y0 == pytest.approx(moved_y0, abs=1e-4)

    # Verify legacy full-doc snapshot format remains 100% restorable
    full_snap = _snapshot_state(st, page_indices=None)
    assert full_snap is not None and "drawing_document" in full_snap
    st.editor_undo_stack.append(full_snap)
    assert undo_edit(st).ok

    # Verify exported G-code remains valid after editing
    gen = GCodeGenerator().generate(st.trajectories, st.active_machine, GCodeGenerationConfig())
    assert gen.validation_report.is_valid


@pytest.mark.regression
def test_thumbnail_cache_reused_and_preview_switches_pages_cleanly(
    qtbot, container: ServiceContainer
) -> None:
    _build_n_page_drawing_state(container, 19)
    st = container.active_state
    page_widget = HandwritingPreviewPage(container)
    qtbot.addWidget(page_widget)
    page_widget.on_activated()

    tiles = page_widget.page_thumbnails.tiles()
    assert len(tiles) == 19
    rev_before = [t._rev for t in tiles]

    # Moving a text block on Page 0 must ONLY invalidate tile 0's geometry cache, not tiles 1..18
    tb0 = st.drawing_document.pages[0].text_blocks[0]
    res = move_text_block(st, 0, tb0.id, 4.0, 3.0, machine=st.active_machine)
    assert res.ok
    page_widget._show_page(0, reset_zoom=False)

    assert tiles[0]._rev > rev_before[0]
    for i in range(1, 19):
        assert tiles[i]._rev == rev_before[i], f"Unchanged tile {i} was unnecessarily rebuilt"

    # Switching pages updates selected tile cleanly without rebuilding unrelated pages
    page_widget._show_page(5, reset_zoom=False)
    assert tiles[5]._is_selected is True
    assert tiles[0]._is_selected is False
    for i in range(1, 19):
        if i != 5:
            assert tiles[i]._rev == rev_before[i]
