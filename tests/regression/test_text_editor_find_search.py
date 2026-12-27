"""Regression tests for Text Editor full-document Find/Search (Ctrl+Shift+F)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent

from ui.pages.text_editor_page import TextEditorPage


def _make_page(qtbot, container, text: str) -> TextEditorPage:
    page = TextEditorPage(container)
    qtbot.addWidget(page)
    page.show()
    page.text_edit.setPlainText(text)
    container.active_state.dirty = False
    return page


def test_a_shortcut_open_focus_no_duplicate_and_escape_close(qtbot, container) -> None:
    """Test A: open_search shows/focuses Find bar without duplicates; Escape closes and clears."""
    page = _make_page(qtbot, container, "Hello my name is Druv.")
    assert page._find_bar.isVisible() is False
    assert page._shortcut_find.key().toString() == "Ctrl+Shift+F"

    page.open_search()
    assert page._find_bar.isVisible() is True
    first_bar = page._find_bar

    # Repeated invocation reuses exact same bar
    page.open_search()
    assert page._find_bar is first_bar
    assert page._find_bar.isVisible() is True

    page.search_input.setText("Hello")
    assert page.search_count_label.text() == "1 of 1"
    assert len(page.text_edit.extraSelections()) == 1

    # Escape closes bar & clears highlights
    esc = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    assert page.eventFilter(page.search_input, esc) is True
    assert page._find_bar.isVisible() is False
    assert len(page.text_edit.extraSelections()) == 0


def test_b_multiple_matches(qtbot, container) -> None:
    """Test B: 'Hello my name is Druv. Hello again.' -> 2 matches for 'Hello'."""
    page = _make_page(qtbot, container, "Hello my name is Druv. Hello again.")
    page.open_search()
    page.search_input.setText("Hello")
    assert len(page._search_matches) == 2
    assert page.search_count_label.text() == "1 of 2"
    assert len(page.text_edit.extraSelections()) == 2


def test_c_case_insensitive_search(qtbot, container) -> None:
    """Test C: 'Hello hello HELLO' with query 'hello' -> 3 matches."""
    page = _make_page(qtbot, container, "Hello hello HELLO")
    page.open_search()
    page.search_input.setText("hello")
    assert len(page._search_matches) == 3
    assert page.search_count_label.text() == "1 of 3"


def test_d_navigation_and_wrapping(qtbot, container) -> None:
    """Test D: Next/Previous, Enter/Shift+Enter, and wrap-around at both ends."""
    page = _make_page(qtbot, container, "AI one AI two AI three")
    page.open_search()
    page.search_input.setText("AI")
    assert page.search_count_label.text() == "1 of 3"

    page.search_next_btn.click()
    assert page.search_count_label.text() == "2 of 3"

    # Enter -> Next
    ret = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
    assert page.eventFilter(page.search_input, ret) is True
    assert page.search_count_label.text() == "3 of 3"

    # Wrap forward: 3 -> 1
    page.find_next()
    assert page.search_count_label.text() == "1 of 3"

    # Shift+Enter wrap backward: 1 -> 3
    sret = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert page.eventFilter(page.search_input, sret) is True
    assert page.search_count_label.text() == "3 of 3"

    page.search_prev_btn.click()
    assert page.search_count_label.text() == "2 of 3"


def test_e_no_matches_state(qtbot, container) -> None:
    """Test E: Nonexistent query displays '0 of 0' and disables navigation safely."""
    page = _make_page(qtbot, container, "Hello world")
    page.open_search()
    page.search_input.setText("nonexistent_xyz")
    assert page.search_count_label.text() == "0 of 0"
    assert page.search_prev_btn.isEnabled() is False
    assert page.search_next_btn.isEnabled() is False
    assert len(page.text_edit.extraSelections()) == 0
    page.find_next()
    page.find_previous()
    assert page.search_count_label.text() == "0 of 0"


def test_f_multipage_and_offscreen_search(qtbot, container) -> None:
    """Test F: Search finds matches across many paragraphs and form-feed pages."""
    text = "\n".join(f"Paragraph {i} filler line" for i in range(60)) + "\fFinal TARGET_TOKEN page"
    page = _make_page(qtbot, container, text)
    page.open_search()
    page.search_input.setText("TARGET_TOKEN")
    assert len(page._search_matches) == 1
    assert page.search_count_label.text() == "1 of 1"
    s, e = page._search_matches[0]
    assert text[s:e] == "TARGET_TOKEN"


def test_g_special_characters_literal_no_regex_error(qtbot, container) -> None:
    """Test G: Punctuation, regex metacharacters, brackets, and symbols match literally."""
    doc = "Hello, world! Cost [a+b]*(c) = $5.00? Hello, again."
    page = _make_page(qtbot, container, doc)
    page.open_search()
    page.search_input.setText("Hello,")
    assert len(page._search_matches) == 2

    page.search_input.setText("[a+b]*(c)")
    assert len(page._search_matches) == 1
    assert page.search_count_label.text() == "1 of 1"

    page.search_input.setText("")
    assert len(page._search_matches) == 0
    assert len(page.text_edit.extraSelections()) == 0


def test_h_live_document_edits_update_matches(qtbot, container) -> None:
    """Test H: Editing document while search bar is open recalculates match count and positions."""
    page = _make_page(qtbot, container, "alpha beta alpha")
    page.open_search()
    page.search_input.setText("alpha")
    assert page.search_count_label.text() == "1 of 2"

    # Insert new text before first match
    page.text_edit.setPlainText("PREFIX alpha beta alpha gamma alpha")
    assert len(page._search_matches) == 3
    assert page._search_matches[0][0] == 7  # shifted after "PREFIX "

    # Delete all matches
    page.text_edit.setPlainText("beta gamma")
    assert page.search_count_label.text() == "0 of 0"
    assert len(page.text_edit.extraSelections()) == 0


def test_i_non_destructive_highlighting_and_undo_and_dirty(qtbot, container) -> None:
    """Test I: Searching never alters text, undo stack, or dirty flag."""
    orig = "Hello my name is Druv. I am studying AI and ML. Hello again!"
    page = _make_page(qtbot, container, orig)
    assert container.active_state.dirty is False
    undo_avail_before = page.text_edit.document().isUndoAvailable()

    page.open_search()
    page.search_input.setText("Hello")
    page.find_next()
    page.find_previous()
    page.close_search()

    assert page.text_edit.toPlainText() == orig
    assert container.active_state.dirty is False
    assert page.text_edit.document().isUndoAvailable() == undo_avail_before
    assert len(page.text_edit.extraSelections()) == 0


def test_j_long_document_navigation_centers_match_without_extreme_jump(qtbot, container) -> None:
    """Test J: Navigating to matches in a 200-line doc moves scrollbar smoothly to the match (not min/max)."""
    lines = [f"Line {i:03d}: ordinary filler text for scrolling check" for i in range(200)]
    lines[100] = "Line 100: NEEDLE_MID marker here"
    lines[150] = "Line 150: NEEDLE_MID second marker"
    lines[195] = "Line 195: NEEDLE_MID near bottom"
    page = _make_page(qtbot, container, "\n".join(lines))
    page.resize(900, 420)
    qtbot.waitExposed(page)

    page.open_search()
    page.search_input.setText("NEEDLE_MID")
    sb = page.text_edit.verticalScrollBar()
    assert sb.maximum() > 20, "Document must be scrollable for this regression test"

    # Match 1 is at line 100 (middle of doc) — MUST NOT slam to 0 or maximum()
    assert page.search_count_label.text() == "1 of 3"
    assert page.text_edit.textCursor().selectedText() == "NEEDLE_MID"
    val_1 = sb.value()
    assert sb.minimum() < val_1 < sb.maximum(), f"Match 1 slammed scrollbar: val={val_1}, range=[{sb.minimum()}, {sb.maximum()}]"
    rect_1 = page.text_edit.cursorRect(page.text_edit.textCursor())
    assert 0 <= rect_1.top() <= page.text_edit.viewport().height()

    # Enter advances to Match 2 (line 150) — scrollbar advances downward accurately
    ret = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
    assert page.eventFilter(page.search_input, ret) is True
    assert page.search_count_label.text() == "2 of 3"
    val_2 = sb.value()
    assert val_1 < val_2 <= sb.maximum()
    rect_2 = page.text_edit.cursorRect(page.text_edit.textCursor())
    assert 0 <= rect_2.top() <= page.text_edit.viewport().height()

    # Shift+Enter navigates back to Match 1 (line 100)
    sret = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    assert page.eventFilter(page.search_input, sret) is True
    assert page.search_count_label.text() == "1 of 3"
    assert sb.value() == val_1
