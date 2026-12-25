"""Regression tests ensuring Delete, Move Prev, and Move Next act on ALL multi-selected lines."""

from __future__ import annotations

from core.diagram.diagram_models import DrawingDocument
from core.document.editor_session import delete_elements, redo_edit, undo_edit
from core.geometry.strokes import DocumentTrajectories
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from ui.windows.main_window import MainWindow


def _build_three_page_doc(container):
    st = container.active_state
    pc = PageConfig(preset="A5", is_confirmed=True)
    cfg = SynthesisConfig.from_page_config(pc)
    texts = [
        "P1 Keep top",
        "\n".join(f"Line {i}" for i in range(1, 8)),
        "P3 Keep bottom",
    ]
    t_pages = []
    for i, txt in enumerate(texts):
        t = container.synthesizer.synthesize(txt, config=cfg)
        t_pages.append(t.pages[0].model_copy(deep=True, update={"page_index": i}))
    traj = DocumentTrajectories(pages=t_pages, seed=11, profile_name="batch_ops")
    doc = DrawingDocument.from_document_trajectories(traj)
    for pi, pg in enumerate(doc.pages):
        for bi, tb in enumerate(pg.text_blocks):
            tb.id = f"p{pi+1}_b{bi+1}"
        pg.sync_flat_strokes()
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    st.selected_page_index = 1
    st.selected_element_kind = ""
    st.selected_element_id = ""
    st.editor_undo_stack.clear()
    st.editor_redo_stack.clear()
    return st


def test_delete_single_three_noncontiguous_and_five_lines(qtbot, container) -> None:
    st = _build_three_page_doc(container)
    win = MainWindow(container)
    qtbot.addWidget(win)
    win.navigate_to("handwriting_preview")
    page = win._pages["handwriting_preview"]

    # 1. Select 1 line and delete
    page.preview_widget.set_multi_selection([("text", "p2_b7")])
    page._multi_selected_items = [("text", "p2_b7")]
    res1 = page.delete_selected_element(confirm=False)
    assert res1.ok
    ids = [tb.id for tb in st.drawing_document.pages[1].text_blocks]
    assert "p2_b7" not in ids and len(ids) == 6
    assert page._authoritative_selected_items() == []

    # 2. Select 3 non-contiguous lines and delete them together
    sel3 = [("text", "p2_b1"), ("text", "p2_b3"), ("text", "p2_b5")]
    page.preview_widget.set_multi_selection(sel3)
    page._multi_selected_items = list(sel3)
    st.selected_element_kind, st.selected_element_id = "text", "p2_b5"
    res3 = page.delete_selected_element(confirm=False)
    assert res3.ok
    ids_after = [tb.id for tb in st.drawing_document.pages[1].text_blocks]
    assert ids_after == ["p2_b2", "p2_b4", "p2_b6"]
    assert page._authoritative_selected_items() == []
    assert page.preview_widget.selected_items() == []

    # Undo restores all 3 together
    assert undo_edit(st).ok
    assert [tb.id for tb in st.drawing_document.pages[1].text_blocks] == [
        "p2_b1", "p2_b2", "p2_b3", "p2_b4", "p2_b5", "p2_b6"
    ]
    # Redo removes all 3 together again
    assert redo_edit(st).ok
    assert [tb.id for tb in st.drawing_document.pages[1].text_blocks] == ["p2_b2", "p2_b4", "p2_b6"]

    # 3. Undo back to 6 lines, select 5 and delete all 5 atomically
    assert undo_edit(st).ok
    sel5 = [("text", f"p2_b{i}") for i in (1, 2, 3, 5, 6)]
    page.preview_widget.set_multi_selection(sel5)
    page._multi_selected_items = list(sel5)
    res5 = page.delete_selected_element(confirm=False)
    assert res5.ok
    assert [tb.id for tb in st.drawing_document.pages[1].text_blocks] == ["p2_b4"]
    assert page._authoritative_selected_items() == []
    win.close()


def test_atomic_delete_rejects_missing_id_without_partial_mutation(container) -> None:
    st = _build_three_page_doc(container)
    before = [tb.id for tb in st.drawing_document.pages[1].text_blocks]
    res = delete_elements(st, 1, [("text", "p2_b1"), ("text", "nonexistent_id")])
    assert not res.ok
    assert [tb.id for tb in st.drawing_document.pages[1].text_blocks] == before


def test_move_three_noncontiguous_lines_prev_and_next_preserve_order(qtbot, container) -> None:
    st = _build_three_page_doc(container)
    win = MainWindow(container)
    qtbot.addWidget(win)
    win.navigate_to("handwriting_preview")
    page = win._pages["handwriting_preview"]

    # Snapshot original stroke count & texts
    p2_map = {tb.id: tb for tb in st.drawing_document.pages[1].text_blocks}
    sel = [("text", "p2_b1"), ("text", "p2_b3"), ("text", "p2_b5")]
    page.preview_widget.set_multi_selection(sel)
    page._multi_selected_items = list(sel)
    st.selected_element_kind, st.selected_element_id = "text", "p2_b5"

    # Move 3 non-contiguous lines to previous page (page 1, idx 0)
    r_prev = page.move_selected_to_previous_page(interactive=False)
    assert r_prev.ok
    p1_ids = [tb.id for tb in st.drawing_document.pages[0].text_blocks]
    p2_ids = [tb.id for tb in st.drawing_document.pages[1].text_blocks]
    assert p1_ids == ["p1_b1", "p2_b1", "p2_b3", "p2_b5"]
    assert p2_ids == ["p2_b2", "p2_b4", "p2_b6", "p2_b7"]
    for bid in ("p2_b1", "p2_b3", "p2_b5"):
        moved = next(tb for tb in st.drawing_document.pages[0].text_blocks if tb.id == bid)
        assert moved.text == p2_map[bid].text
        assert len(moved.strokes) == len(p2_map[bid].strokes)
    assert page._authoritative_selected_items() == []

    # Undo back to page 2, then move same 3 lines to next page (page 3, idx 2)
    assert undo_edit(st).ok
    st.selected_page_index = 1
    page.preview_widget.set_multi_selection(sel)
    page._multi_selected_items = list(sel)
    st.selected_element_kind, st.selected_element_id = "text", "p2_b5"

    r_next = page.move_selected_to_next_page(interactive=False)
    assert r_next.ok
    p3_ids = [tb.id for tb in st.drawing_document.pages[2].text_blocks]
    assert p3_ids == ["p3_b1", "p2_b1", "p2_b3", "p2_b5"]
    assert [tb.id for tb in st.drawing_document.pages[1].text_blocks] == [
        "p2_b2", "p2_b4", "p2_b6", "p2_b7"
    ]
    assert page._authoritative_selected_items() == []

    # Boundary safety: empty selection does nothing safely
    assert not page.delete_selected_element(confirm=False).ok
    assert not page.move_selected_to_previous_page(interactive=False).ok
    assert not page.move_selected_to_next_page(interactive=False).ok

    # First page boundary: move previous safely rejected
    st.selected_page_index = 0
    page.preview_widget.set_multi_selection([("text", "p1_b1")])
    page._multi_selected_items = [("text", "p1_b1")]
    st.selected_element_kind, st.selected_element_id = "text", "p1_b1"
    assert not page.move_selected_to_previous_page(interactive=False).ok
    win.close()


def test_full_page_preview_window_batch_delete_and_move(qtbot, container, monkeypatch) -> None:
    from ui.windows.full_page_preview_window import FullPagePreviewWindow

    monkeypatch.setattr(
        "ui.windows.full_page_preview_window.confirm_destructive_action",
        lambda *args, **kwargs: True,
    )
    st = _build_three_page_doc(container)
    win = FullPagePreviewWindow(container)
    qtbot.addWidget(win)
    sel = [("text", "p2_b2"), ("text", "p2_b4")]
    win.canvas.set_multi_selection(sel)
    win._multi_selected_items = list(sel)
    st.selected_element_kind, st.selected_element_id = "text", "p2_b4"

    win._move_selected_prev()
    assert "p2_b2" in [tb.id for tb in st.drawing_document.pages[0].text_blocks]
    assert "p2_b4" in [tb.id for tb in st.drawing_document.pages[0].text_blocks]
    assert "p2_b2" not in [tb.id for tb in st.drawing_document.pages[1].text_blocks]
    assert win._multi_selected_items == []

    # Now batch delete both on page 1
    win.canvas.set_multi_selection(sel)
    win._multi_selected_items = list(sel)
    st.selected_page_index = 0
    win.delete_selected()
    assert [tb.id for tb in st.drawing_document.pages[0].text_blocks] == ["p1_b1"]
    assert win._multi_selected_items == []
    win.close()
