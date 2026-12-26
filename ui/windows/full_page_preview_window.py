"""Resizable Word-style Editable Full-Page Document Preview & Editor Window."""

from __future__ import annotations

import copy
import uuid
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QMenuBar,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.container import ServiceContainer
from core.diagram.diagram_models import (
    BBox,
    DetectedDiagram,
    DrawingDiagramBlock,
    DrawingImageBlock,
    DrawingSeparatorBlock,
    DrawingTableBlock,
    DrawingTextBlock,
    TextBlockKind,
)
from core.document.editor_session import (
    DocumentEditResult,
    _create_blank_page_from_config,
    _find_non_overlapping_slot,
    _push_undo,
    _sync_state_after_edit,
    delete_element,
    delete_elements,
    duplicate_element,
    ensure_drawing_document,
    insert_library_diagram_into_page,
    move_diagram_between_pages,
    move_diagram_block,
    move_element_between_pages,
    move_table_block,
    move_text_block,
    move_text_blocks,
    move_text_blocks_between_pages,
    redo_edit,
    resize_diagram_block,
    resize_table_block,
    shrink_element_to_fit_page,
    undo_edit,
    update_table_structure,
)
from core.document.semantic_document import build_semantic_document, export_semantic_file
from core.document.semantic_editor import (
    DocumentMatch,
    add_diagram_component,
    apply_block_formatting,
    apply_editor_page_layout,
    crop_or_rotate_image_block,
    delete_page_at_index,
    duplicate_page_at_index,
    edit_diagram_label_inline,
    edit_single_table_cell,
    edit_text_block_with_format,
    ensure_detected_diagram_for_block,
    find_in_document,
    group_diagram_components,
    insert_blank_table,
    insert_horizontal_separator,
    insert_image_on_page,
    insert_new_text_block,
    insert_page_relative,
    insert_starter_diagram,
    merge_table_cell_range,
    merge_text_blocks,
    modify_table_rows_cols,
    move_image_block,
    reflow_document_pages,
    reorder_page_index,
    replace_all_in_document,
    replace_single_match,
    resize_image_block,
    rotate_diagram_block,
    set_element_page_break,
    split_table_merged_cell,
    split_text_block,
    trace_image_to_vectors,
    update_or_delete_diagram_component,
)
from core.handwriting.page_config import PAPER_PRESETS
from core.printer.multipass import build_multipass_plan
from ui.dialogs.confirm_dialog import confirm_destructive_action
from ui.dialogs.diagram_components_dialog import DiagramComponentsDialog
from ui.dialogs.diagram_library_selector_dialog import DiagramLibrarySelectorDialog
from ui.dialogs.find_replace_dialog import FindReplaceDialog
from ui.dialogs.move_to_page_dialog import MoveToPageDialog, prompt_overflow_resolution
from ui.dialogs.project_dialog import NewProjectDialog, OpenProjectDialog
from ui.dialogs.table_editor_dialog import TableEditorDialog
from ui.widgets.page_thumbnail_panel import PageThumbnailNavigator
from ui.widgets.stroke_preview_widget import StrokePreviewWidget


class FullPagePreviewWindow(QWidget):
    """Word-style editable full-page document editor synchronized with handwriting, tables, diagrams, and G-code."""

    save_requested = Signal()

    def __init__(self, container: ServiceContainer, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.container = container
        self._syncing = False
        self._clipboard: tuple[str, Any] | None = None
        self._find_dlg: FindReplaceDialog | None = None
        self._diag_dlg: DiagramComponentsDialog | None = None
        self._find_matches: list[DocumentMatch] = []
        self._find_cursor: int = -1
        self._multi_selected_items: list[tuple[str, str]] = []

        self.setWindowTitle("HandWrite Studio — Full-Page Editable Document Editor")
        self.resize(1160, 840)
        self.setMinimumSize(620, 500)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 4, 8, 6)
        root.setSpacing(6)

        # --- Word-Style Menu Bar (File, Edit, Insert, Format, Layout, View) ---
        self.menu_bar = QMenuBar(self)
        self._build_menus()
        root.addWidget(self.menu_bar)

        # --- Quick Toolbar Row 1: Page, Navigation, Zoom, Undo/Redo, Find, Save ---
        bar = QHBoxLayout()
        bar.setSpacing(5)

        self.page_spin = QSpinBox()
        self.page_spin.setPrefix("Page ")
        self.page_spin.setMinimum(1)
        self.page_spin.valueChanged.connect(self._on_page_spin_changed)

        self.btn_zoom_out = QPushButton("Zoom -")
        self.btn_zoom_out.setProperty("secondary", True)
        self.btn_zoom_out.clicked.connect(self.zoom_out)

        self.btn_zoom_in = QPushButton("Zoom +")
        self.btn_zoom_in.setProperty("secondary", True)
        self.btn_zoom_in.clicked.connect(self.zoom_in)

        self.btn_fit = QPushButton("Fit Page")
        self.btn_fit.setProperty("secondary", True)
        self.btn_fit.clicked.connect(self.fit_to_window)

        self.btn_fit_width = QPushButton("Fit Width")
        self.btn_fit_width.setProperty("secondary", True)
        self.btn_fit_width.clicked.connect(self.fit_to_width)

        self.btn_actual = QPushButton("Actual Size")
        self.btn_actual.setProperty("secondary", True)
        self.btn_actual.clicked.connect(self.actual_size)

        self.zoom_lbl = QLabel("100%")
        self.zoom_lbl.setMinimumWidth(44)

        self.btn_prev_page = QPushButton("← Prev Pg")
        self.btn_prev_page.setProperty("secondary", True)
        self.btn_prev_page.setToolTip("Move to Previous Page — send selected element to preceding page")
        self.btn_prev_page.clicked.connect(self._move_selected_prev)

        self.btn_next_page = QPushButton("Next Pg →")
        self.btn_next_page.setProperty("secondary", True)
        self.btn_next_page.setToolTip("Move to Next Page — send selected element to next page (or create new page)")
        self.btn_next_page.clicked.connect(self._move_selected_next)

        self.btn_move_page = QPushButton("Move to Page...")
        self.btn_move_page.setProperty("secondary", True)
        self.btn_move_page.setToolTip("Move to Page... — choose destination page or create new page")
        self.btn_move_page.clicked.connect(self._prompt_move_selected)

        self.btn_undo = QPushButton("Undo")
        self.btn_undo.setProperty("secondary", True)
        self.btn_undo.setToolTip("Undo last edit (Ctrl+Z)")
        self.btn_undo.clicked.connect(self.undo)

        self.btn_redo = QPushButton("Redo")
        self.btn_redo.setProperty("secondary", True)
        self.btn_redo.setToolTip("Redo edit (Ctrl+Y)")
        self.btn_redo.clicked.connect(self.redo)

        self.btn_find = QPushButton("Find...")
        self.btn_find.setProperty("secondary", True)
        self.btn_find.setToolTip("Find and Replace text across the entire document (Ctrl+F)")
        self.btn_find.clicked.connect(self.open_find_replace)

        self.btn_delete = QPushButton("Delete")
        self.btn_delete.setProperty("danger", True)
        self.btn_delete.setToolTip("Delete selected element after confirmation (Del)")
        self.btn_delete.clicked.connect(self.delete_selected)

        self.btn_save = QPushButton("Save")
        self.btn_save.setToolTip("Save project changes (Ctrl+S)")
        self.btn_save.clicked.connect(self._save_current_project)

        for w in (
            self.page_spin,
            self.btn_prev_page,
            self.btn_next_page,
            self.btn_move_page,
            self.btn_zoom_out,
            self.zoom_lbl,
            self.btn_zoom_in,
            self.btn_fit,
            self.btn_fit_width,
            self.btn_actual,
        ):
            bar.addWidget(w)
        bar.addStretch()
        for w in (
            self.btn_undo,
            self.btn_redo,
            self.btn_find,
            self.btn_delete,
            self.btn_save,
        ):
            bar.addWidget(w)
        root.addLayout(bar)

        # --- Quick Toolbar Row 2: Formatting, Object Editors, View Toggles ---
        fmt_bar = QHBoxLayout()
        fmt_bar.setSpacing(5)

        self.block_kind_combo = QComboBox()
        for label, val in (
            ("Paragraph", "paragraph"),
            ("Heading 1", "heading"),
            ("Subheading", "subheading"),
            ("Numbered List", "numbered_list"),
            ("Bulleted List", "bulleted_list"),
            ("Nested List", "nested_list"),
            ("Indented", "indented"),
            ("Blockquote", "blockquote"),
        ):
            self.block_kind_combo.addItem(label, val)
        self.block_kind_combo.setToolTip("Paragraph or heading style for selected text block")
        self.block_kind_combo.currentIndexChanged.connect(self._on_block_kind_combo_changed)

        self.btn_bold = QPushButton("B")
        self.btn_bold.setCheckable(True)
        self.btn_bold.setProperty("secondary", True)
        self.btn_bold.setMaximumWidth(30)
        self.btn_bold.setToolTip("Bold handwriting emphasis (Ctrl+B)")
        self.btn_bold.clicked.connect(lambda v: self._apply_fmt_update({"bold": v}))

        self.btn_italic = QPushButton("I")
        self.btn_italic.setCheckable(True)
        self.btn_italic.setProperty("secondary", True)
        self.btn_italic.setMaximumWidth(30)
        self.btn_italic.setToolTip("Italic handwriting slant (Ctrl+I)")
        self.btn_italic.clicked.connect(lambda v: self._apply_fmt_update({"italic": v}))

        self.btn_underline = QPushButton("U")
        self.btn_underline.setCheckable(True)
        self.btn_underline.setProperty("secondary", True)
        self.btn_underline.setMaximumWidth(30)
        self.btn_underline.setToolTip("Handwritten underline (Ctrl+U)")
        self.btn_underline.clicked.connect(lambda v: self._apply_fmt_update({"underline": v}))

        self.btn_strike = QPushButton("S")
        self.btn_strike.setCheckable(True)
        self.btn_strike.setProperty("secondary", True)
        self.btn_strike.setMaximumWidth(30)
        self.btn_strike.setToolTip("Strikethrough line")
        self.btn_strike.clicked.connect(lambda v: self._apply_fmt_update({"strikethrough": v}))

        self.font_size_spin = QDoubleSpinBox()
        self.font_size_spin.setRange(2.5, 24.0)
        self.font_size_spin.setSingleStep(0.5)
        self.font_size_spin.setValue(5.8)
        self.font_size_spin.setSuffix(" mm")
        self.font_size_spin.setToolTip("Handwriting size (mm) for selected block")
        self.btn_apply_size = QPushButton("Size")
        self.btn_apply_size.setProperty("secondary", True)
        self.btn_apply_size.clicked.connect(
            lambda: self._apply_fmt_update({"font_size_mm": self.font_size_spin.value()})
        )

        self.align_combo = QComboBox()
        self.align_combo.addItem("Align Left", "left")
        self.align_combo.addItem("Center", "center")
        self.align_combo.addItem("Align Right", "right")
        self.align_combo.currentIndexChanged.connect(self._on_align_changed)

        self.btn_edit_inline = QPushButton("Edit Inline")
        self.btn_edit_inline.setProperty("secondary", True)
        self.btn_edit_inline.setToolTip("Edit selected text block or table cell directly on the page")
        self.btn_edit_inline.clicked.connect(lambda: self.canvas.begin_inline_edit_selected())

        self.btn_insert_lib = QPushButton("Insert Diagram...")
        self.btn_insert_lib.setProperty("secondary", True)
        self.btn_insert_lib.setToolTip("Insert diagram from Diagram Library onto current page")
        self.btn_insert_lib.clicked.connect(self._insert_from_library)

        self.btn_edit_table = QPushButton("Edit Table...")
        self.btn_edit_table.setProperty("secondary", True)
        self.btn_edit_table.setToolTip("Open Table Editor for selected table")
        self.btn_edit_table.clicked.connect(self._edit_selected_table)

        self.btn_edit_diag = QPushButton("Edit Diagram...")
        self.btn_edit_diag.setProperty("secondary", True)
        self.btn_edit_diag.setToolTip("Edit diagram labels, shapes, arrows, grouping, and rotation")
        self.btn_edit_diag.clicked.connect(self.open_diagram_components_editor)

        self.btn_remove_empty_page = QPushButton("Remove Empty Space – Current Page")
        self.btn_remove_empty_page.setProperty("secondary", True)
        self.btn_remove_empty_page.setToolTip("Compact unused vertical space strictly on the current page")
        self.btn_remove_empty_page.clicked.connect(lambda: self._open_empty_space_dialog(scope="current_page"))

        self.btn_remove_empty_space = QPushButton("Remove Empty Space – Entire Document")
        self.btn_remove_empty_space.setProperty("secondary", True)
        self.btn_remove_empty_space.setToolTip("Detect, preview, and selectively remove empty vertical space across all pages")
        self.btn_remove_empty_space.clicked.connect(lambda: self._open_empty_space_dialog(scope="document"))

        self.btn_delete_current_page = QPushButton("Delete Current Page")
        self.btn_delete_current_page.setProperty("danger", True)
        self.btn_delete_current_page.setToolTip("Delete the entire currently selected page (requires confirmation)")
        self.btn_delete_current_page.clicked.connect(self._delete_current_page)

        self.cb_pen_up = QCheckBox("Pen-Up")
        self.cb_pen_up.toggled.connect(lambda v: self.canvas.set_show_pen_up(v))

        self.cb_snap = QCheckBox("Snap")
        self.cb_snap.setChecked(True)
        self.cb_snap.toggled.connect(lambda v: self.canvas.set_snap_enabled(v))

        self.cb_rulers = QCheckBox("Rulers")
        self.cb_rulers.toggled.connect(lambda v: self.canvas.set_show_rulers(v))

        for w in (
            self.block_kind_combo,
            self.btn_bold,
            self.btn_italic,
            self.btn_underline,
            self.btn_strike,
            self.font_size_spin,
            self.btn_apply_size,
            self.align_combo,
            self.btn_edit_inline,
            self.btn_edit_table,
            self.btn_edit_diag,
            self.btn_insert_lib,
        ):
            fmt_bar.addWidget(w)
        fmt_bar.addStretch()
        fmt_bar.addWidget(self.btn_remove_empty_page)
        fmt_bar.addWidget(self.btn_remove_empty_space)
        fmt_bar.addWidget(self.btn_delete_current_page)
        for w in (self.cb_pen_up, self.cb_snap, self.cb_rulers):
            fmt_bar.addWidget(w)
        root.addLayout(fmt_bar)

        # --- Body: Page strip on left + Scrollable full-page interactive canvas on right ---
        body = QHBoxLayout()
        body.setSpacing(10)

        self.page_nav = PageThumbnailNavigator()
        self.page_nav.setFixedWidth(210)
        self.page_nav.page_selected.connect(self._on_page_selected_from_strip)
        self.page_nav.diagram_move_to_page.connect(self._on_move_diagram_to_page)
        body.addWidget(self.page_nav)

        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(False)
        self.scroll_area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.canvas = StrokePreviewWidget(scroll_sized=True)
        self.canvas.set_theme_name(container.config.theme)
        self.canvas.element_selected.connect(self._on_element_selected)
        self.canvas.multi_selection_changed.connect(self._on_multi_selection_changed)
        self.canvas.table_cell_selected.connect(lambda _t, _r, _c: self._update_info_label())
        self.canvas.text_moved.connect(self._on_text_moved)
        self.canvas.table_moved.connect(self._on_table_moved)
        self.canvas.table_resized.connect(self._on_table_resized)
        self.canvas.diagram_moved.connect(self._on_diagram_moved)
        self.canvas.diagram_resized.connect(self._on_diagram_resized)
        self.canvas.diagram_double_clicked.connect(lambda _did: self.open_diagram_components_editor())
        self.canvas.image_moved.connect(self._on_image_moved)
        self.canvas.image_resized.connect(self._on_image_resized)
        self.canvas.inline_text_committed.connect(self._on_inline_text_committed)
        self.canvas.inline_cell_committed.connect(self._on_inline_cell_committed)
        if hasattr(self.canvas, "library_diagram_dropped"):
            self.canvas.library_diagram_dropped.connect(self._insert_library_by_uid)
        self.canvas.request_move_prev_page.connect(self._move_selected_prev)
        self.canvas.request_move_next_page.connect(self._move_selected_next)
        self.canvas.request_move_to_page.connect(self._prompt_move_selected)
        self.canvas.request_duplicate_element.connect(self._duplicate_selected)
        self.canvas.request_delete_element.connect(self.delete_selected)
        self.canvas.zoom_changed.connect(self._on_zoom_changed)
        self.scroll_area.setWidget(self.canvas)
        body.addWidget(self.scroll_area, 1)
        root.addLayout(body, 1)

        # --- Footer Status & Autosave Strip ---
        footer = QHBoxLayout()
        self.info_lbl = QLabel("Click an element to select/drag, double-click text or table cells to edit inline.")
        self.info_lbl.setWordWrap(True)
        self.autosave_lbl = QLabel("Autosave: Ready")
        self.autosave_lbl.setObjectName("MutedText")
        footer.addWidget(self.info_lbl, 1)
        footer.addWidget(self.autosave_lbl)
        root.addLayout(footer)

        # Keyboard Shortcuts
        QShortcut(QKeySequence("Ctrl+Z"), self).activated.connect(self.undo)
        QShortcut(QKeySequence("Ctrl+Y"), self).activated.connect(self.redo)
        QShortcut(QKeySequence("Ctrl+S"), self).activated.connect(self._save_current_project)
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self.open_find_replace)
        QShortcut(QKeySequence("Ctrl+H"), self).activated.connect(self.open_find_replace)
        QShortcut(QKeySequence("Ctrl+C"), self).activated.connect(self.copy_selected)
        QShortcut(QKeySequence("Ctrl+X"), self).activated.connect(self.cut_selected)
        QShortcut(QKeySequence("Ctrl+V"), self).activated.connect(self.paste_clipboard)
        QShortcut(QKeySequence("Ctrl+B"), self).activated.connect(lambda: self.btn_bold.click())
        QShortcut(QKeySequence("Ctrl+I"), self).activated.connect(lambda: self.btn_italic.click())
        QShortcut(QKeySequence("Ctrl+U"), self).activated.connect(lambda: self.btn_underline.click())
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self).activated.connect(self.delete_selected)

        # Periodic Autosave Timer
        self._autosave_timer = QTimer(self)
        interval_ms = max(5000, int(container.config.autosave_interval_sec) * 1000)
        self._autosave_timer.setInterval(interval_ms)
        self._autosave_timer.timeout.connect(self._run_autosave)
        if container.config.autosave_enabled:
            self._autosave_timer.start()

        # Listen to authoritative bridge updates
        bridge = container.editor_bridge
        bridge.document_changed.connect(self.refresh_from_state)
        bridge.selection_changed.connect(self._on_external_selection)
        bridge.page_changed.connect(self._on_external_page_changed)

    # ------------------------------------------------------------------ Menu Bar Construction

    def _build_menus(self) -> None:
        # FILE MENU
        m_file = self.menu_bar.addMenu("File")
        self._add_action(m_file, "New Document...", self._file_new_document)
        self._add_action(m_file, "Open Project...", self._file_open_project)
        self._add_action(m_file, "Save (Ctrl+S)", self._save_current_project)
        self._add_action(m_file, "Save As...", self._file_save_as)
        m_file.addSeparator()
        self._add_action(m_file, "Export PDF (Vector)...", lambda: self._export_document_as("pdf"))
        self._add_action(m_file, "Export Document (Markdown / TXT / JSON)...", lambda: self._export_document_as("doc"))
        self._add_action(m_file, "Check Crash Recovery...", self._prompt_recovery_if_available)

        # EDIT MENU
        m_edit = self.menu_bar.addMenu("Edit")
        self._add_action(m_edit, "Undo (Ctrl+Z)", self.undo)
        self._add_action(m_edit, "Redo (Ctrl+Y)", self.redo)
        m_edit.addSeparator()
        self._add_action(m_edit, "Cut (Ctrl+X)", self.cut_selected)
        self._add_action(m_edit, "Copy (Ctrl+C)", self.copy_selected)
        self._add_action(m_edit, "Paste (Ctrl+V)", self.paste_clipboard)
        self._add_action(m_edit, "Select All Elements on Page", self._select_all_on_page)
        m_edit.addSeparator()
        self._add_action(m_edit, "Find... (Ctrl+F)", self.open_find_replace)
        self._add_action(m_edit, "Find and Replace... (Ctrl+H)", self.open_find_replace)
        m_edit.addSeparator()
        self._add_action(m_edit, "Split Selected Paragraph", self._split_selected_paragraph)
        self._add_action(m_edit, "Merge with Next Paragraph", self._merge_selected_paragraph)

        # INSERT MENU
        m_ins = self.menu_bar.addMenu("Insert")
        self._add_action(m_ins, "Text Box / Paragraph...", lambda: self._insert_text_prompt("paragraph"))
        self._add_action(m_ins, "Heading...", lambda: self._insert_text_prompt("heading"))
        self._add_action(m_ins, "Subheading...", lambda: self._insert_text_prompt("subheading"))
        self._add_action(m_ins, "Numbered List Item...", lambda: self._insert_text_prompt("numbered_list"))
        self._add_action(m_ins, "Bulleted List Item...", lambda: self._insert_text_prompt("bulleted_list"))
        self._add_action(m_ins, "Blockquote...", lambda: self._insert_text_prompt("blockquote"))
        m_ins.addSeparator()
        self._add_action(m_ins, "Table...", self._insert_table_prompt)
        self._add_action(m_ins, "Starter Diagram (Editable)", self._insert_new_diagram)
        self._add_action(m_ins, "Diagram from Library...", self._insert_from_library)
        self._add_action(m_ins, "Image...", self._insert_image_prompt)
        m_ins.addSeparator()
        self._add_action(m_ins, "Page Break (Before Selected Block)", lambda: self._toggle_page_break(True))
        self._add_action(m_ins, "Horizontal Line", self._insert_separator)

        # FORMAT MENU
        m_fmt = self.menu_bar.addMenu("Format")
        self._add_action(m_fmt, "Bold", lambda: self._apply_fmt_update({"bold": True}))
        self._add_action(m_fmt, "Italic", lambda: self._apply_fmt_update({"italic": True}))
        self._add_action(m_fmt, "Underline", lambda: self._apply_fmt_update({"underline": True}))
        self._add_action(m_fmt, "Strikethrough", lambda: self._apply_fmt_update({"strikethrough": True}))
        m_fmt.addSeparator()
        self._add_action(m_fmt, "Line Spacing...", self._prompt_line_spacing)
        self._add_action(m_fmt, "Paragraph Spacing...", self._prompt_para_spacing)
        self._add_action(m_fmt, "Increase Indent (+6 mm)", lambda: self._nudge_indent(6.0))
        self._add_action(m_fmt, "Decrease Indent (-6 mm)", lambda: self._nudge_indent(-6.0))
        self._add_action(m_fmt, "Text Color (Preview)...", self._prompt_text_color)
        m_fmt.addSeparator()
        self._add_action(m_fmt, "Add Table Row", lambda: self._mod_table("add_row"))
        self._add_action(m_fmt, "Delete Table Row", lambda: self._mod_table("del_row"))
        self._add_action(m_fmt, "Add Table Column", lambda: self._mod_table("add_col"))
        self._add_action(m_fmt, "Delete Table Column", lambda: self._mod_table("del_col"))
        self._add_action(m_fmt, "Merge Cells...", self._merge_table_prompt)
        self._add_action(m_fmt, "Split Merged Cell", self._split_selected_table_cell)
        m_fmt.addSeparator()
        self._add_action(m_fmt, "Crop / Rotate Selected Image...", self._crop_rotate_image_prompt)
        self._add_action(m_fmt, "Trace Selected Image to Vectors", lambda: self._trace_selected_image(True))

        # LAYOUT MENU
        m_lay = self.menu_bar.addMenu("Layout")
        m_ps = m_lay.addMenu("Page Size")
        for preset_name in list(PAPER_PRESETS.keys()):
            if preset_name == "Custom":
                continue
            self._add_action(
                m_ps,
                preset_name,
                lambda p=preset_name: self._handle_result(
                    apply_editor_page_layout(self.container.active_state, preset=p, machine=self.container.active_state.active_machine)
                ),
            )
        self._add_action(
            m_lay,
            "Portrait Orientation",
            lambda: self._handle_result(
                apply_editor_page_layout(self.container.active_state, orientation="portrait", machine=self.container.active_state.active_machine)
            ),
        )
        self._add_action(
            m_lay,
            "Landscape Orientation",
            lambda: self._handle_result(
                apply_editor_page_layout(self.container.active_state, orientation="landscape", machine=self.container.active_state.active_machine)
            ),
        )
        self._add_action(
            m_lay,
            "Ruled Paper",
            lambda: self._handle_result(
                apply_editor_page_layout(self.container.active_state, paper_type="ruled", machine=self.container.active_state.active_machine)
            ),
        )
        self._add_action(
            m_lay,
            "Unruled Paper",
            lambda: self._handle_result(
                apply_editor_page_layout(self.container.active_state, paper_type="unruled", machine=self.container.active_state.active_machine)
            ),
        )
        self._add_action(m_lay, "Margins...", self._prompt_margins)
        m_cols = m_lay.addMenu("Columns")
        for col_n in (1, 2, 3):
            self._add_action(
                m_cols,
                f"{col_n} Column{'s' if col_n > 1 else ''}",
                lambda n=col_n: self._handle_result(
                    apply_editor_page_layout(self.container.active_state, columns=n, machine=self.container.active_state.active_machine)
                ),
            )
        m_lay.addSeparator()
        self._add_action(m_lay, "Insert Page Before", lambda: self._handle_result(insert_page_relative(self.container.active_state, self.container.active_state.selected_page_index, position="before", machine=self.container.active_state.active_machine)))
        self._add_action(m_lay, "Insert Page After", lambda: self._handle_result(insert_page_relative(self.container.active_state, self.container.active_state.selected_page_index, position="after", machine=self.container.active_state.active_machine)))
        self._add_action(m_lay, "Duplicate Current Page", lambda: self._handle_result(duplicate_page_at_index(self.container.active_state, self.container.active_state.selected_page_index, machine=self.container.active_state.active_machine)))
        self._add_action(m_lay, "Delete Current Page", self._delete_current_page)
        self._add_action(m_lay, "Move Page Earlier", lambda: self._reorder_cur_page(-1))
        self._add_action(m_lay, "Move Page Later", lambda: self._reorder_cur_page(1))
        m_lay.addSeparator()
        self._add_action(m_lay, "Remove Page Break (Before Selected)", lambda: self._toggle_page_break(False))
        self._add_action(m_lay, "Reflow Automatic Pagination", lambda: self._handle_result(reflow_document_pages(self.container.active_state, machine=self.container.active_state.active_machine)))

        # VIEW MENU
        m_view = self.menu_bar.addMenu("View")
        self._add_action(m_view, "Zoom In", self.zoom_in)
        self._add_action(m_view, "Zoom Out", self.zoom_out)
        self._add_action(m_view, "Fit Page", self.fit_to_window)
        self._add_action(m_view, "Fit Width", self.fit_to_width)
        self._add_action(m_view, "Actual Size (1:1)", self.actual_size)
        m_view.addSeparator()
        self.act_rulers = self._add_action(m_view, "Show Rulers", lambda v: self._toggle_view_rulers(v), checkable=True, checked=False)
        self.act_margins = self._add_action(m_view, "Show Margins", lambda v: self.canvas.set_show_margins(v), checkable=True, checked=True)
        self.act_bounds = self._add_action(m_view, "Show Layout Boundaries", lambda v: self.canvas.set_show_layout_bounds(v), checkable=True, checked=True)
        self.act_grid_snap = self._add_action(m_view, "Snap Grid (5 mm)", lambda v: self.canvas.set_snap_grid_mm(5.0 if v else 0.0), checkable=True, checked=False)

    def _add_action(self, menu: QMenu, text: str, slot, *, checkable: bool = False, checked: bool = False) -> QAction:
        act = menu.addAction(text)
        if checkable:
            act.setCheckable(True)
            act.setChecked(checked)
            act.toggled.connect(slot)
        else:
            act.triggered.connect(lambda _chk=False: slot())
        return act

    def _toggle_view_rulers(self, show: bool) -> None:
        self.cb_rulers.blockSignals(True)
        self.cb_rulers.setChecked(show)
        self.cb_rulers.blockSignals(False)
        self.canvas.set_show_rulers(show)

    # ------------------------------------------------------------------ Zoom & Theme

    def set_theme_name(self, theme_name: str) -> None:
        self.canvas.set_theme_name(theme_name)
        self.page_nav.set_theme_name(theme_name)

    def zoom_in(self) -> None:
        self.canvas.zoom_in()

    def zoom_out(self) -> None:
        self.canvas.zoom_out()

    def fit_to_window(self) -> None:
        self.canvas.fit_to_window()

    def fit_to_width(self) -> None:
        self.canvas.fit_to_width()

    def actual_size(self) -> None:
        self.canvas.actual_size()

    def _on_zoom_changed(self, zoom: float) -> None:
        self.zoom_lbl.setText(f"{int(round(zoom * 100))}%")
        self.container.active_state.preview_zoom = float(zoom)

    # ------------------------------------------------------------------ State Refresh & Info

    def refresh_from_state(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        self.canvas.set_stroke_thickness_pct(st.synthesis_config.humanization.stroke_thickness_pct)

        if doc is None or not doc.pages:
            self.canvas.set_drawing_page(None, None)
            self.page_nav.refresh(drawing_doc=None, trajectories=None, selected_page_index=0)
            self.info_lbl.setText("No document layout generated yet.")
            return

        idx = min(max(0, st.selected_page_index), len(doc.pages) - 1)
        st.selected_page_index = idx

        self._syncing = True
        try:
            self.page_spin.setMaximum(len(doc.pages))
            self.page_spin.setValue(idx + 1)
        finally:
            self._syncing = False

        dpage = doc.pages[idx]
        tpage = st.trajectories.pages[idx] if (st.trajectories and idx < len(st.trajectories.pages)) else None

        page_passes = []
        if st.active_machine is not None and st.trajectories is not None:
            plan = build_multipass_plan(st.trajectories, st.active_machine, orientation=st.page_config.orientation)
            page_passes = [p for p in plan.passes if p.page_index == idx]

        self.canvas.set_multipass_overlay(page_passes, None)
        self.canvas.set_selection(st.selected_element_kind, st.selected_element_id)
        self.canvas.set_drawing_page(dpage, tpage, reset_zoom=False)
        self.page_nav.refresh(
            drawing_doc=doc,
            trajectories=st.trajectories,
            selected_page_index=idx,
            selected_element_id=st.selected_element_id,
        )
        self._update_info_label()

    def _update_info_label(self) -> None:
        st = self.container.active_state
        doc = st.drawing_document
        if doc is None or not (0 <= st.selected_page_index < len(doc.pages)):
            self.info_lbl.setText("Ready.")
            return
        dpage = doc.pages[st.selected_page_index]
        kind, eid = st.selected_element_kind, st.selected_element_id
        has_sel = bool(kind and eid)
        self.btn_undo.setEnabled(bool(st.editor_undo_stack))
        self.btn_redo.setEnabled(bool(st.editor_redo_stack))
        self.btn_delete.setEnabled(has_sel)
        self.btn_prev_page.setEnabled(has_sel and st.selected_page_index > 0)
        self.btn_next_page.setEnabled(has_sel)
        self.btn_move_page.setEnabled(has_sel)
        self.btn_edit_table.setEnabled(kind == "table" and bool(eid))
        self.btn_edit_diag.setEnabled(kind == "diagram" and bool(eid))
        self.btn_edit_inline.setEnabled(kind in {"text", "table"} and bool(eid))

        if kind == "text" and eid:
            tb = next((t for t in dpage.text_blocks if t.id == eid), None)
            if tb is not None:
                self._syncing = True
                try:
                    self.btn_bold.setChecked(tb.formatting.bold)
                    self.btn_italic.setChecked(tb.formatting.italic)
                    self.btn_underline.setChecked(tb.formatting.underline)
                    self.btn_strike.setChecked(tb.formatting.strikethrough)
                    if tb.formatting.font_size_mm is not None:
                        self.font_size_spin.setValue(tb.formatting.font_size_mm)
                    k_idx = self.block_kind_combo.findData(tb.block_kind)
                    if k_idx >= 0:
                        self.block_kind_combo.setCurrentIndex(k_idx)
                    a_idx = self.align_combo.findData(tb.formatting.alignment)
                    if a_idx >= 0:
                        self.align_combo.setCurrentIndex(a_idx)
                finally:
                    self._syncing = False
                self.info_lbl.setText(
                    f"Page {dpage.page_index + 1}/{len(doc.pages)} | Selected: {tb.block_kind} ({tb.id}) | "
                    f"Pos: ({tb.bbox_mm.x0:.1f}, {tb.bbox_mm.y0:.1f}) mm | Size: {tb.bbox_mm.width:.1f} × {tb.bbox_mm.height:.1f} mm"
                )
                return
        if kind == "table" and eid:
            tbl = next((t for t in dpage.table_blocks if t.table_id == eid), None)
            if tbl is not None:
                cell_info = ""
                sc = self.canvas.selected_table_cell()
                if sc and sc[0] == eid:
                    cell_info = f" | Cell ({sc[1] + 1}, {sc[2] + 1})"
                self.info_lbl.setText(
                    f"Page {dpage.page_index + 1}/{len(doc.pages)} | Selected: Table ({tbl.rows_count}×{tbl.cols_count}){cell_info} | "
                    f"Double-click cell to edit handwriting"
                )
                return
        if kind == "diagram" and eid:
            db = next((d for d in dpage.diagram_blocks if d.diagram_id == eid), None)
            if db is not None:
                self.info_lbl.setText(
                    f"Page {dpage.page_index + 1}/{len(doc.pages)} | Selected: Diagram ({db.diagram_id}) | "
                    f"Double-click to edit components & labels"
                )
                return
        if kind == "image" and eid:
            im = next((i for i in getattr(dpage, "image_blocks", []) if i.image_id == eid), None)
            if im is not None:
                self.info_lbl.setText(
                    f"Page {dpage.page_index + 1}/{len(doc.pages)} | Image '{im.caption}' | "
                    f"Pos: ({im.bbox_mm.x0:.1f}, {im.bbox_mm.y0:.1f}) mm | Rot: {im.rotation_deg:.0f}°"
                )
                return

        self.info_lbl.setText(
            f"Page {dpage.page_index + 1} of {len(doc.pages)} | "
            f"{dpage.width_mm:.0f} × {dpage.height_mm:.0f} mm | "
            f"Text: {len(dpage.text_blocks)} | Tables: {len(dpage.table_blocks)} | "
            f"Diagrams: {len(dpage.diagram_blocks)} | Images: {len(getattr(dpage, 'image_blocks', []))}"
        )

    def _handle_result(self, res: DocumentEditResult) -> None:
        self.container.editor_bridge.notify_edit_result(res)
        if not res.ok:
            if res.message:
                QMessageBox.warning(self, "Edit Not Applied", res.message)
        else:
            self._run_autosave()
            if res.warnings:
                self.info_lbl.setText(f"{res.message}  |  Warning: {' '.join(res.warnings)}")

    # ------------------------------------------------------------------ Page Switch & Canvas Listeners

    def _on_page_spin_changed(self, page_num: int) -> None:
        if self._syncing:
            return
        idx = max(0, page_num - 1)
        st = self.container.active_state
        st.selected_page_index = idx
        st.selected_element_kind = ""
        st.selected_element_id = ""
        self.container.editor_bridge.notify_page_changed(idx)
        self.refresh_from_state()

    def _on_page_selected_from_strip(self, idx: int) -> None:
        st = self.container.active_state
        st.selected_page_index = idx
        st.selected_element_kind = ""
        st.selected_element_id = ""
        self.container.editor_bridge.notify_page_changed(idx)
        self.refresh_from_state()

    def _on_external_page_changed(self, idx: int) -> None:
        self.refresh_from_state()

    def _on_external_selection(self, page_idx: int, kind: str, eid: str) -> None:
        self.canvas.set_selection(kind, eid, preserve_multi=True)
        self._update_info_label()

    def _on_multi_selection_changed(self, items: list) -> None:
        self._multi_selected_items = [
            (str(pair[0]), str(pair[1])) for pair in items if isinstance(pair, (tuple, list)) and len(pair) == 2
        ]
        self._update_info_label()

    def _on_element_selected(self, kind: str, eid: str) -> None:
        st = self.container.active_state
        st.selected_element_kind = kind
        st.selected_element_id = eid
        self.container.editor_bridge.notify_selection_changed(st.selected_page_index, kind, eid)
        self._update_info_label()

    def _on_text_moved(self, block_id: str, dx_mm: float, dy_mm: float) -> None:
        st = self.container.active_state
        items = self._authoritative_selected_items()
        text_ids = list(dict.fromkeys(eid for k, eid in items if k == "text" and eid))
        if len(text_ids) > 1 and block_id in text_ids:
            saved_sel = list(items)
            res = move_text_blocks(st, st.selected_page_index, text_ids, dx_mm, dy_mm, machine=st.active_machine)
            self._handle_result(res)
            if res.ok:
                self._multi_selected_items = saved_sel
                self.canvas.set_multi_selection(saved_sel)
                self._update_info_label()
            return
        res = move_text_block(st, st.selected_page_index, block_id, dx_mm, dy_mm, machine=st.active_machine)
        self._handle_result(res)

    def _on_table_moved(self, table_id: str, dx_mm: float, dy_mm: float) -> None:
        st = self.container.active_state
        res = move_table_block(st, st.selected_page_index, table_id, dx_mm, dy_mm, machine=st.active_machine)
        self._handle_result(res)

    def _on_table_resized(self, table_id: str, new_w_mm: float) -> None:
        st = self.container.active_state
        res = resize_table_block(
            st,
            st.selected_page_index,
            table_id,
            new_w_mm,
            synthesizer=self.container.synthesizer,
            machine=st.active_machine,
        )
        self._handle_result(res)

    def _on_diagram_moved(self, diagram_id: str, dx_mm: float, dy_mm: float) -> None:
        st = self.container.active_state
        res = move_diagram_block(st, st.selected_page_index, diagram_id, dx_mm, dy_mm, machine=st.active_machine)
        self._handle_result(res)

    def _on_diagram_resized(self, diagram_id: str, new_w_mm: float) -> None:
        st = self.container.active_state
        res = resize_diagram_block(st, st.selected_page_index, diagram_id, new_w_mm, machine=st.active_machine)
        self._handle_result(res)

    def _on_image_moved(self, image_id: str, dx_mm: float, dy_mm: float) -> None:
        st = self.container.active_state
        res = move_image_block(st, st.selected_page_index, image_id, dx_mm, dy_mm, machine=st.active_machine)
        self._handle_result(res)

    def _on_image_resized(self, image_id: str, new_w_mm: float) -> None:
        st = self.container.active_state
        res = resize_image_block(st, st.selected_page_index, image_id, new_w_mm, machine=st.active_machine)
        self._handle_result(res)

    def _on_inline_text_committed(self, block_id: str, new_text: str) -> None:
        st = self.container.active_state
        res = edit_text_block_with_format(
            st,
            st.selected_page_index,
            block_id,
            new_text,
            synthesizer=self.container.synthesizer,
            machine=st.active_machine,
        )
        self._handle_result(res)

    def _on_inline_cell_committed(self, table_id: str, row: int, col: int, new_text: str) -> None:
        st = self.container.active_state
        res = edit_single_table_cell(
            st,
            st.selected_page_index,
            table_id,
            row,
            col,
            new_text,
            synthesizer=self.container.synthesizer,
            machine=st.active_machine,
        )
        self._handle_result(res)

    # ------------------------------------------------------------------ File Operations & Autosave

    def _run_autosave(self) -> None:
        if not self.container.config.autosave_enabled:
            return
        st = self.container.active_state
        snap = self.container.project_manager.write_autosave(st)
        if snap is not None:
            self.autosave_lbl.setText(f"Autosaved: {snap.name}")

    def _prompt_recovery_if_available(self) -> None:
        pm = self.container.project_manager
        if not pm.has_recovery_snapshot():
            QMessageBox.information(self, "Autosave Recovery", "No pending crash-recovery snapshot found.")
            return
        if QMessageBox.question(
            self,
            "Restore Unsaved Autosave Snapshot",
            "An autosave recovery snapshot is available. Restore it now?",
        ) == QMessageBox.StandardButton.Yes:
            rec = pm.recover_autosave(
                default_machine=self.container.active_state.active_machine,
                default_machine_id=self.container.active_state.active_machine_id,
            )
            if rec is not None:
                self.container.active_state = rec
                self.container.editor_bridge.notify_document_changed()

    def _save_current_project(self) -> None:
        st = self.container.active_state
        if st.project_id is not None and st.project_dir is not None:
            self.container.project_manager.save_project(st)
            self.autosave_lbl.setText("Saved")
        self.save_requested.emit()

    def _file_save_as(self) -> None:
        name, ok = QInputDialog.getText(self, "Save Project As", "Enter new project name:", text=self.container.active_state.name)
        if not ok or not name.strip():
            return
        self.container.project_manager.save_as_project(self.container.active_state, name.strip())
        self.autosave_lbl.setText(f"Saved As: {name.strip()}")

    def _file_new_document(self) -> None:
        if self.container.active_state.dirty and not confirm_destructive_action(
            self,
            "New Document",
            "Discard unsaved layout changes and start a fresh blank document?",
        ):
            return
        dlg = NewProjectDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            name = dlg.project_name()
            desc = dlg.project_description()
            if not name:
                return
            st = self.container.active_state
            new_st = self.container.project_manager.create_project(
                name,
                description=desc,
                active_machine=st.active_machine,
                active_machine_id=st.active_machine_id,
            )
            new_st.active_profile = st.active_profile
            new_st.active_profile_id = st.active_profile_id
            from core.diagram.diagram_models import DrawingDocument

            doc = DrawingDocument(pages=[_create_blank_page_from_config(new_st, DrawingDocument())])
            new_st.drawing_document = doc
            new_st.trajectories = doc.to_document_trajectories()
            new_st.semantic_document = build_semantic_document(
                doc, title=name, profile_id=new_st.active_profile_id, page_config=new_st.page_config
            )
            self.container.active_state = new_st
            self.container.editor_bridge.notify_document_changed()

    def _file_open_project(self) -> None:
        projects = self.container.repo.list_projects()
        if not projects:
            QMessageBox.information(self, "Open Project", "No saved projects exist yet.")
            return
        dlg = OpenProjectDialog(projects, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            pid = dlg.selected_project_id()
            if pid is not None:
                self.container.active_state = self.container.project_manager.open_project(pid)
                self.container.editor_bridge.notify_document_changed()

    def _export_document_as(self, mode: str) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None:
            return
        sem = build_semantic_document(
            doc,
            title=st.document_title or st.name,
            profile_id=st.active_profile_id,
            page_config=st.page_config,
            detected_diagrams=st.detected_diagrams,
        )
        if mode == "pdf":
            path_str, _ = QFileDialog.getSaveFileName(self, "Export Vector PDF", "document.pdf", "PDF Files (*.pdf)")
            if path_str:
                export_semantic_file(doc, sem, Path(path_str), fmt="pdf")
                self.info_lbl.setText(f"Exported vector PDF: {path_str}")
        else:
            path_str, filt = QFileDialog.getSaveFileName(
                self,
                "Export Semantic Document",
                "document.md",
                "Markdown (*.md);;Plain Text (*.txt);;JSON Semantic (*.json)",
            )
            if path_str:
                ext = Path(path_str).suffix.lower()
                fmt_name = "json" if ext == ".json" else ("txt" if ext == ".txt" else "markdown")
                export_semantic_file(doc, sem, Path(path_str), fmt=fmt_name)  # type: ignore[arg-type]
                self.info_lbl.setText(f"Exported document ({fmt_name}): {path_str}")

    # ------------------------------------------------------------------ Clipboard, Edit, Format, Insert

    def copy_selected(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or not (st.selected_element_kind and st.selected_element_id):
            return
        pg = doc.pages[st.selected_page_index]
        k, eid = st.selected_element_kind, st.selected_element_id
        if k == "text":
            tb = next((t for t in pg.text_blocks if t.id == eid), None)
            if tb is not None:
                self._clipboard = ("text", tb.model_copy(deep=True))
                QApplication.clipboard().setText(tb.text)
        elif k == "table":
            tbl = next((t for t in pg.table_blocks if t.table_id == eid), None)
            if tbl is not None:
                self._clipboard = ("table", tbl.model_copy(deep=True))
        elif k == "diagram":
            db = next((d for d in pg.diagram_blocks if d.diagram_id == eid), None)
            if db is not None:
                self._clipboard = ("diagram", db.model_copy(deep=True))
        elif k == "image":
            im = next((i for i in pg.image_blocks if i.image_id == eid), None)
            if im is not None:
                self._clipboard = ("image", im.model_copy(deep=True))

    def cut_selected(self) -> None:
        self.copy_selected()
        st = self.container.active_state
        if st.selected_element_kind and st.selected_element_id:
            res = delete_element(st, st.selected_page_index, st.selected_element_kind, st.selected_element_id, machine=st.active_machine)
            self._handle_result(res)

    def paste_clipboard(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or not (0 <= st.selected_page_index < len(doc.pages)):
            return
        if self._clipboard is None:
            txt = QApplication.clipboard().text()
            if txt.strip():
                self._handle_result(
                    insert_new_text_block(st, st.selected_page_index, txt, synthesizer=self.container.synthesizer, machine=st.active_machine)
                )
            return

        kind, payload = self._clipboard
        pg = doc.pages[st.selected_page_index]
        box = payload.bbox_mm
        slot = _find_non_overlapping_slot(pg, box.width, box.height, pg.margin_left_mm, None, allow_minor_margin_overhang=(kind == "text"))
        px, py = slot if slot is not None else (pg.margin_left_mm, pg.margin_top_mm)
        _push_undo(st)
        if kind == "text":
            new_id = f"tb_{uuid.uuid4().hex[:8]}"
            blk = payload.translated(px - box.x0, py - box.y0).model_copy(update={"id": new_id})
            pg.text_blocks.append(blk)
        elif kind == "table":
            new_id = f"tbl_{uuid.uuid4().hex[:8]}"
            blk = payload.translated(px - box.x0, py - box.y0).model_copy(update={"table_id": new_id})
            pg.table_blocks.append(blk)
        elif kind == "diagram":
            new_id = f"diag_{uuid.uuid4().hex[:8]}"
            blk = payload.translated(px - box.x0, py - box.y0).model_copy(update={"diagram_id": new_id})
            pg.diagram_blocks.append(blk)
        elif kind == "image":
            new_id = f"img_{uuid.uuid4().hex[:8]}"
            blk = payload.translated(px - box.x0, py - box.y0).model_copy(update={"image_id": new_id})
            pg.image_blocks.append(blk)
        else:
            return
        pg.sync_flat_strokes()
        res = _sync_state_after_edit(
            st, doc, page_index=st.selected_page_index, kind=kind, element_id=new_id, reason=f"Pasted {kind} '{new_id}'.", machine=st.active_machine
        )
        self._handle_result(res)

    def _select_all_on_page(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or not (0 <= st.selected_page_index < len(doc.pages)):
            return
        pg = doc.pages[st.selected_page_index]
        all_items = {
            *[("text", t.id) for t in pg.text_blocks],
            *[("table", t.table_id) for t in pg.table_blocks],
            *[("diagram", d.diagram_id) for d in pg.diagram_blocks],
            *[("image", i.image_id) for i in getattr(pg, "image_blocks", [])],
        }
        self.canvas._multi_selected = all_items
        self.canvas.update()

    def _on_block_kind_combo_changed(self) -> None:
        if self._syncing:
            return
        st = self.container.active_state
        if st.selected_element_kind != "text" or not st.selected_element_id:
            return
        bk: TextBlockKind = self.block_kind_combo.currentData()
        hl = 1 if bk == "heading" else (2 if bk == "subheading" else 0)
        res = apply_block_formatting(
            st,
            st.selected_page_index,
            st.selected_element_id,
            block_kind=bk,
            format_updates={"heading_level": hl, "blockquote": (bk == "blockquote")},
            synthesizer=self.container.synthesizer,
            machine=st.active_machine,
        )
        self._handle_result(res)

    def _on_align_changed(self) -> None:
        if self._syncing:
            return
        self._apply_fmt_update({"alignment": self.align_combo.currentData()})

    def _apply_fmt_update(self, updates: dict[str, Any]) -> None:
        st = self.container.active_state
        if st.selected_element_kind != "text" or not st.selected_element_id:
            return
        res = apply_block_formatting(
            st,
            st.selected_page_index,
            st.selected_element_id,
            format_updates=updates,
            synthesizer=self.container.synthesizer,
            machine=st.active_machine,
        )
        self._handle_result(res)

    def _nudge_indent(self, delta_mm: float) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or st.selected_element_kind != "text":
            return
        tb = next((t for t in doc.pages[st.selected_page_index].text_blocks if t.id == st.selected_element_id), None)
        if tb is not None:
            new_ind = max(0.0, min(60.0, tb.formatting.indent_mm + delta_mm))
            self._apply_fmt_update({"indent_mm": new_ind})

    def _prompt_line_spacing(self) -> None:
        val, ok = QInputDialog.getDouble(self, "Line Spacing", "Line spacing multiplier (e.g. 1.0 - 2.5):", 1.2, 0.6, 3.0, 2)
        if ok:
            self._apply_fmt_update({"line_spacing_scale": val})

    def _prompt_para_spacing(self) -> None:
        val, ok = QInputDialog.getDouble(self, "Paragraph Spacing", "Spacing after paragraph (mm):", 6.0, 0.0, 30.0, 1)
        if ok:
            self._apply_fmt_update({"paragraph_spacing_mm": val})

    def _prompt_text_color(self) -> None:
        col = QColorDialog.getColor(QColor("#1A3A2A"), self, "Choose Preview Text Ink Color")
        if col.isValid():
            self._apply_fmt_update({"text_color": col.name()})

    def _split_selected_paragraph(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or st.selected_element_kind != "text" or not st.selected_element_id:
            return
        tb = next((t for t in doc.pages[st.selected_page_index].text_blocks if t.id == st.selected_element_id), None)
        if tb is None:
            return
        pos, ok = QInputDialog.getInt(
            self, "Split Paragraph", f"Character offset (1..{max(1, len(tb.text) - 1)}):", len(tb.text) // 2, 1, max(1, len(tb.text) - 1)
        )
        if ok:
            self._handle_result(split_text_block(st, st.selected_page_index, tb.id, pos, synthesizer=self.container.synthesizer, machine=st.active_machine))

    def _merge_selected_paragraph(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or st.selected_element_kind != "text" or not st.selected_element_id:
            return
        tbs = doc.pages[st.selected_page_index].text_blocks
        idx = next((i for i, t in enumerate(tbs) if t.id == st.selected_element_id), -1)
        if idx < 0 or idx + 1 >= len(tbs):
            QMessageBox.information(self, "Merge Paragraphs", "Select a text block that has a following text block on the page.")
            return
        self._handle_result(
            merge_text_blocks(st, st.selected_page_index, tbs[idx].id, tbs[idx + 1].id, synthesizer=self.container.synthesizer, machine=st.active_machine)
        )

    def _insert_text_prompt(self, kind: TextBlockKind) -> None:
        txt, ok = QInputDialog.getMultiLineText(self, f"Insert {kind.replace('_', ' ').title()}", "Enter handwritten text:")
        if ok and txt.strip():
            st = self.container.active_state
            self._handle_result(
                insert_new_text_block(st, st.selected_page_index, txt.strip(), block_kind=kind, synthesizer=self.container.synthesizer, machine=st.active_machine)
            )

    def _insert_table_prompt(self) -> None:
        r, ok1 = QInputDialog.getInt(self, "Insert Table", "Number of rows:", 3, 1, 15)
        if not ok1:
            return
        c, ok2 = QInputDialog.getInt(self, "Insert Table", "Number of columns:", 3, 1, 8)
        if not ok2:
            return
        st = self.container.active_state
        self._handle_result(
            insert_blank_table(st, st.selected_page_index, rows=r, cols=c, synthesizer=self.container.synthesizer, machine=st.active_machine)
        )

    def _insert_new_diagram(self) -> None:
        st = self.container.active_state
        self._handle_result(
            insert_starter_diagram(st, st.selected_page_index, vectorizer=self.container.layout_engine.vectorizer, machine=st.active_machine)
        )

    def _insert_image_prompt(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Insert Image", "", "Images (*.png *.jpg *.jpeg *.bmp *.tiff)"
        )
        if path_str:
            st = self.container.active_state
            self._handle_result(insert_image_on_page(st, st.selected_page_index, path_str, machine=st.active_machine))

    def _insert_separator(self) -> None:
        st = self.container.active_state
        self._handle_result(insert_horizontal_separator(st, st.selected_page_index, machine=st.active_machine))

    def _toggle_page_break(self, enable: bool) -> None:
        st = self.container.active_state
        if st.selected_element_kind != "text" or not st.selected_element_id:
            QMessageBox.information(self, "Page Break", "Select a text block first to insert/remove a page break before it.")
            return
        self._handle_result(set_element_page_break(st, st.selected_page_index, st.selected_element_id, page_break_before=enable, machine=st.active_machine))

    # ------------------------------------------------------------------ Table / Diagram / Image Actions

    def _mod_table(self, action: str) -> None:
        st = self.container.active_state
        if st.selected_element_kind != "table" or not st.selected_element_id:
            return
        sc = self.canvas.selected_table_cell()
        idx_target = sc[1] if (sc and "row" in action) else (sc[2] if (sc and "col" in action) else -1)
        self._handle_result(
            modify_table_rows_cols(
                st,
                st.selected_page_index,
                st.selected_element_id,
                action,  # type: ignore[arg-type]
                target_index=idx_target,
                synthesizer=self.container.synthesizer,
                machine=st.active_machine,
            )
        )

    def _merge_table_prompt(self) -> None:
        st = self.container.active_state
        if st.selected_element_kind != "table" or not st.selected_element_id:
            return
        txt, ok = QInputDialog.getText(
            self, "Merge Cells", "Enter 1-based range 'r0,c0:r1,c1' (e.g. 1,1:1,2):", text="1,1:1,2"
        )
        if not ok or ":" not in txt:
            return
        try:
            a, b = txt.strip().split(":", 1)
            r0, c0 = [int(x) - 1 for x in a.split(",")]
            r1, c1 = [int(x) - 1 for x in b.split(",")]
        except Exception:
            QMessageBox.warning(self, "Invalid Range", "Use format 'r0,c0:r1,c1', e.g. 1,1:1,2.")
            return
        self._handle_result(
            merge_table_cell_range(st, st.selected_page_index, st.selected_element_id, r0, c0, r1, c1, synthesizer=self.container.synthesizer, machine=st.active_machine)
        )

    def _split_selected_table_cell(self) -> None:
        st = self.container.active_state
        sc = self.canvas.selected_table_cell()
        if st.selected_element_kind != "table" or not st.selected_element_id or sc is None:
            return
        self._handle_result(
            split_table_merged_cell(st, st.selected_page_index, st.selected_element_id, sc[1], sc[2], synthesizer=self.container.synthesizer, machine=st.active_machine)
        )

    def open_diagram_components_editor(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or st.selected_element_kind != "diagram" or not st.selected_element_id:
            return
        pg = doc.pages[st.selected_page_index]
        blk = next((d for d in pg.diagram_blocks if d.diagram_id == st.selected_element_id), None)
        if blk is None:
            return
        det = ensure_detected_diagram_for_block(st, blk, pg)
        dlg = DiagramComponentsDialog(det, blk, self)
        vec = self.container.layout_engine.vectorizer

        def _sync_dlg(res: DocumentEditResult) -> None:
            self._handle_result(res)
            cur_pg = st.drawing_document.pages[st.selected_page_index]
            cur_blk = next((d for d in cur_pg.diagram_blocks if d.diagram_id == blk.diagram_id), blk)
            cur_det = ensure_detected_diagram_for_block(st, cur_blk, cur_pg)
            dlg.refresh_components(cur_det, cur_blk)

        dlg.edit_label_requested.connect(
            lambda lid, txt: _sync_dlg(
                edit_diagram_label_inline(st, st.selected_page_index, blk.diagram_id, lid, txt, vectorizer=vec, machine=st.active_machine)
            )
        )
        dlg.add_component_requested.connect(
            lambda ct, kd, txt: _sync_dlg(
                add_diagram_component(st, st.selected_page_index, blk.diagram_id, comp_type=ct, kind=kd, text=txt, vectorizer=vec, machine=st.active_machine)
            )
        )
        dlg.nudge_component_requested.connect(
            lambda ck, cid, dx, dy, sw: _sync_dlg(
                update_or_delete_diagram_component(
                    st, st.selected_page_index, blk.diagram_id, comp_kind=ck, comp_id=cid, dx_norm=dx, dy_norm=dy, stroke_width_mm=sw, vectorizer=vec, machine=st.active_machine
                )
            )
        )
        dlg.delete_component_requested.connect(
            lambda ck, cid: _sync_dlg(
                update_or_delete_diagram_component(
                    st, st.selected_page_index, blk.diagram_id, comp_kind=ck, comp_id=cid, delete=True, vectorizer=vec, machine=st.active_machine
                )
            )
        )
        dlg.group_components_requested.connect(
            lambda ids, ung: _sync_dlg(
                group_diagram_components(st, st.selected_page_index, blk.diagram_id, ids, ungroup=ung, machine=st.active_machine)
            )
        )
        dlg.rotate_diagram_requested.connect(
            lambda ang: _sync_dlg(
                rotate_diagram_block(st, st.selected_page_index, blk.diagram_id, ang, vectorizer=vec, machine=st.active_machine)
            )
        )
        dlg.exec()

    def _crop_rotate_image_prompt(self) -> None:
        st = self.container.active_state
        if st.selected_element_kind != "image" or not st.selected_element_id:
            return
        rot, ok = QInputDialog.getDouble(self, "Rotate Image", "Rotation angle (degrees):", 90.0, -360.0, 360.0, 1)
        if ok:
            self._handle_result(
                crop_or_rotate_image_block(st, st.selected_page_index, st.selected_element_id, rotation_deg=rot, machine=st.active_machine)
            )

    def _trace_selected_image(self, enable: bool) -> None:
        st = self.container.active_state
        if st.selected_element_kind != "image" or not st.selected_element_id:
            return
        self._handle_result(
            trace_image_to_vectors(st, st.selected_page_index, st.selected_element_id, enable=enable, machine=st.active_machine)
        )

    def _prompt_margins(self) -> None:
        st = self.container.active_state
        pc = st.page_config
        txt, ok = QInputDialog.getText(
            self,
            "Page Margins (mm)",
            "Enter Left,Top,Right,Bottom (mm):",
            text=f"{pc.margin_left_mm:.1f},{pc.margin_top_mm:.1f},{pc.margin_right_mm:.1f},{pc.margin_bottom_mm:.1f}",
        )
        if not ok:
            return
        try:
            vals = tuple(float(x.strip()) for x in txt.split(","))
            if len(vals) != 4:
                raise ValueError
            self._handle_result(apply_editor_page_layout(st, margins_mm=vals, machine=st.active_machine))  # type: ignore[arg-type]
        except Exception:
            QMessageBox.warning(self, "Invalid Margins", "Use 'left,top,right,bottom' numeric format in mm.")

    def _delete_current_page(self) -> None:
        st = self.container.active_state
        if not confirm_destructive_action(self, "Delete Page", f"Delete Page {st.selected_page_index + 1}?"):
            return
        self._handle_result(delete_page_at_index(st, st.selected_page_index, machine=st.active_machine))

    def _reorder_cur_page(self, delta: int) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None:
            return
        target = st.selected_page_index + delta
        if not (0 <= target < len(doc.pages)):
            return
        self._handle_result(reorder_page_index(st, st.selected_page_index, target, machine=st.active_machine))

    # ------------------------------------------------------------------ Find & Replace

    def open_find_replace(self) -> FindReplaceDialog:
        if self._find_dlg is None:
            self._find_dlg = FindReplaceDialog(self)
            self._find_dlg.find_next_requested.connect(lambda q, cs: self._do_find(q, cs, step=1))
            self._find_dlg.find_prev_requested.connect(lambda q, cs: self._do_find(q, cs, step=-1))
            self._find_dlg.replace_current_requested.connect(self._do_replace_current)
            self._find_dlg.replace_all_requested.connect(self._do_replace_all)
        self._find_dlg.show()
        self._find_dlg.raise_()
        self._find_dlg.activateWindow()
        return self._find_dlg

    def _do_find(self, query: str, case_sensitive: bool, *, step: int = 1) -> None:
        st = self.container.active_state
        self._find_matches = find_in_document(st, query, case_sensitive=case_sensitive)
        if not self._find_matches:
            self._find_cursor = -1
            if self._find_dlg:
                self._find_dlg.set_status(f"No matches found for '{query}'.")
            return
        self._find_cursor = (self._find_cursor + step) % len(self._find_matches)
        m = self._find_matches[self._find_cursor]
        st.selected_page_index = m.page_index
        st.selected_element_kind = "table" if m.kind == "table_cell" else ("diagram" if m.kind == "diagram_label" else "text")
        st.selected_element_id = m.element_id
        self.container.editor_bridge.notify_page_changed(m.page_index)
        self.container.editor_bridge.notify_selection_changed(m.page_index, st.selected_element_kind, m.element_id)
        self.refresh_from_state()
        if self._find_dlg:
            self._find_dlg.set_status(
                f"Match {self._find_cursor + 1}/{len(self._find_matches)} (Page {m.page_index + 1}): ...{m.context}..."
            )

    def _do_replace_current(self, query: str, replacement: str, case_sensitive: bool) -> None:
        st = self.container.active_state
        if not self._find_matches or not (0 <= self._find_cursor < len(self._find_matches)):
            self._do_find(query, case_sensitive, step=1)
            return
        m = self._find_matches[self._find_cursor]
        res = replace_single_match(
            st,
            m,
            replacement,
            synthesizer=self.container.synthesizer,
            vectorizer=self.container.layout_engine.vectorizer,
            machine=st.active_machine,
        )
        self._handle_result(res)
        self._find_matches = find_in_document(st, query, case_sensitive=case_sensitive)
        if self._find_dlg:
            self._find_dlg.set_status(f"{res.message} ({len(self._find_matches)} remaining)")

    def _do_replace_all(self, query: str, replacement: str, case_sensitive: bool) -> None:
        st = self.container.active_state
        res, count = replace_all_in_document(
            st,
            query,
            replacement,
            case_sensitive=case_sensitive,
            synthesizer=self.container.synthesizer,
            vectorizer=self.container.layout_engine.vectorizer,
            machine=st.active_machine,
        )
        self._handle_result(res)
        self._find_matches = []
        self._find_cursor = -1
        if self._find_dlg:
            self._find_dlg.set_status(f"Replaced {count} match(es).")

    # ------------------------------------------------------------------ Existing Library / Table / Page Transfer / Undo

    def _insert_from_library(self) -> None:
        dlg = DiagramLibrarySelectorDialog(self.container, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        sel = dlg.selected_diagram()
        if sel is None:
            return
        uid, diag = sel
        st = self.container.active_state
        res = insert_library_diagram_into_page(
            st,
            st.selected_page_index,
            diag,
            library_asset_id=uid,
            vectorizer=self.container.layout_engine.vectorizer,
            machine=st.active_machine,
        )
        self._handle_result(res)

    def _insert_library_by_uid(self, uid: str) -> None:
        rec = self.container.repo.get_library_diagram(uid)
        if rec is None:
            return
        diag = DetectedDiagram.model_validate_json(rec.diagram_json)
        st = self.container.active_state
        res = insert_library_diagram_into_page(
            st,
            st.selected_page_index,
            diag,
            library_asset_id=rec.diagram_uid,
            vectorizer=self.container.layout_engine.vectorizer,
            machine=st.active_machine,
        )
        self._handle_result(res)

    def _edit_selected_table(self) -> None:
        st = self.container.active_state
        doc = st.drawing_document
        if doc is None or st.selected_element_kind != "table" or not st.selected_element_id:
            return
        dpage = doc.pages[st.selected_page_index]
        tbl = next((t for t in dpage.table_blocks if t.table_id == st.selected_element_id), None)
        if tbl is None:
            return
        dlg = TableEditorDialog(tbl, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            res = update_table_structure(
                st,
                st.selected_page_index,
                dlg.build_updated_table(),
                synthesizer=self.container.synthesizer,
                machine=st.active_machine,
            )
            self._handle_result(res)

    def _on_move_diagram_to_page(self, src_idx: int, dest_idx: int, diagram_id: str) -> None:
        st = self.container.active_state
        res = move_diagram_between_pages(st, src_idx, dest_idx, diagram_id, machine=st.active_machine)
        self._handle_result(res)

    def _authoritative_selected_items(self) -> list[tuple[str, str]]:
        """Single authoritative selection source shared by Delete and Move Prev/Next."""
        items = list(dict.fromkeys((k, eid) for k, eid in self._multi_selected_items if k and eid))
        if not items:
            items = list(dict.fromkeys((k, eid) for k, eid in self.canvas.selected_items() if k and eid))
        if not items:
            st = self.container.active_state
            if st.selected_element_kind and st.selected_element_id:
                items = [(st.selected_element_kind, st.selected_element_id)]
        return items

    def _clear_all_selection_state(self) -> None:
        st = self.container.active_state
        self._multi_selected_items = []
        st.selected_element_kind = ""
        st.selected_element_id = ""
        self.canvas.set_multi_selection([])

    def _transfer_selected(self, dest_idx: int, *, create_if_missing: bool = False) -> None:
        st = self.container.active_state
        items = self._authoritative_selected_items()
        if not items:
            return
        src_idx = st.selected_page_index
        text_ids = list(dict.fromkeys(eid for k, eid in items if k == "text" and eid))
        if len(text_ids) > 1:
            res = move_text_blocks_between_pages(
                st,
                src_idx,
                dest_idx,
                text_ids,
                create_if_missing=create_if_missing,
                machine=st.active_machine,
            )
            if res.ok:
                self._clear_all_selection_state()
            self._handle_result(res)
            return
        kind, eid = items[0]
        if not (kind and eid):
            return
        res = move_element_between_pages(
            st,
            src_idx,
            dest_idx,
            kind,
            eid,
            create_if_missing=create_if_missing,
            machine=st.active_machine,
        )
        if not res.ok and res.overflow_code:
            action = prompt_overflow_resolution(self, res, f"{kind} '{eid}'")
            if action == "shrink":
                res2 = shrink_element_to_fit_page(
                    st,
                    src_idx,
                    dest_idx,
                    kind,
                    eid,
                    create_if_missing=create_if_missing,
                    synthesizer=self.container.synthesizer,
                    machine=st.active_machine,
                )
                self._handle_result(res2)
            elif action == "move_another":
                self._prompt_move_selected()
            return
        if res.ok:
            self._clear_all_selection_state()
        self._handle_result(res)

    def _move_selected_prev(self) -> None:
        st = self.container.active_state
        if st.selected_page_index <= 0:
            return
        self._transfer_selected(st.selected_page_index - 1)

    def _move_selected_next(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None:
            return
        dest_idx = st.selected_page_index + 1
        create_new = False
        if dest_idx >= len(doc.pages):
            reply = QMessageBox.question(
                self,
                "Create New Page",
                f"Page {dest_idx + 1} does not exist yet.\n\n"
                "Create a new page using the current page configuration and move the selected element there?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            create_new = True
        self._transfer_selected(dest_idx, create_if_missing=create_new)

    def _prompt_move_selected(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or not (st.selected_element_kind and st.selected_element_id):
            return
        dlg = MoveToPageDialog(
            doc,
            current_page_index=st.selected_page_index,
            element_label=f"{st.selected_element_kind} '{st.selected_element_id}'",
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        dest = dlg.selected_destination()
        if dest is not None:
            self._transfer_selected(dest[0], create_if_missing=dest[1])

    def _duplicate_selected(self) -> None:
        st = self.container.active_state
        if not (st.selected_element_kind and st.selected_element_id):
            return
        res = duplicate_element(
            st,
            st.selected_page_index,
            st.selected_element_kind,
            st.selected_element_id,
            machine=st.active_machine,
        )
        self._handle_result(res)

    def undo(self) -> None:
        res = undo_edit(self.container.active_state)
        self.container.editor_bridge.notify_edit_result(res)

    def redo(self) -> None:
        res = redo_edit(self.container.active_state)
        self.container.editor_bridge.notify_edit_result(res)

    def _delete_current_page(self) -> None:
        from core.document.editor_session import delete_page

        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or len(doc.pages) <= 1:
            QMessageBox.information(self, "Delete Current Page", "Cannot delete the only remaining page.")
            return
        if not confirm_destructive_action(
            self,
            "Delete Current Page",
            f"Delete entire Page {st.selected_page_index + 1} of {len(doc.pages)} and all its content?",
        ):
            return
        res = delete_page(st, st.selected_page_index, machine=st.active_machine)
        if res.ok:
            self._clear_all_selection_state()
        self._handle_result(res)

    def _open_empty_space_dialog(self, *, scope: str = "document") -> None:
        from core.document.layout_compactor import (
            compact_current_page_empty_space,
            compact_document_empty_space,
        )
        from ui.dialogs.empty_space_dialog import EmptySpaceRemovalDialog

        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or not doc.pages:
            return
        dlg = EmptySpaceRemovalDialog(
            doc,
            self,
            scope=scope,
            target_page_index=st.selected_page_index,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if scope == "current_page":
            res = compact_current_page_empty_space(
                st,
                st.selected_page_index,
                selected_region_ids=dlg.selected_region_ids(),
                machine=st.active_machine,
            )
        else:
            res = compact_document_empty_space(
                st,
                selected_region_ids=dlg.selected_region_ids(),
                machine=st.active_machine,
            )
        if res.ok and res.message.startswith("Empty space removed"):
            self._clear_all_selection_state()
        self._handle_result(res)

    def delete_selected(self) -> None:
        st = self.container.active_state
        items = self._authoritative_selected_items()
        if not items:
            return
        if len(items) > 1:
            if not confirm_destructive_action(
                self,
                "Delete Elements",
                f"Delete all {len(items)} selected elements from Page {st.selected_page_index + 1}?",
            ):
                return
            res = delete_elements(st, st.selected_page_index, items, machine=st.active_machine)
            if res.ok:
                self._clear_all_selection_state()
            self._handle_result(res)
            return
        kind, eid = items[0]
        if not confirm_destructive_action(
            self,
            "Delete Element",
            f"Delete selected {kind} element '{eid}' from Page {st.selected_page_index + 1}?",
        ):
            return
        res = delete_element(st, st.selected_page_index, kind, eid, machine=st.active_machine)
        if res.ok:
            self._clear_all_selection_state()
        self._handle_result(res)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_from_state()
