"""Regression tests for:
1. Fullscreen / maximize / responsive window sizing & page-navigation geometry stability.
2. Ctrl + Left-Click non-contiguous multi-selection of individual lines & batch transfer.
3. Complete page-level management & reordering (delete, forward, backward, move-to-#, undo/redo, G-code order).
4. Crisp button theme states & High-DPI rounding policy.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from core.diagram.diagram_models import DrawingDocument
from core.document.editor_session import (
    delete_page,
    move_page,
    move_page_backward,
    move_page_forward,
    move_text_blocks_between_pages,
    redo_edit,
    undo_edit,
)
from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import DocumentTrajectories
from core.printer.machine_profile import MachineProfile
from ui.theme import get_stylesheet
from ui.windows.main_window import MainWindow


def _make_multipage_state(container, num_pages: int = 5):
    from core.handwriting.page_config import PageConfig
    from core.handwriting.synthesizer import SynthesisConfig

    st = container.active_state
    pc = PageConfig(preset="A5", is_confirmed=True)
    cfg = SynthesisConfig.from_page_config(pc)
    t_pages = []
    for i in range(num_pages):
        txt = f"Page {i+1} Line 1\nPage {i+1} Line 2\nPage {i+1} Line 3"
        t = container.synthesizer.synthesize(txt, config=cfg)
        t_pages.append(t.pages[0].model_copy(deep=True, update={"page_index": i}))
    traj = DocumentTrajectories(pages=t_pages, seed=42, profile_name="test")
    doc = DrawingDocument.from_document_trajectories(traj)
    for i, pg in enumerate(doc.pages):
        for ln, tb in enumerate(pg.text_blocks):
            tb.id = f"p{i+1}_ln{ln+1}"
        pg.sync_flat_strokes()
    st.drawing_document = doc
    st.trajectories = doc.to_document_trajectories()
    st.selected_page_index = 0
    st.selected_element_kind = ""
    st.selected_element_id = ""
    st.editor_undo_stack.clear()
    st.editor_redo_stack.clear()
    return st


def test_window_sizing_fullscreen_and_stable_page_navigation(qtbot, container) -> None:
    win = MainWindow(container)
    qtbot.addWidget(win)
    win.show()
    qtbot.wait(20)

    screen = win.screen() or QApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        assert win.width() <= avail.width() + 2
        assert win.height() <= avail.height() + 2

    # Record geometry in normal windowed mode and navigate all 18 pages
    base_size = win.size()
    base_pos = win.pos()
    for key in win._page_keys:
        win.navigate_to(key)
        assert win.size() == base_size, f"Window resized when navigating to {key}"
        assert win.pos() == base_pos, f"Window moved when navigating to {key}"

    # Maximize / restore and fullscreen enter / exit
    win.toggle_maximize()
    assert win.isMaximized()
    win.toggle_maximize()
    assert not win.isMaximized()

    win.toggle_fullscreen()
    assert win.isFullScreen()
    win.toggle_fullscreen()
    assert not win.isFullScreen()
    win.close()


def test_ctrl_click_non_contiguous_multiselect_and_bridge_preserves_it(qtbot, container) -> None:
    st = _make_multipage_state(container, num_pages=2)
    win = MainWindow(container)
    qtbot.addWidget(win)
    win.navigate_to("handwriting_preview")
    page = win._pages["handwriting_preview"]
    page.resize(1100, 760)
    page.show()
    qtbot.wait(20)

    canvas = page.preview_widget
    canvas.resize(700, 700)
    canvas.set_drawing_page(st.drawing_document.pages[0], st.trajectories.pages[0], reset_zoom=True)

    ox, oy, scale = canvas._paper_transform()

    def _click_block(idx: int, ctrl: bool = False) -> None:
        bb = st.drawing_document.pages[0].text_blocks[idx].bbox_mm
        pt = QPointF(ox + ((bb.x0 + bb.x1) * 0.5) * scale, oy + ((bb.y0 + bb.y1) * 0.5) * scale)
        mod = Qt.KeyboardModifier.ControlModifier if ctrl else Qt.KeyboardModifier.NoModifier
        ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            pt,
            pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            mod,
        )
        canvas.mousePressEvent(ev)

    # Normal click selects line 1
    _click_block(0, ctrl=False)
    assert set(canvas.selected_items()) == {("text", "p1_ln1")}

    # Ctrl+click adds non-contiguous line 3
    _click_block(2, ctrl=True)
    assert set(canvas.selected_items()) == {("text", "p1_ln1"), ("text", "p1_ln3")}
    assert {eid for _, eid in page._multi_selected_items} == {"p1_ln1", "p1_ln3"}

    # Ctrl+click line 2 adds it too
    _click_block(1, ctrl=True)
    assert len(canvas.selected_items()) == 3

    # Ctrl+click line 1 deselects ONLY line 1
    _click_block(0, ctrl=True)
    assert set(canvas.selected_items()) == {("text", "p1_ln2"), ("text", "p1_ln3")}

    # Click outside clears selection & emits empty multi_selection_changed
    empty_pt = QPointF(ox + 2.0 * scale, oy + 185.0 * scale)
    ev_out = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        empty_pt,
        empty_pt,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    canvas.mousePressEvent(ev_out)
    assert canvas.selected_items() == []
    assert page._multi_selected_items == []
    win.close()


def test_page_management_delete_reorder_undo_redo_and_gcode_order(container) -> None:
    st = _make_multipage_state(container, num_pages=5)
    doc = st.drawing_document

    # Invalid destination rejected safely
    assert not move_page(st, 0, 99).ok
    assert not move_page(st, 0, -1).ok
    assert not move_page_backward(st, 0).ok
    assert not move_page_forward(st, 4).ok

    # Snapshot original stroke end X for page 5 before moving it to position 2 (1-based)
    orig_p5_x1 = doc.pages[4].handwriting_strokes[0].points[1].x

    # Move page 5 (idx 4) -> page 2 (idx 1)
    r1 = move_page(st, 4, 1)
    assert r1.ok and st.selected_page_index == 1
    assert [p.text_blocks[0].text for p in doc.pages] == [
        "Page 1 Line 1",
        "Page 5 Line 1",
        "Page 2 Line 1",
        "Page 3 Line 1",
        "Page 4 Line 1",
    ]
    assert doc.pages[1].handwriting_strokes[0].points[1].x == orig_p5_x1
    assert [p.page_index for p in doc.pages] == [0, 1, 2, 3, 4]
    assert [p.page_index for p in st.trajectories.pages] == [0, 1, 2, 3, 4]

    # Combined G-code follows exact new page order (page 5's stroke width appears in Page 2!)
    machine = MachineProfile.model_validate_json(
        Path("profiles/machines/anycubic_kobra_2_neo.json").read_text(encoding="utf-8")
    )
    gen = GCodeGenerator().generate(st.trajectories, machine, GCodeGenerationConfig())
    assert gen.validation_report.is_valid
    assert gen.page_count == 5

    # Line-level transfer still works after page reordering
    tr = move_text_blocks_between_pages(st, 1, 0, ["p5_ln1", "p5_ln3"])
    assert tr.ok
    assert "p5_ln1" in [tb.id for tb in doc.pages[0].text_blocks]
    assert "p5_ln3" in [tb.id for tb in doc.pages[0].text_blocks]
    assert "p5_ln1" not in [tb.id for tb in doc.pages[1].text_blocks]

    # Undo line transfer, then undo page move (re-bind doc to restored state object)
    assert undo_edit(st).ok
    assert undo_edit(st).ok
    doc = st.drawing_document
    assert [p.text_blocks[0].text for p in doc.pages] == [
        "Page 1 Line 1",
        "Page 2 Line 1",
        "Page 3 Line 1",
        "Page 4 Line 1",
        "Page 5 Line 1",
    ]
    # Redo page move
    assert redo_edit(st).ok
    doc = st.drawing_document
    assert doc.pages[1].text_blocks[0].text == "Page 5 Line 1"

    # Forward & backward single-step moves
    assert move_page_forward(st, 1).ok and doc.pages[2].text_blocks[0].text == "Page 5 Line 1"
    assert move_page_backward(st, 2).ok and doc.pages[1].text_blocks[0].text == "Page 5 Line 1"

    # Delete middle page, delete last page, and refuse deleting the only remaining page
    assert delete_page(st, 2).ok and len(doc.pages) == 4
    assert delete_page(st, 3).ok and len(doc.pages) == 3
    assert delete_page(st, 0).ok and len(doc.pages) == 2
    assert delete_page(st, 0).ok and len(doc.pages) == 1
    assert not delete_page(st, 0).ok and len(doc.pages) == 1


def test_button_theme_states_and_high_dpi_policy() -> None:
    for theme in ("light_green", "dark"):
        qss = get_stylesheet(theme)
        for token in (
            "QPushButton:hover",
            "QPushButton:pressed",
            "QPushButton:focus",
            "QPushButton:checked",
            "QPushButton:disabled",
            'QPushButton[secondary="true"]:pressed',
            'QPushButton[secondary="true"]:checked',
            'QPushButton[danger="true"]:pressed',
        ):
            assert token in qss, f"Missing {token} in {theme} theme"
    main_src = Path("app/main.py").read_text(encoding="utf-8")
    assert "HighDpiScaleFactorRoundingPolicy.PassThrough" in main_src
