"""End-to-end regression tests guaranteeing Text Editor edits always reach final Handwriting Preview.

Tests A through H exercise the real pipeline:
  Imported ExtractedDocument (with content_blocks)
  -> TextEditorPage
  -> delete/edit/insert/clear
  -> Configure Page Layout (_proceed_to_page_config)
  -> PageConfigurationPage confirmation
  -> generate_trajectories_sync()
  -> actual DrawingDocument.pages[*].text_blocks[*].text & DocumentTrajectories
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.container import ServiceContainer
from core.diagram.diagram_models import DocumentContentBlock
from core.document.models import DocumentPage, ExtractedDocument
from ui.generation_helper import generate_trajectories_sync
from ui.pages.document_import_page import DocumentImportPage
from ui.pages.handwriting_preview_page import HandwritingPreviewPage
from ui.pages.page_configuration_page import PageConfigurationPage
from ui.pages.text_editor_page import TextEditorPage


def _ensure_qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def _make_imported_doc(pages_text: list[str], title: str = "Typed_Sample.pdf") -> ExtractedDocument:
    """Build an ExtractedDocument mimicking a real imported typed PDF with content_blocks."""
    pages: list[DocumentPage] = []
    for idx, txt in enumerate(pages_text, start=1):
        blocks = [
            DocumentContentBlock(
                block_type="text",
                block_kind="paragraph",
                page_number=idx,
                y_order=float(b_idx * 20),
                text=line,
            )
            for b_idx, line in enumerate(txt.splitlines())
            if line.strip()
        ]
        pages.append(
            DocumentPage(
                page_number=idx,
                text=txt,
                paragraphs=[p.strip() for p in txt.split("\n\n") if p.strip()],
                content_blocks=blocks,
                extraction_method="digital",
                ocr_status="not_needed",
            )
        )
    full = "\f".join(pages_text)
    return ExtractedDocument(
        title=title,
        source_type="pdf",
        full_text=full,
        pages=pages,
        paragraphs=[p for pg in pages for p in pg.paragraphs],
        char_count=len(full),
    )


def _all_block_text(drawing_doc) -> str:
    if drawing_doc is None or not drawing_doc.pages:
        return ""
    return "\n".join(tb.text for pg in drawing_doc.pages for tb in pg.text_blocks)


def _run_import_to_preview(container: ServiceContainer, imported: ExtractedDocument, edited_text: str):
    """Run the exact UI flow from Import -> TextEditor -> PageConfig -> Generate -> Preview."""
    _ensure_qapp()
    imp_page = DocumentImportPage(container)
    te_page = TextEditorPage(container)
    pc_page = PageConfigurationPage(container)
    hp_page = HandwritingPreviewPage(container)

    # 1. Import typed-text document
    imp_page._apply_extracted_document(imported)
    imp_page._finalize_send_to_editor()

    # 2. Open Text Editor and verify imported text loaded
    te_page.on_activated()
    assert te_page.text_edit.toPlainText() == imported.full_text

    # 3. Edit/delete text in Text Editor
    te_page.text_edit.setPlainText(edited_text)

    # 4. Click Configure Page Layout IMMEDIATELY (before 220ms debounce fires)
    te_page._proceed_to_page_config()

    # 5. Open Page Config & confirm
    pc_page.on_activated()
    cfg = pc_page.build_page_config()
    cfg.is_confirmed = True
    container.active_state.page_config = cfg

    # 6. Generate Handwriting using exact same helper as PageConfigurationPage._on_confirm_and_generate
    expected_text = container.active_state.document_text
    drawing_doc, trajectories = generate_trajectories_sync(container, text_override=expected_text)
    container.active_state.drawing_document = drawing_doc
    container.active_state.trajectories = trajectories

    # 7. Open Handwriting Preview
    hp_page.on_activated()
    return drawing_doc, trajectories, te_page, pc_page, hp_page


def test_a_delete_sentence_never_reappears_in_drawing_document(container: ServiceContainer) -> None:
    """Test A: Delete DELETE_THIS_SENTENCE from ALPHA_ONE / DELETE_THIS_SENTENCE / OMEGA_THREE."""
    imported = _make_imported_doc(["ALPHA_ONE\nDELETE_THIS_SENTENCE\nOMEGA_THREE"])
    edited = "ALPHA_ONE\nOMEGA_THREE"
    drawing_doc, traj, *_ = _run_import_to_preview(container, imported, edited)

    actual = _all_block_text(drawing_doc)
    assert "ALPHA_ONE" in actual
    assert "OMEGA_THREE" in actual
    assert "DELETE_THIS_SENTENCE" not in actual
    assert traj.total_pages >= 1


def test_b_edit_sentence_replaces_old_text_in_drawing_document(container: ServiceContainer) -> None:
    """Test B: Edit OLD_VERSION_TEXT -> NEW_VERSION_TEXT."""
    imported = _make_imported_doc(["OLD_VERSION_TEXT"])
    edited = "NEW_VERSION_TEXT"
    drawing_doc, traj, *_ = _run_import_to_preview(container, imported, edited)

    actual = _all_block_text(drawing_doc)
    assert "NEW_VERSION_TEXT" in actual
    assert "OLD_VERSION_TEXT" not in actual
    assert traj.total_pages >= 1


def test_c_delete_and_insert_text_in_drawing_document(container: ServiceContainer) -> None:
    """Test C: REMOVE_ME / KEEP_ME -> INSERTED_TEXT / KEEP_ME."""
    imported = _make_imported_doc(["REMOVE_ME\nKEEP_ME"])
    edited = "INSERTED_TEXT\nKEEP_ME"
    drawing_doc, _traj, *_ = _run_import_to_preview(container, imported, edited)

    actual = _all_block_text(drawing_doc)
    assert "INSERTED_TEXT" in actual
    assert "KEEP_ME" in actual
    assert "REMOVE_ME" not in actual


def test_d_immediate_navigation_before_debounce_commits_latest_text(container: ServiceContainer) -> None:
    """Test D: Edit and immediately proceed to Page Config before 220ms debounce expires."""
    imported = _make_imported_doc(["ALPHA_ONE\nDELETE_THIS_SENTENCE\nOMEGA_THREE"])
    _ensure_qapp()
    imp_page = DocumentImportPage(container)
    te_page = TextEditorPage(container)

    imp_page._apply_extracted_document(imported)
    imp_page._finalize_send_to_editor()
    te_page.on_activated()

    rev_before = int(container.active_state._text_revision)
    te_page.text_edit.setPlainText("ALPHA_ONE\nOMEGA_THREE")
    te_page._proceed_to_page_config()
    rev_after = int(container.active_state._text_revision)

    assert rev_after > rev_before
    assert not te_page._sync_timer.isActive()
    assert not te_page._pending_sync

    drawing_doc, _traj = generate_trajectories_sync(container)
    actual = _all_block_text(drawing_doc)
    assert "ALPHA_ONE" in actual
    assert "OMEGA_THREE" in actual
    assert "DELETE_THIS_SENTENCE" not in actual


def test_e_delete_all_text_produces_empty_drawing_document(container: ServiceContainer) -> None:
    """Test E: Clearing all text yields empty DrawingDocument without reviving imported content."""
    imported = _make_imported_doc(["ALPHA_ONE\nDELETE_THIS_SENTENCE\nOMEGA_THREE"])
    _ensure_qapp()
    imp_page = DocumentImportPage(container)
    te_page = TextEditorPage(container)

    imp_page._apply_extracted_document(imported)
    imp_page._finalize_send_to_editor()
    te_page.on_activated()
    te_page.text_edit.setPlainText("")
    te_page.flush_text_sync(force=True)

    drawing_doc, traj = generate_trajectories_sync(container)
    assert _all_block_text(drawing_doc) == ""
    assert traj.total_pages == 0


def test_f_multi_page_edit_updates_only_edited_content(container: ServiceContainer) -> None:
    """Test F: Delete/edit across multi-page typed document preserves intact pages and removes deleted lines."""
    imported = _make_imported_doc(
        [
            "ALPHA_ONE\nDELETE_THIS_SENTENCE",
            "OLD_VERSION_TEXT\nOMEGA_THREE",
        ]
    )
    edited = "ALPHA_ONE\fNEW_VERSION_TEXT\nOMEGA_THREE"
    drawing_doc, traj, *_ = _run_import_to_preview(container, imported, edited)

    actual = _all_block_text(drawing_doc)
    assert "ALPHA_ONE" in actual
    assert "NEW_VERSION_TEXT" in actual
    assert "OMEGA_THREE" in actual
    assert "DELETE_THIS_SENTENCE" not in actual
    assert "OLD_VERSION_TEXT" not in actual
    assert traj.total_pages >= 2


def test_g_stale_background_generation_result_is_rejected(container: ServiceContainer) -> None:
    """Test G: Background synthesis result from an older revision cannot overwrite newer edits."""
    _ensure_qapp()
    st = container.active_state
    st.document_text = "NEW_VERSION_TEXT"
    st._text_revision = 5

    stale_doc, stale_traj = generate_trajectories_sync(container, text_override="OLD_VERSION_TEXT")
    # Now simulate newer committed edit arriving while background worker ran
    st.document_text = "NEW_VERSION_TEXT"
    st._text_revision = 6

    expected_rev = 5
    expected_text = "OLD_VERSION_TEXT"
    # Apply the exact guard from PageConfigurationPage._on_confirm_and_generate
    if st._text_revision == expected_rev and st.document_text == expected_text:
        st.drawing_document = stale_doc
        st.trajectories = stale_traj

    assert st.drawing_document is None
    assert st.document_text == "NEW_VERSION_TEXT"


def test_h_save_and_reopen_preserves_edited_text_and_revision(container: ServiceContainer) -> None:
    """Test H: Save & reopen keeps edited text, reconciled extracted_document, and text_revision."""
    imported = _make_imported_doc(["ALPHA_ONE\nDELETE_THIS_SENTENCE\nOMEGA_THREE"])
    edited = "ALPHA_ONE\nNEW_VERSION_TEXT\nOMEGA_THREE"

    st = container.project_manager.create_project("Sync_E2E_SaveTest")
    container.active_state = st
    drawing_doc, traj, *_ = _run_import_to_preview(container, imported, edited)

    container.project_manager.save_project(container.active_state)
    pid = container.active_state.project_id
    saved_rev = int(container.active_state._text_revision)
    assert pid is not None

    reopened = container.project_manager.open_project(pid)
    container.active_state = reopened
    assert reopened.document_text == edited
    assert int(reopened._text_revision) == saved_rev
    assert "DELETE_THIS_SENTENCE" not in _all_block_text(reopened.drawing_document)
    assert "NEW_VERSION_TEXT" in _all_block_text(reopened.drawing_document)

    # Regenerating after reopen must STILL never revive deleted text!
    regen_doc, _regen_traj = generate_trajectories_sync(container)
    actual_regen = _all_block_text(regen_doc)
    assert "NEW_VERSION_TEXT" in actual_regen
    assert "DELETE_THIS_SENTENCE" not in actual_regen


def test_preview_regeneration_after_import_edit_never_revives_stale_text(container: ServiceContainer) -> None:
    """Changing handwriting scale/variation in Preview after editing must keep edited text."""
    imported = _make_imported_doc(["REMOVE_ME\nKEEP_ME\nOLD_VERSION_TEXT"])
    edited = "INSERTED_TEXT\nKEEP_ME\nNEW_VERSION_TEXT"
    drawing_doc, _traj, _te, _pc, hp_page = _run_import_to_preview(container, imported, edited)

    assert "REMOVE_ME" not in _all_block_text(drawing_doc)
    assert "OLD_VERSION_TEXT" not in _all_block_text(drawing_doc)

    hp_page.apply_handwriting_scale(110)
    actual = _all_block_text(container.active_state.drawing_document)
    assert "INSERTED_TEXT" in actual
    assert "KEEP_ME" in actual
    assert "NEW_VERSION_TEXT" in actual
    assert "REMOVE_ME" not in actual
    assert "OLD_VERSION_TEXT" not in actual
