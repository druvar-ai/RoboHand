"""Regression tests for compact project serialization, autosave recovery, and multipass stability."""

from __future__ import annotations

import json

from core.diagram.diagram_models import DrawingDocument
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.printer.multipass import build_multipass_plan


def test_save_and_reopen_excludes_duplicate_flat_strokes_and_rebuilds_on_load(container) -> None:
    st = container.project_manager.create_project("CompactSaveStability")
    container.active_state = st
    pc = PageConfig(preset="A5", margin_left_mm=0.0, is_confirmed=True)
    traj = HandwritingSynthesizer().synthesize("Hello, my name is significance lowercase.", config=SynthesisConfig.from_page_config(pc))
    doc = DrawingDocument.from_document_trajectories(traj)
    st.document_text = "Hello, my name is significance lowercase."
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()

    container.project_manager.save_project(st)
    dd_path = st.project_dir / "drawing_document.json"
    assert dd_path.exists()
    # Redundant trajectories.json is skipped when drawing_document.json exists
    assert not (st.project_dir / "trajectories.json").exists()

    raw = json.loads(dd_path.read_text(encoding="utf-8"))
    assert "handwriting_strokes" not in raw["pages"][0]
    assert "diagram_strokes" not in raw["pages"][0]

    reopened = container.project_manager.open_project(st.project_id)
    assert reopened.drawing_document is not None
    assert reopened.trajectories is not None
    assert len(reopened.drawing_document.pages[0].handwriting_strokes) == len(doc.pages[0].handwriting_strokes)
    assert [s.word_id for s in reopened.trajectories.pages[0].strokes] == [
        s.word_id for s in st.trajectories.pages[0].strokes
    ]


def test_autosave_and_recover_rebuilds_flat_strokes(container) -> None:
    st = container.active_state
    pc = PageConfig(preset="A5", margin_left_mm=0.0, is_confirmed=True)
    traj = HandwritingSynthesizer().synthesize("Autosave check significance", config=SynthesisConfig.from_page_config(pc))
    doc = DrawingDocument.from_document_trajectories(traj)
    st.document_text = "Autosave check significance"
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()

    target = container.project_manager.write_autosave(st)
    assert target is not None and target.exists()
    raw = json.loads(target.read_text(encoding="utf-8"))
    assert "handwriting_strokes" not in raw["drawing_document"]["pages"][0]

    recovered = container.project_manager.recover_autosave()
    assert recovered is not None
    assert recovered.drawing_document is not None
    assert len(recovered.drawing_document.pages[0].handwriting_strokes) == len(doc.pages[0].handwriting_strokes)
    assert recovered.trajectories is not None


def test_multipass_terminates_cleanly_with_word_buckets(container) -> None:
    pc = PageConfig(preset="Assignment Notebook", margin_left_mm=0.0, is_confirmed=True)
    txt = "\n".join(f"Line {i:02d}: Hello significance lowercase." for i in range(1, 25))
    traj = HandwritingSynthesizer().synthesize(txt, config=SynthesisConfig.from_page_config(pc))
    plan = build_multipass_plan(traj, container.active_state.active_machine, orientation="portrait")
    assert len(plan.passes) >= 1
    assert plan.total_planned_strokes >= plan.total_source_strokes
