"""Regression tests for real-time synchronization between Text Editor and DrawingDocument."""

from __future__ import annotations

import time
from pathlib import Path

from core.diagram.diagram_models import DrawingDocument
from core.document.editor_session import redo_edit, undo_edit
from core.document.text_sync import sync_document_text_to_drawing
from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import DocumentTrajectories
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile
from ui.windows.main_window import MainWindow


def _make_synced_state(container, text: str):
    st = container.active_state
    pc = PageConfig(preset="A5", is_confirmed=True)
    cfg = SynthesisConfig.from_page_config(pc)
    pages_txt = text.split("\f")
    t_pages = []
    for i, ptxt in enumerate(pages_txt):
        t = container.synthesizer.synthesize(ptxt, config=cfg)
        t_pages.append(t.pages[0].model_copy(deep=True, update={"page_index": i}))
    traj = DocumentTrajectories(pages=t_pages, seed=19, profile_name="sync_test")
    doc = DrawingDocument.from_document_trajectories(traj)
    for pi, pg in enumerate(doc.pages):
        for bi, tb in enumerate(pg.text_blocks):
            tb.id = f"p{pi+1}_b{bi+1}"
        pg.sync_flat_strokes()
    st.page_config = pc
    st.synthesis_config = cfg
    st.document_text = text
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    st.selected_page_index = 0
    st.editor_undo_stack.clear()
    st.editor_redo_stack.clear()
    st.gcode_outdated = False
    return st


def test_a_complete_line_deletion_preserves_unaffected_geometry(container) -> None:
    st = _make_synced_state(container, "Question 1\nQuestion 2\nQuestion 3")
    p1 = st.drawing_document.pages[0]
    q1_id, q1_pts = p1.text_blocks[0].id, [p.x for p in p1.text_blocks[0].strokes[0].points]
    q3_id, q3_pts = p1.text_blocks[2].id, [p.x for p in p1.text_blocks[2].strokes[0].points]

    res = sync_document_text_to_drawing(st, "Question 1\nQuestion 3", synthesizer=container.synthesizer)
    assert res.ok and res.changed
    assert res.deleted_count == 1 and res.replaced_count == 0 and res.inserted_count == 0
    assert res.preserved_count == 2

    blocks = st.drawing_document.pages[0].text_blocks
    assert [tb.text for tb in blocks] == ["Question 1", "Question 3"]
    assert blocks[0].id == q1_id
    assert blocks[1].id == q3_id
    assert [p.x for p in blocks[0].strokes[0].points] == q1_pts
    assert [p.x for p in blocks[1].strokes[0].points] == q3_pts
    assert st.dirty is True


def test_b_c_d_e_multi_delete_partial_edit_insert_and_replace(container) -> None:
    st = _make_synced_state(container, "Alpha\nBeta\nGamma\nDelta")

    # Multi-line deletion
    r_del = sync_document_text_to_drawing(st, "Alpha\nDelta", synthesizer=container.synthesizer)
    assert r_del.ok and r_del.deleted_count == 2
    assert [tb.text for tb in st.drawing_document.pages[0].text_blocks] == ["Alpha", "Delta"]

    # Partial-line deletion (keeps stable ID on 1-to-1 replace)
    alpha_id = st.drawing_document.pages[0].text_blocks[0].id
    r_part = sync_document_text_to_drawing(st, "Alp\nDelta", synthesizer=container.synthesizer)
    assert r_part.ok and r_part.replaced_count == 1
    assert st.drawing_document.pages[0].text_blocks[0].id == alpha_id
    assert [tb.text for tb in st.drawing_document.pages[0].text_blocks] == ["Alp", "Delta"]

    # Insertion in middle
    r_ins = sync_document_text_to_drawing(st, "Alp\nInserted Mid\nDelta", synthesizer=container.synthesizer)
    assert r_ins.ok and r_ins.inserted_count == 1
    assert [tb.text for tb in st.drawing_document.pages[0].text_blocks] == ["Alp", "Inserted Mid", "Delta"]

    # Replacement removes old and inserts new with zero duplicates
    r_rep = sync_document_text_to_drawing(st, "Alp\nReplaced Line\nDelta", synthesizer=container.synthesizer)
    assert r_rep.ok and r_rep.replaced_count == 1
    texts = [tb.text for tb in st.drawing_document.pages[0].text_blocks]
    assert texts == ["Alp", "Replaced Line", "Delta"]
    assert len(set(tb.id for tb in st.drawing_document.pages[0].text_blocks)) == 3


def test_f_g_undo_redo_empty_text_and_ui_flush(qtbot, container) -> None:
    st = _make_synced_state(container, "One\nTwo\nThree")
    win = MainWindow(container)
    qtbot.addWidget(win)
    win.navigate_to("text_editor")
    te = win._pages["text_editor"]
    assert te.text_edit.toPlainText() == "One\nTwo\nThree"

    # Simulate deleting line 2 in the Text Editor UI
    te.text_edit.setPlainText("One\nThree")
    te.flush_text_sync()
    assert [tb.text for tb in st.drawing_document.pages[0].text_blocks] == ["One", "Three"]

    # Undo restores deleted handwritten line; redo removes it again
    assert undo_edit(st).ok
    assert [tb.text for tb in st.drawing_document.pages[0].text_blocks] == ["One", "Two", "Three"]
    assert redo_edit(st).ok
    assert [tb.text for tb in st.drawing_document.pages[0].text_blocks] == ["One", "Three"]

    # Empty text clears all handwritten blocks cleanly
    te.text_edit.setPlainText("")
    te.flush_text_sync()
    assert st.drawing_document.pages[0].text_blocks == []
    assert st.drawing_document.pages[0].handwriting_strokes == []
    te.on_activated()
    assert te.text_edit.toPlainText() == ""
    win.close()


def test_h_i_gcode_reflects_deleted_text_and_20_page_sync_is_fast(container) -> None:
    text_20p = "\f".join(f"Page {i+1} Q1\nPage {i+1} Q2\nPage {i+1} Q3" for i in range(20))
    st = _make_synced_state(container, text_20p)

    # Delete Q2 on page 10
    pages_txt = text_20p.split("\f")
    pages_txt[9] = "Page 10 Q1\nPage 10 Q3"
    updated = "\f".join(pages_txt)

    t0 = time.perf_counter()
    res = sync_document_text_to_drawing(st, updated, synthesizer=container.synthesizer)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res.ok and res.changed and res.deleted_count == 1
    assert res.preserved_count == 59
    assert elapsed_ms < 250.0, f"Expected fast targeted sync, got {elapsed_ms:.1f} ms"
    assert [tb.text for tb in st.drawing_document.pages[9].text_blocks] == ["Page 10 Q1", "Page 10 Q3"]

    # Combined G-code generation succeeds with updated trajectories
    machine = MachineProfile.model_validate_json(
        Path("profiles/machines/anycubic_kobra_2_neo.json").read_text(encoding="utf-8")
    )
    gen = GCodeGenerator().generate(st.trajectories, machine, GCodeGenerationConfig())
    assert gen.validation_report.is_valid
    assert gen.page_count == 20
