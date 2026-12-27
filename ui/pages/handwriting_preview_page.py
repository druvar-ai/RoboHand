"""Page 8: Handwriting Preview — scrollable document editor, collapsible controls, and compact floating preview."""

from __future__ import annotations

import json
import random
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.container import ServiceContainer
from core.diagram.diagram_models import DetectedDiagram
from core.document.editor_session import (
    DocumentEditResult,
    delete_element,
    delete_elements,
    delete_page,
    detect_page_overlaps,
    duplicate_element,
    edit_text_block_content,
    ensure_drawing_document,
    insert_library_diagram_into_page,
    move_diagram_between_pages,
    move_diagram_block,
    move_element_between_pages,
    move_page,
    move_page_backward,
    move_page_forward,
    move_table_between_pages,
    move_table_block,
    move_text_block,
    move_text_blocks,
    move_text_blocks_between_pages,
    redo_edit,
    reorder_page_element,
    resize_diagram_block,
    resize_table_block,
    shrink_element_to_fit_page,
    undo_edit,
    update_table_structure,
)
from core.document.layout_compactor import (
    compact_current_page_empty_space,
    compact_document_empty_space,
)
from core.document.semantic_editor import edit_single_table_cell, edit_text_block_with_format
from core.geometry.curves import page_to_svg
from core.geometry.strokes import PageTrajectories
from core.handwriting.cursive import HUMANIZATION_PRESETS, HumanizationSettings
from core.handwriting.quality_report import HandwritingQualityReport
from core.printer.multipass import build_multipass_plan
from core.security import atomic_write_text
from core.simulation.simulator import inspect_page_printable_bounds
from ui.dialogs.confirm_dialog import confirm_destructive_action
from ui.dialogs.diagram_library_selector_dialog import DiagramLibrarySelectorDialog
from ui.dialogs.move_to_page_dialog import MoveToPageDialog, prompt_overflow_resolution
from ui.dialogs.sample_comparison_dialog import SampleComparisonDialog
from ui.dialogs.table_editor_dialog import TableEditorDialog
from ui.generation_helper import generate_trajectories_sync
from ui.pages.base_page import BasePage
from ui.widgets.collapsible_section import CollapsibleSection
from ui.widgets.page_thumbnail_panel import CompactPageThumbnailWidget, PageThumbnailNavigator
from ui.widgets.stroke_preview_widget import StrokePreviewWidget
from ui.windows.full_page_preview_window import FullPagePreviewWindow


class HandwritingPreviewPage(BasePage):
    page_key = "handwriting_preview"
    page_title = "Handwriting Preview"
    page_subtitle = (
        "Edit document block placement, tune humanization controls, inspect compact page thumbnails, "
        "or open the synchronized Full-Page Preview"
    )

    save_project_requested = Signal()

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)
        self._syncing_controls = False
        self._initial_baseline_page: PageTrajectories | None = None
        self._last_baseline_key: tuple[str, int] | None = None
        self._full_preview_window: FullPagePreviewWindow | None = None
        self._cur_page_passes: list = []

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(300)
        self._debounce_timer.timeout.connect(lambda: self._regenerate_from_controls(async_mode=True))
        self._regen_seq: int = 0
        self._regen_in_flight: bool = False
        self._regen_pending: bool = False

        # --- Top Header Actions ---
        back_cfg_btn = QPushButton("← Page Config")
        back_cfg_btn.setProperty("secondary", True)
        back_cfg_btn.clicked.connect(lambda: self.navigate_requested.emit("page_config"))

        self.btn_header_full_preview = QPushButton("Open Full Preview")
        self.btn_header_full_preview.setProperty("secondary", True)
        self.btn_header_full_preview.setToolTip("Open resizable Full-Page Preview & Interactive Editor window")
        self.btn_header_full_preview.clicked.connect(self.open_full_preview)

        compare_btn = QPushButton("Compare Sample...")
        compare_btn.setProperty("secondary", True)
        compare_btn.clicked.connect(self._open_comparison_dialog)

        svg_btn = QPushButton("Export SVG")
        svg_btn.setProperty("secondary", True)
        svg_btn.clicked.connect(self._export_svg)

        self.gcode_btn = QPushButton("Approve Preview & Export G-Code →")
        self.gcode_btn.setObjectName("PrimaryButton")
        self.gcode_btn.setToolTip(
            "Explicitly approve the current handwriting preview and proceed to G-code export"
        )
        self.gcode_btn.clicked.connect(self.approve_preview_and_proceed)
        self.approve_btn = self.gcode_btn

        for w in (back_cfg_btn, self.btn_header_full_preview, compare_btn, svg_btn, self.gcode_btn):
            self.header_actions.addWidget(w)

        # --- Always-Visible Top Page Management Bar (outside scroll & collapsible sections) ---
        top_page_bar = QFrame()
        top_page_bar.setObjectName("Card")
        tpb_lay = QHBoxLayout(top_page_bar)
        tpb_lay.setContentsMargins(10, 6, 10, 6)
        tpb_lay.setSpacing(8)

        page_mgmt_lbl = QLabel("Page Actions:")
        page_mgmt_lbl.setStyleSheet("font-weight: 700;")
        self.btn_page_move_back = QPushButton("Move Page ←")
        self.btn_page_move_back.setProperty("secondary", True)
        self.btn_page_move_back.setToolTip("Move the entire current page one position backward")
        self.btn_page_move_back.clicked.connect(self.move_current_page_backward)

        self.btn_page_move_fwd = QPushButton("Move Page →")
        self.btn_page_move_fwd.setProperty("secondary", True)
        self.btn_page_move_fwd.setToolTip("Move the entire current page one position forward")
        self.btn_page_move_fwd.clicked.connect(self.move_current_page_forward)

        self.page_move_target_spin = QSpinBox()
        self.page_move_target_spin.setRange(1, 1)
        self.page_move_target_spin.setPrefix("To #")
        self.page_move_target_spin.setToolTip("Destination 1-based page number")
        self.btn_page_move_go = QPushButton("Reorder")
        self.btn_page_move_go.setProperty("secondary", True)
        self.btn_page_move_go.setToolTip("Move the entire current page to the specified page number")
        self.btn_page_move_go.clicked.connect(self._move_current_page_to_spin)

        self.btn_remove_empty_page = QPushButton("Remove Empty Space – Current Page")
        self.btn_remove_empty_page.setProperty("secondary", True)
        self.btn_remove_empty_page.setToolTip(
            "Detect, preview, and compact unused vertical space strictly on the current page (other pages untouched)"
        )
        self.btn_remove_empty_page.clicked.connect(self.open_empty_space_current_page_dialog)

        self.btn_remove_empty_space = QPushButton("Remove Empty Space – Entire Document")
        self.btn_remove_empty_space.setProperty("secondary", True)
        self.btn_remove_empty_space.setToolTip(
            "Automatically detect, preview, and selectively remove empty vertical space across the entire document"
        )
        self.btn_remove_empty_space.clicked.connect(self.open_empty_space_dialog)

        self.btn_delete_page = QPushButton("Delete Current Page")
        self.btn_delete_page.setProperty("danger", True)
        self.btn_delete_page.setToolTip("Delete the entire currently selected page (requires confirmation)")
        self.btn_delete_page.clicked.connect(lambda: self.delete_current_page(confirm=True))

        for w in (
            page_mgmt_lbl,
            self.btn_page_move_back,
            self.btn_page_move_fwd,
            self.page_move_target_spin,
            self.btn_page_move_go,
        ):
            tpb_lay.addWidget(w)
        tpb_lay.addStretch(1)
        tpb_lay.addWidget(self.btn_remove_empty_page)
        tpb_lay.addWidget(self.btn_remove_empty_space)
        tpb_lay.addWidget(self.btn_delete_page)
        self.root_layout.addWidget(top_page_bar)

        # --- Main Two-Zone Split: Center Scrollable Workspace (Left/Center) + Compact Preview Panel (Right) ---
        outer_split = QHBoxLayout()
        outer_split.setSpacing(12)

        # 1. Center Scrollable Workspace (single vertical QScrollArea, no nested scrolls)
        self.workspace_scroll = QScrollArea()
        self.workspace_scroll.setWidgetResizable(True)
        self.workspace_scroll.setMinimumWidth(520)
        self.workspace_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.workspace_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        self.workspace_content = QWidget()
        ws_lay = QVBoxLayout(self.workspace_content)
        ws_lay.setContentsMargins(4, 4, 8, 12)
        ws_lay.setSpacing(10)

        # Collapsible Section 1: Document Information & Element Inspector
        self.doc_info_section = CollapsibleSection("Document Information", expanded=True)
        info_grid = QGridLayout()
        info_grid.setSpacing(8)
        self.stats_label = QLabel("No trajectories generated.")
        self.stats_label.setWordWrap(True)
        info_grid.addWidget(self.stats_label, 0, 0, 1, 2)

        self.approval_status_lbl = QLabel("Preview Status: Pending Approval")
        self.approval_status_lbl.setWordWrap(True)
        info_grid.addWidget(self.approval_status_lbl, 1, 0, 1, 2)

        self.sel_info_lbl = QLabel("Selected element: None (click a text block or diagram on page to drag/resize)")
        self.sel_info_lbl.setWordWrap(True)
        info_grid.addWidget(self.sel_info_lbl, 2, 0, 1, 2)

        self.edit_warn_lbl = QLabel("")
        self.edit_warn_lbl.setWordWrap(True)
        self.edit_warn_lbl.setStyleSheet("color: #9A6820; font-weight: 600;")
        self.edit_warn_lbl.setVisible(False)
        info_grid.addWidget(self.edit_warn_lbl, 3, 0, 1, 2)

        edit_btn_row = QHBoxLayout()
        edit_btn_row.setSpacing(6)
        self.btn_undo = QPushButton("Undo (Ctrl+Z)")
        self.btn_undo.setProperty("secondary", True)
        self.btn_undo.setEnabled(False)
        self.btn_undo.clicked.connect(self.undo_document_edit)

        self.btn_redo = QPushButton("Redo (Ctrl+Y)")
        self.btn_redo.setProperty("secondary", True)
        self.btn_redo.setEnabled(False)
        self.btn_redo.clicked.connect(self.redo_document_edit)

        self.btn_delete_elem = QPushButton("Delete Selected")
        self.btn_delete_elem.setProperty("danger", True)
        self.btn_delete_elem.setEnabled(False)
        self.btn_delete_elem.clicked.connect(lambda: self.delete_selected_element(confirm=True))

        self.btn_duplicate_elem = QPushButton("Duplicate")
        self.btn_duplicate_elem.setProperty("secondary", True)
        self.btn_duplicate_elem.setToolTip("Duplicate the selected element")
        self.btn_duplicate_elem.setEnabled(False)
        self.btn_duplicate_elem.clicked.connect(self.duplicate_selected_element)

        self.btn_move_prev = QPushButton("Move to Previous Page")
        self.btn_move_prev.setProperty("secondary", True)
        self.btn_move_prev.setToolTip("Move the selected element to the preceding page")
        self.btn_move_prev.setEnabled(False)
        self.btn_move_prev.clicked.connect(lambda: self.move_selected_to_previous_page(interactive=True))

        self.btn_move_next = QPushButton("Move to Next Page")
        self.btn_move_next.setProperty("secondary", True)
        self.btn_move_next.setToolTip("Move the selected element to the next page (or create a new page)")
        self.btn_move_next.setEnabled(False)
        self.btn_move_next.clicked.connect(lambda: self.move_selected_to_next_page(interactive=True))

        self.btn_move_to_page = QPushButton("Move to Page...")
        self.btn_move_to_page.setProperty("secondary", True)
        self.btn_move_to_page.setToolTip("Choose a specific destination page or create a new page")
        self.btn_move_to_page.setEnabled(False)
        self.btn_move_to_page.clicked.connect(self._prompt_move_element_page)

        self.btn_insert_library = QPushButton("Insert from Diagram Library")
        self.btn_insert_library.setProperty("secondary", True)
        self.btn_insert_library.clicked.connect(self.open_diagram_library_selector)

        self.btn_edit_elem = QPushButton("Edit Text / Table...")
        self.btn_edit_elem.setProperty("secondary", True)
        self.btn_edit_elem.setEnabled(False)
        self.btn_edit_elem.clicked.connect(self.edit_selected_element)

        self.btn_reorder_up = QPushButton("Move Up")
        self.btn_reorder_up.setProperty("secondary", True)
        self.btn_reorder_up.setEnabled(False)
        self.btn_reorder_up.clicked.connect(lambda: self._reorder_selected(-1))

        self.btn_reorder_down = QPushButton("Move Down")
        self.btn_reorder_down.setProperty("secondary", True)
        self.btn_reorder_down.setEnabled(False)
        self.btn_reorder_down.clicked.connect(lambda: self._reorder_selected(1))

        self.btn_save_layout = QPushButton("Save Layout (Ctrl+S)")
        self.btn_save_layout.setProperty("secondary", True)
        self.btn_save_layout.clicked.connect(self.save_project_requested.emit)

        for b in (
            self.btn_undo,
            self.btn_redo,
            self.btn_insert_library,
            self.btn_edit_elem,
            self.btn_reorder_up,
            self.btn_reorder_down,
            self.btn_save_layout,
        ):
            edit_btn_row.addWidget(b)
        edit_btn_row.addStretch()
        info_grid.addLayout(edit_btn_row, 4, 0, 1, 2)

        transfer_btn_row = QHBoxLayout()
        transfer_btn_row.setSpacing(6)
        for b in (
            self.btn_move_prev,
            self.btn_move_next,
            self.btn_move_to_page,
            self.btn_duplicate_elem,
            self.btn_delete_elem,
        ):
            transfer_btn_row.addWidget(b)
        transfer_btn_row.addStretch()
        info_grid.addLayout(transfer_btn_row, 5, 0, 1, 2)

        # Categorized Final Review Element Explorer (Paragraphs, Numbered Lists, Tables, Diagrams, Reserved)
        cat_hdr = QHBoxLayout()
        cat_hdr.addWidget(QLabel("Element Category:"))
        self.category_filter_combo = QComboBox()
        self.category_filter_combo.addItem("All Elements", "all")
        self.category_filter_combo.addItem("Paragraphs", "paragraph")
        self.category_filter_combo.addItem("Numbered Lists", "numbered_list")
        self.category_filter_combo.addItem("Tables", "table")
        self.category_filter_combo.addItem("Diagrams", "diagram")
        self.category_filter_combo.addItem("Reserved Blank Areas", "reserved")
        self.category_filter_combo.currentIndexChanged.connect(self._refresh_element_list)
        cat_hdr.addWidget(self.category_filter_combo)
        cat_hdr.addStretch()
        info_grid.addLayout(cat_hdr, 5, 0, 1, 2)

        self.element_list = QListWidget()
        self.element_list.setMaximumHeight(130)
        self.element_list.currentItemChanged.connect(self._on_element_list_selected)
        self.element_list.itemDoubleClicked.connect(lambda _it: self.edit_selected_element())
        self.element_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.element_list.customContextMenuRequested.connect(self._show_element_list_context_menu)
        info_grid.addWidget(self.element_list, 6, 0, 1, 2)

        self.doc_info_section.body_layout.addLayout(info_grid)
        ws_lay.addWidget(self.doc_info_section)

        # Central Interactive Document Editor Card
        editor_card = QFrame()
        editor_card.setObjectName("CardFrame")
        editor_lay = QVBoxLayout(editor_card)
        editor_lay.setContentsMargins(10, 8, 10, 10)
        editor_lay.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        self.page_spin = QSpinBox()
        self.page_spin.setPrefix("Page ")
        self.page_spin.setMinimum(1)
        self.page_spin.valueChanged.connect(self._on_page_changed)

        self.pass_view_combo = QComboBox()
        self.pass_view_combo.addItem("All Passes", None)
        self.pass_view_combo.currentIndexChanged.connect(self._on_pass_view_changed)

        self.cb_pen_up = QCheckBox("Pen-Up Travel")
        self.cb_pen_up.toggled.connect(self._on_pen_up_toggled)

        self.cb_snap_guides = QCheckBox("Snap Guides")
        self.cb_snap_guides.setChecked(True)
        self.cb_snap_guides.toggled.connect(self._on_snap_toggled)

        z_in = QPushButton("Zoom +")
        z_in.setProperty("secondary", True)
        z_in.clicked.connect(lambda: self.preview_widget.zoom_in())
        z_out = QPushButton("Zoom -")
        z_out.setProperty("secondary", True)
        z_out.clicked.connect(lambda: self.preview_widget.zoom_out())
        z_rst = QPushButton("Fit Page")
        z_rst.setProperty("secondary", True)
        z_rst.clicked.connect(lambda: self.preview_widget.reset_view())

        for w in (self.page_spin, self.pass_view_combo, self.cb_pen_up, self.cb_snap_guides):
            toolbar.addWidget(w)
        toolbar.addStretch()
        for w in (z_in, z_out, z_rst):
            toolbar.addWidget(w)
        editor_lay.addLayout(toolbar)

        # Quick Size Strip + Overflow Banner
        scale_row = QHBoxLayout()
        scale_row.addWidget(QLabel("Handwriting Size:"))
        self.btn_size_down = QPushButton("-5%")
        self.btn_size_down.setProperty("secondary", True)
        self.btn_size_down.clicked.connect(lambda: self.nudge_scale(-5))

        self.scale_slider = QSlider(Qt.Orientation.Horizontal)
        self.scale_slider.setRange(50, 200)
        self.scale_slider.setSingleStep(5)
        self.scale_slider.setPageStep(10)
        self.scale_slider.setValue(100)
        self.scale_slider.valueChanged.connect(self._on_size_slider_changed)
        self.scale_slider.sliderReleased.connect(self._on_size_slider_released)

        self.btn_size_up = QPushButton("+5%")
        self.btn_size_up.setProperty("secondary", True)
        self.btn_size_up.clicked.connect(lambda: self.nudge_scale(5))

        self.scale_spin = QSpinBox()
        self.scale_spin.setRange(50, 200)
        self.scale_spin.setSingleStep(5)
        self.scale_spin.setSuffix("%")
        self.scale_spin.setValue(100)
        self.scale_spin.valueChanged.connect(self._on_size_spin_changed)

        self.btn_size_reset = QPushButton("Reset (100%)")
        self.btn_size_reset.setProperty("secondary", True)
        self.btn_size_reset.clicked.connect(lambda: self.apply_handwriting_scale(100))

        self.scale_mm_label = QLabel("5.8 mm cap height")
        self.scale_mm_label.setObjectName("MutedText")

        for w in (
            self.btn_size_down,
            self.scale_slider,
            self.btn_size_up,
            self.scale_spin,
            self.btn_size_reset,
            self.scale_mm_label,
        ):
            scale_row.addWidget(w, 1 if w is self.scale_slider else 0)
        editor_lay.addLayout(scale_row)

        self.overflow_bar = QWidget()
        ov_lay = QHBoxLayout(self.overflow_bar)
        ov_lay.setContentsMargins(0, 2, 0, 2)
        self.overflow_lbl = QLabel("")
        self.overflow_lbl.setWordWrap(True)
        self.overflow_lbl.setStyleSheet("color: #9A6820; font-weight: 600;")

        btn_reduce = QPushButton("Reduce Size to Fit")
        btn_reduce.setProperty("secondary", True)
        btn_reduce.clicked.connect(self._fix_reduce_size_for_ruled)
        btn_widen = QPushButton("Increase Rule Spacing (+2 mm)")
        btn_widen.setProperty("secondary", True)
        btn_widen.clicked.connect(self._fix_increase_rule_spacing)
        btn_override = QPushButton("Allow Overflow")
        btn_override.setProperty("secondary", True)
        btn_override.clicked.connect(self._fix_allow_ruled_overflow)

        ov_lay.addWidget(self.overflow_lbl, 1)
        ov_lay.addWidget(btn_reduce)
        ov_lay.addWidget(btn_widen)
        ov_lay.addWidget(btn_override)
        self.overflow_bar.setVisible(False)
        editor_lay.addWidget(self.overflow_bar)

        self.preview_widget = StrokePreviewWidget()
        self.preview_widget.setMinimumSize(460, 420)
        self.preview_widget.set_theme_name(container.config.theme)
        self.preview_widget.element_selected.connect(self._on_canvas_element_selected)
        self.preview_widget.multi_selection_changed.connect(self._on_canvas_multi_selection_changed)
        self._multi_selected_items: list[tuple[str, str]] = []
        self.preview_widget.text_moved.connect(self._on_canvas_text_moved)
        self.preview_widget.table_moved.connect(self._on_canvas_table_moved)
        self.preview_widget.table_resized.connect(self._on_canvas_table_resized)
        self.preview_widget.diagram_moved.connect(self._on_canvas_diagram_moved)
        self.preview_widget.diagram_resized.connect(self._on_canvas_diagram_resized)
        self.preview_widget.inline_text_committed.connect(self._on_inline_text_committed)
        self.preview_widget.inline_cell_committed.connect(self._on_inline_cell_committed)
        if hasattr(self.preview_widget, "library_diagram_dropped"):
            self.preview_widget.library_diagram_dropped.connect(self.insert_library_diagram_by_uid)
        self.preview_widget.request_move_prev_page.connect(lambda: self.move_selected_to_previous_page(interactive=True))
        self.preview_widget.request_move_next_page.connect(lambda: self.move_selected_to_next_page(interactive=True))
        self.preview_widget.request_move_to_page.connect(self._prompt_move_element_page)
        self.preview_widget.request_duplicate_element.connect(self.duplicate_selected_element)
        self.preview_widget.request_delete_element.connect(lambda: self.delete_selected_element(confirm=True))
        editor_lay.addWidget(self.preview_widget, 1)
        ws_lay.addWidget(editor_card)

        # Collapsible Section 2: Handwriting Controls (2-column slider grid, NO nested scroll area!)
        self.controls_section = CollapsibleSection("Handwriting Controls", expanded=True)
        ctrl_top = QHBoxLayout()
        ctrl_top.setSpacing(8)
        ctrl_top.addWidget(QLabel("Preset:"))
        self.preset_combo = QComboBox()
        self.preset_combo.addItems(HUMANIZATION_PRESETS + ["Custom"])
        self.preset_combo.currentTextChanged.connect(self._on_preset_changed)
        ctrl_top.addWidget(self.preset_combo, 1)

        self.btn_reset_hum = QPushButton("Reset All Settings")
        self.btn_reset_hum.setProperty("secondary", True)
        self.btn_reset_hum.clicked.connect(self.reset_humanization_settings)

        self.btn_regen_seed = QPushButton("Regenerate (New Seed)")
        self.btn_regen_seed.clicked.connect(self.regenerate_new_seed)

        self.btn_save_style = QPushButton("Save Style...")
        self.btn_save_style.setProperty("secondary", True)
        self.btn_save_style.clicked.connect(self._save_custom_style)

        self.btn_load_style = QPushButton("Load Style...")
        self.btn_load_style.setProperty("secondary", True)
        self.btn_load_style.clicked.connect(self._load_custom_style)

        for b in (self.btn_reset_hum, self.btn_regen_seed, self.btn_save_style, self.btn_load_style):
            ctrl_top.addWidget(b)
        self.controls_section.body_layout.addLayout(ctrl_top)

        sliders_grid = QGridLayout()
        sliders_grid.setHorizontalSpacing(18)
        sliders_grid.setVerticalSpacing(8)

        self._hum_sliders: dict[str, tuple[QSlider, QLabel, str]] = {}
        slider_specs = [
            ("cursive_connection_pct", "Cursive Connection", 0, 100, 60, "%"),
            ("curve_smoothness_pct", "Curve Smoothness", 0, 100, 60, "%"),
            ("letter_curvature_pct", "Letter Curvature", 0, 100, 55, "%"),
            ("natural_variation_pct", "Natural Variation", 0, 100, 35, "%"),
            ("slant_adjustment_deg", "Slant Adjustment", -20, 20, 0, "°"),
            ("baseline_variation_pct", "Baseline Variation", 0, 100, 25, "%"),
            ("letter_spacing_pct", "Letter Spacing", 50, 200, 100, "%"),
            ("word_spacing_pct", "Word Spacing", 50, 200, 100, "%"),
            ("loop_style_pct", "Loop Style", 0, 100, 50, "%"),
            ("entry_exit_length_pct", "Entry & Exit Stroke Length", 0, 200, 100, "%"),
            ("stroke_thickness_pct", "Stroke Thickness (Preview Only)", 50, 150, 100, "%"),
            ("handwriting_scale_pct", "Handwriting Size", 50, 200, 100, "%"),
        ]
        for idx_s, (field_name, title, lo, hi, default_val, unit) in enumerate(slider_specs):
            cell = QVBoxLayout()
            cell.setSpacing(2)
            hdr = QHBoxLayout()
            lbl_name = QLabel(title)
            lbl_val = QLabel(f"{default_val}{unit}")
            lbl_val.setStyleSheet("font-weight: 600;")
            hdr.addWidget(lbl_name)
            hdr.addStretch()
            hdr.addWidget(lbl_val)

            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(lo, hi)
            sl.setSingleStep(5 if hi >= 100 else 1)
            sl.setValue(default_val)
            sl.valueChanged.connect(lambda val, fn=field_name: self._on_hum_slider_changed(fn, val))
            sl.sliderReleased.connect(self._on_hum_slider_released)

            cell.addLayout(hdr)
            cell.addWidget(sl)
            self._hum_sliders[field_name] = (sl, lbl_val, unit)
            sliders_grid.addLayout(cell, idx_s // 2, idx_s % 2)

        self.controls_section.body_layout.addLayout(sliders_grid)
        ws_lay.addWidget(self.controls_section)

        # Collapsible Section 3: Quality Evaluation
        self.quality_section = CollapsibleSection("Quality Evaluation", expanded=False)
        self.quality_summary_lbl = QLabel("Generate handwriting to view measured feature consistency and glyph coverage.")
        self.quality_summary_lbl.setWordWrap(True)
        self.quality_warn_lbl = QLabel("")
        self.quality_warn_lbl.setWordWrap(True)
        self.quality_warn_lbl.setStyleSheet("color: #9A6820; font-weight: 600;")
        self.quality_section.body_layout.addWidget(self.quality_summary_lbl)
        self.quality_section.body_layout.addWidget(self.quality_warn_lbl)
        ws_lay.addWidget(self.quality_section)

        ws_lay.addStretch()
        self.workspace_scroll.setWidget(self.workspace_content)
        outer_split.addWidget(self.workspace_scroll, 3)

        # 2. Right Floating/Pinned Panel: Compact Page Preview + Page Thumbnail Navigator
        right_panel = QWidget()
        right_panel.setMinimumWidth(250)
        right_panel.setMaximumWidth(310)
        right_lay = QVBoxLayout(right_panel)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(8)

        self.page_preview_section = CollapsibleSection("Page Preview", expanded=True)
        self.compact_thumbnail = CompactPageThumbnailWidget()
        self.compact_thumbnail.set_theme_name(container.config.theme)
        self.compact_thumbnail.open_full_requested.connect(self.open_full_preview)

        self.btn_open_full_preview = QPushButton("Open Full Preview")
        self.btn_open_full_preview.clicked.connect(self.open_full_preview)
        self.btn_open_full_preview.setToolTip("Open separate synchronized Full-Page Preview Window")

        self.page_thumbnails = PageThumbnailNavigator()
        self.page_thumbnails.set_theme_name(container.config.theme)
        self.page_thumbnails.page_selected.connect(self._on_thumbnail_page_clicked)
        self.page_thumbnails.diagram_move_to_page.connect(self.move_diagram_to_page)

        self.page_preview_section.body_layout.addWidget(self.compact_thumbnail)
        self.page_preview_section.body_layout.addWidget(self.btn_open_full_preview)
        self.page_preview_section.body_layout.addWidget(self.page_thumbnails, 1)
        right_lay.addWidget(self.page_preview_section, 1)

        outer_split.addWidget(right_panel, 1)
        self.root_layout.addLayout(outer_split, 1)

        # Keyboard shortcuts for interactive document editing
        sc_undo = QShortcut(QKeySequence("Ctrl+Z"), self)
        sc_undo.activated.connect(self.undo_document_edit)
        sc_redo = QShortcut(QKeySequence("Ctrl+Y"), self)
        sc_redo.activated.connect(self.redo_document_edit)
        sc_del = QShortcut(QKeySequence(Qt.Key.Key_Delete), self)
        sc_del.activated.connect(lambda: self.delete_selected_element(confirm=True))

        # Subscribe to authoritative DocumentEditorBridge
        bridge = container.editor_bridge
        bridge.document_changed.connect(self._on_bridge_document_changed)
        bridge.selection_changed.connect(self._on_bridge_selection_changed)
        bridge.page_changed.connect(self._on_bridge_page_changed)

    def set_theme_name(self, theme_name: str) -> None:
        self.preview_widget.set_theme_name(theme_name)
        self.compact_thumbnail.set_theme_name(theme_name)
        self.page_thumbnails.set_theme_name(theme_name)
        if self._full_preview_window is not None:
            self._full_preview_window.set_theme_name(theme_name)

    def open_full_preview(self) -> FullPagePreviewWindow:
        """Open (or focus and refresh) the synchronized standalone Full-Page Preview Window."""
        if self._full_preview_window is None:
            self._full_preview_window = FullPagePreviewWindow(self.container, self)
            self._full_preview_window.save_requested.connect(self.save_project_requested.emit)
        self._full_preview_window.set_theme_name(self.container.config.theme)
        self._full_preview_window.refresh_from_state()
        self._full_preview_window.show()
        self._full_preview_window.raise_()
        self._full_preview_window.activateWindow()
        return self._full_preview_window

    def on_activated(self) -> None:
        st = self.container.active_state
        pc = st.page_config
        hum = st.synthesis_config.humanization.model_copy(
            update={"handwriting_scale_pct": pc.handwriting_scale_pct}
        )
        st.synthesis_config.humanization = hum
        self._sync_all_controls(hum)
        self.preview_widget.set_stroke_thickness_pct(hum.stroke_thickness_pct)
        self._refresh_overflow_bar()

        doc = ensure_drawing_document(st)
        traj = st.trajectories
        if traj is None or not traj.pages or doc is None or not doc.pages:
            self.preview_widget.set_plotter_overlay()
            self.preview_widget.set_drawing_page(None, None)
            self.compact_thumbnail.set_page_data(
                drawing_page=None,
                page_traj=None,
                page_index=0,
                page_count=1,
            )
            self.page_thumbnails.refresh(drawing_doc=None, trajectories=None, selected_page_index=0)
            self.stats_label.setText(
                "No trajectories generated yet. Confirm Page Configuration before generating handwriting."
            )
            self.quality_summary_lbl.setText("No generation data yet.")
            self.quality_warn_lbl.setText("")
            self.page_spin.setMaximum(1)
            self._refresh_approval_label()
            self._refresh_inspector_controls()
            return

        baseline_key = (st.document_text, st.active_profile_id or -1, int(getattr(st, "_text_revision", 0)))
        if self._initial_baseline_page is None or self._last_baseline_key != baseline_key:
            self._initial_baseline_page = traj.pages[0].model_copy(deep=True)
            self._last_baseline_key = baseline_key

        current_page_idx = min(max(0, st.selected_page_index), len(traj.pages) - 1)
        st.selected_page_index = current_page_idx
        self.page_spin.blockSignals(True)
        self.page_spin.setMaximum(len(traj.pages))
        self.page_spin.setValue(current_page_idx + 1)
        self.page_spin.blockSignals(False)
        self._show_page(current_page_idx)
        self._refresh_quality_summary()
        self.container.editor_bridge.notify_document_changed()

    def _sync_all_controls(self, hum: HumanizationSettings) -> None:
        self._syncing_controls = True
        try:
            self.preset_combo.setCurrentText(hum.active_preset)
            self.scale_slider.setValue(hum.handwriting_scale_pct)
            self.scale_spin.setValue(hum.handwriting_scale_pct)
            cap = self.container.active_state.page_config.scaled_writing_size_mm()
            self.scale_mm_label.setText(f"{cap:.1f} mm cap height")
            for field_name, (sl, lbl, unit) in self._hum_sliders.items():
                val = int(round(getattr(hum, field_name)))
                sl.setValue(val)
                lbl.setText(f"{val}{unit}")
        finally:
            self._syncing_controls = False

    def _on_preset_changed(self, preset_name: str) -> None:
        if self._syncing_controls or preset_name not in HUMANIZATION_PRESETS:
            return
        st = self.container.active_state
        new_hum = st.synthesis_config.humanization.apply_preset(preset_name)  # type: ignore[arg-type]
        self.apply_humanization_settings(new_hum)

    def _on_hum_slider_changed(
        self,
        field_name: str,
        value: int,
        *,
        source_slider: QSlider | None = None,
    ) -> None:
        if self._syncing_controls:
            return
        sl, lbl, unit = self._hum_sliders[field_name]
        lbl.setText(f"{value}{unit}")
        st = self.container.active_state
        hum = st.synthesis_config.humanization.model_copy()

        setattr(hum, field_name, float(value) if field_name == "slant_adjustment_deg" else int(value))
        if field_name == "handwriting_scale_pct":
            snapped = max(50, min(200, int(round(value / 5.0) * 5)))
            hum.handwriting_scale_pct = snapped
            self._syncing_controls = True
            try:
                self.scale_slider.setValue(snapped)
                self.scale_spin.setValue(snapped)
                pc = st.page_config.model_copy(update={"handwriting_scale_pct": snapped})
                st.page_config = pc
                self.scale_mm_label.setText(f"{pc.scaled_writing_size_mm():.1f} mm cap height")
            finally:
                self._syncing_controls = False

        if field_name != "stroke_thickness_pct":
            hum.active_preset = "Custom"
            self._syncing_controls = True
            try:
                self.preset_combo.setCurrentText("Custom")
            finally:
                self._syncing_controls = False

        st.synthesis_config.humanization = hum
        st.synthesis_config.natural_variation = hum.natural_variation_pct / 100.0
        st.dirty = True

        if field_name == "stroke_thickness_pct":
            self.preview_widget.set_stroke_thickness_pct(value)
            if self._full_preview_window is not None:
                self._full_preview_window.canvas.set_stroke_thickness_pct(value)
            return

        # Always debounce interactive slider movement and check the ACTUAL slider being dragged
        # (fixes bug where dragging scale_slider checked the hidden/separate hum slider's isSliderDown()).
        _active_sl = source_slider if source_slider is not None else sl
        self._regen_seq += 1
        if _active_sl.isSliderDown():
            self._debounce_timer.setInterval(300)
        else:
            self._debounce_timer.setInterval(220)
        self._debounce_timer.start()

    def _on_hum_slider_released(self) -> None:
        if self._debounce_timer.isActive():
            self._debounce_timer.stop()
            self._regenerate_from_controls(async_mode=True)

    def apply_humanization_settings(self, hum: HumanizationSettings, *, async_mode: bool = False) -> None:
        st = self.container.active_state
        st.synthesis_config.humanization = hum
        st.synthesis_config.natural_variation = hum.natural_variation_pct / 100.0
        pc = st.page_config.model_copy(update={"handwriting_scale_pct": hum.handwriting_scale_pct})
        st.page_config = pc
        st.dirty = True
        self.preview_widget.set_stroke_thickness_pct(hum.stroke_thickness_pct)
        self._sync_all_controls(hum)
        self._refresh_overflow_bar()
        self._regenerate_from_controls(async_mode=async_mode)

    def reset_humanization_settings(self) -> None:
        self.apply_humanization_settings(HumanizationSettings.defaults())

    def regenerate_new_seed(self) -> None:
        st = self.container.active_state
        st.synthesis_config.seed = random.randint(1, 99999999)
        st.dirty = True
        self._regenerate_from_controls(async_mode=True)

    def _commit_regenerated_result(
        self,
        drawing_doc,
        trajectories,
        *,
        text_rev: int,
    ) -> None:
        st = self.container.active_state
        st.drawing_document = drawing_doc
        st.trajectories = trajectories
        st.generated_text_revision = text_rev
        st.selected_element_kind = ""
        st.selected_element_id = ""
        current_page = min(max(0, st.selected_page_index), max(0, len(trajectories.pages) - 1))
        st.selected_page_index = current_page

        self.page_spin.blockSignals(True)
        self.page_spin.setMaximum(max(1, len(trajectories.pages)))
        self.page_spin.setValue(current_page + 1)
        self.page_spin.blockSignals(False)

        self._show_page(current_page, reset_zoom=False)
        self._refresh_quality_summary()
        self.container.editor_bridge.notify_document_changed()
        self.state_changed.emit()
        self.status_message.emit(
            f"Updated handwriting ({trajectories.total_pages} page(s), "
            f"{trajectories.total_writing_length_mm():.1f} mm writing path, seed={trajectories.seed})."
        )

    def _regenerate_from_controls(self, *, async_mode: bool = False) -> None:
        st = self.container.active_state
        if not st.document_text.strip() and not st.detected_diagrams:
            return
        if not st.page_config.is_confirmed and st.trajectories is None:
            return

        if not async_mode:
            self._regen_seq += 1
            text_rev = int(getattr(st, "_text_revision", 0))
            drawing_doc, trajectories = generate_trajectories_sync(self.container)
            self._commit_regenerated_result(drawing_doc, trajectories, text_rev=text_rev)
            return

        # Single-flight + latest-request-wins async background synthesis:
        # Never block the Qt main thread and never pile up concurrent regeneration jobs.
        if self._regen_in_flight:
            self._regen_pending = True
            return

        self._regen_in_flight = True
        self._regen_pending = False
        req_seq = self._regen_seq
        expected_text = st.document_text
        expected_text_rev = int(getattr(st, "_text_revision", 0))

        def _work():
            return generate_trajectories_sync(self.container, text_override=expected_text)

        def _done(result) -> None:
            self._regen_in_flight = False
            cur_st = self.container.active_state
            cur_text_rev = int(getattr(cur_st, "_text_revision", 0))
            is_stale = (
                req_seq != self._regen_seq
                or self._regen_pending
                or cur_text_rev != expected_text_rev
                or cur_st.document_text != expected_text
            )
            if is_stale:
                if self._regen_pending:
                    self._regen_pending = False
                    self._regenerate_from_controls(async_mode=True)
                return
            drawing_doc, trajectories = result
            self._commit_regenerated_result(drawing_doc, trajectories, text_rev=expected_text_rev)

        def _err(_msg: str) -> None:
            self._regen_in_flight = False
            if self._regen_pending:
                self._regen_pending = False
                self._regenerate_from_controls(async_mode=True)

        self.run_background(
            _work,
            busy_message="Updating handwriting preview...",
            on_success=_done,
            on_error=_err,
        )

    # --- Quick Size Strip Handlers ---
    def nudge_scale(self, delta: int) -> None:
        snapped = round((self.scale_spin.value() + delta) / 5.0) * 5
        self.apply_handwriting_scale(max(50, min(200, int(snapped))))

    def _on_size_slider_changed(self, value: int) -> None:
        if self._syncing_controls:
            return
        snapped = max(50, min(200, int(round(value / 5.0) * 5)))
        self._on_hum_slider_changed("handwriting_scale_pct", snapped, source_slider=self.scale_slider)

    def _on_size_slider_released(self) -> None:
        self._on_hum_slider_released()

    def _on_size_spin_changed(self, value: int) -> None:
        if self._syncing_controls:
            return
        snapped = max(50, min(200, int(round(value / 5.0) * 5)))
        self.apply_handwriting_scale(snapped)

    def apply_handwriting_scale(self, pct: int) -> None:
        clamped = max(50, min(200, int(round(pct / 5.0) * 5)))
        hum = self.container.active_state.synthesis_config.humanization.model_copy(
            update={"handwriting_scale_pct": clamped}
        )
        self.apply_humanization_settings(hum)

    def _refresh_approval_label(self) -> None:
        st = self.container.active_state
        if st.trajectories is None or not st.trajectories.pages:
            self.approval_status_lbl.setText("Preview Status: Generate handwriting first before approving.")
            self.approval_status_lbl.setStyleSheet("color: #9A6820; font-weight: 600;")
            self.gcode_btn.setEnabled(False)
            return
        self.gcode_btn.setEnabled(True)
        if st.preview_approved:
            self.approval_status_lbl.setText("Preview Status: APPROVED — Ready to export G-code.")
            self.approval_status_lbl.setStyleSheet("color: #2E7D4F; font-weight: 600;")
        else:
            self.approval_status_lbl.setText(
                "Preview Status: Pending Approval — Inspect boundaries/warnings, then click 'Approve Preview & Export G-Code'."
            )
            self.approval_status_lbl.setStyleSheet("color: #9A6820; font-weight: 600;")

    def approve_preview(self) -> bool:
        """Mark the current preview as explicitly approved after checking bounds."""
        st = self.container.active_state
        traj = st.trajectories
        if traj is None or not traj.pages:
            QMessageBox.warning(self, "No Preview", "Generate a handwriting preview before approving.")
            return False
        machine = st.active_machine
        if machine is not None:
            enable_mp = getattr(st.gcode_config, "enable_multipass", True)
            clipped_pages: list[str] = []
            for p_idx, pg in enumerate(traj.pages):
                rep = inspect_page_printable_bounds(
                    pg,
                    machine,
                    orientation=st.page_config.orientation,
                    enable_multipass=enable_mp,
                )
                if rep.has_overflow:
                    clipped_pages.append(
                        f"Page {p_idx + 1}: {len(rep.out_of_bounds_stroke_indices)} stroke(s) clip printable bounds"
                    )
            if clipped_pages:
                resp = QMessageBox.warning(
                    self,
                    "Printable Boundary Warning",
                    "Some strokes fall outside the printer's safe printable area or sheet:\n• "
                    + "\n• ".join(clipped_pages)
                    + "\n\nApprove preview anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if resp != QMessageBox.StandardButton.Yes:
                    return False
        st.mark_preview_approved(True)
        self._refresh_approval_label()
        self.state_changed.emit()
        self.status_message.emit("Handwriting preview approved. Ready to export G-code.")
        return True

    def approve_preview_and_proceed(self) -> None:
        if self.approve_preview():
            self.navigate_requested.emit("gcode_generator")

    def _refresh_overflow_bar(self) -> None:
        overflows, msg = self.container.active_state.page_config.check_ruled_overflow()
        st = self.container.active_state
        extra_msgs: list[str] = []
        if overflows and msg:
            extra_msgs.append(msg)
        machine = st.active_machine
        traj = st.trajectories
        idx = st.selected_page_index
        if machine is not None and traj is not None and 0 <= idx < len(traj.pages):
            rep = inspect_page_printable_bounds(
                traj.pages[idx],
                machine,
                orientation=st.page_config.orientation,
                enable_multipass=getattr(st.gcode_config, "enable_multipass", True),
            )
            extra_msgs.extend(rep.warnings)
        self.overflow_bar.setVisible(bool(extra_msgs))
        self.overflow_lbl.setText(" | ".join(extra_msgs))

    def _fix_reduce_size_for_ruled(self) -> None:
        pc = self.container.active_state.page_config
        max_h = pc.max_safe_writing_size_for_ruled()
        fit_pct = max(50, min(200, int((max_h / max(0.5, pc.base_writing_size_mm)) * 100 // 5 * 5)))
        self.apply_handwriting_scale(fit_pct)

    def _fix_increase_rule_spacing(self) -> None:
        pc = self.container.active_state.page_config.model_copy()
        pc.rule_spacing_mm = min(40.0, pc.rule_spacing_mm + 2.0)
        self.container.active_state.page_config = pc
        self.apply_handwriting_scale(pc.handwriting_scale_pct)

    def _fix_allow_ruled_overflow(self) -> None:
        pc = self.container.active_state.page_config.model_copy()
        pc.allow_ruled_overflow = True
        self.container.active_state.page_config = pc
        self.apply_handwriting_scale(pc.handwriting_scale_pct)

    # --- Interactive Authoritative Editing & Cross-Window Synchronization ---
    def _on_pen_up_toggled(self, val: bool) -> None:
        self.preview_widget.set_show_pen_up(val)
        if self._full_preview_window is not None:
            self._full_preview_window.cb_pen_up.setChecked(val)

    def _on_snap_toggled(self, val: bool) -> None:
        self.preview_widget.set_snap_enabled(val)
        if self._full_preview_window is not None:
            self._full_preview_window.cb_snap.setChecked(val)

    def _on_canvas_element_selected(self, kind: str, element_id: str) -> None:
        st = self.container.active_state
        st.selected_element_kind = kind
        st.selected_element_id = element_id
        # notify_selection_changed triggers _on_bridge_selection_changed -> single refresh
        self.container.editor_bridge.notify_selection_changed(st.selected_page_index, kind, element_id)

    def _on_canvas_text_moved(self, block_id: str, dx_mm: float, dy_mm: float) -> None:
        st = self.container.active_state
        text_ids = self._selected_text_block_ids()
        if len(text_ids) > 1 and block_id in text_ids:
            saved_sel = list(self._authoritative_selected_items())
            res = move_text_blocks(st, st.selected_page_index, text_ids, dx_mm, dy_mm, machine=st.active_machine)
            self._apply_edit_result(res)
            if res.ok:
                self._multi_selected_items = saved_sel
                self.preview_widget.set_multi_selection(saved_sel)
                self._refresh_inspector_controls()
            return
        res = move_text_block(st, st.selected_page_index, block_id, dx_mm, dy_mm, machine=st.active_machine)
        self._apply_edit_result(res)

    def _on_canvas_table_moved(self, table_id: str, dx_mm: float, dy_mm: float) -> None:
        st = self.container.active_state
        res = move_table_block(st, st.selected_page_index, table_id, dx_mm, dy_mm, machine=st.active_machine)
        self._apply_edit_result(res)

    def _on_canvas_table_resized(self, table_id: str, new_w_mm: float) -> None:
        st = self.container.active_state
        res = resize_table_block(
            st,
            st.selected_page_index,
            table_id,
            new_w_mm,
            synthesizer=self.container.synthesizer,
            machine=st.active_machine,
        )
        self._apply_edit_result(res)

    def _on_canvas_diagram_moved(self, diagram_id: str, dx_mm: float, dy_mm: float) -> None:
        st = self.container.active_state
        res = move_diagram_block(st, st.selected_page_index, diagram_id, dx_mm, dy_mm, machine=st.active_machine)
        self._apply_edit_result(res)

    def _on_canvas_diagram_resized(self, diagram_id: str, new_w_mm: float) -> None:
        st = self.container.active_state
        res = resize_diagram_block(st, st.selected_page_index, diagram_id, new_w_mm, machine=st.active_machine)
        self._apply_edit_result(res)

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
        self._apply_edit_result(res)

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
        self._apply_edit_result(res)

    def move_diagram_to_page(self, src_page_idx: int, dest_page_idx: int, diagram_id: str) -> DocumentEditResult:
        return self._execute_element_page_transfer(
            src_page_idx,
            dest_page_idx,
            "diagram",
            diagram_id,
            create_if_missing=False,
            interactive=False,
        )

    def _execute_element_page_transfer(
        self,
        src_page_idx: int,
        dest_page_idx: int,
        kind: str,
        element_id: str,
        *,
        create_if_missing: bool = False,
        interactive: bool = True,
    ) -> DocumentEditResult:
        st = self.container.active_state
        res = move_element_between_pages(
            st,
            src_page_idx,
            dest_page_idx,
            kind,
            element_id,
            create_if_missing=create_if_missing,
            machine=st.active_machine,
        )
        if res.ok or not interactive or not res.overflow_code:
            self._apply_edit_result(res, show_dialog=interactive)
            return res

        action = prompt_overflow_resolution(self, res, f"{kind} '{element_id}'")
        if action == "shrink":
            res_shrink = shrink_element_to_fit_page(
                st,
                src_page_idx,
                dest_page_idx,
                kind,
                element_id,
                create_if_missing=create_if_missing,
                synthesizer=self.container.synthesizer,
                machine=st.active_machine,
            )
            self._apply_edit_result(res_shrink)
            return res_shrink
        if action == "move_another":
            self._prompt_move_element_page()
        return res

    def _on_canvas_multi_selection_changed(self, items: list) -> None:
        self._multi_selected_items = [
            (str(pair[0]), str(pair[1])) for pair in items if isinstance(pair, (tuple, list)) and len(pair) == 2
        ]

    def _authoritative_selected_items(self) -> list[tuple[str, str]]:
        """Single authoritative selection source shared by Delete and Move Prev/Next."""
        items = list(dict.fromkeys((k, eid) for k, eid in self._multi_selected_items if k and eid))
        if not items:
            canvas_items = self.preview_widget.selected_items()
            items = list(dict.fromkeys((k, eid) for k, eid in canvas_items if k and eid))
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
        self.preview_widget.set_multi_selection([])

    def _selected_text_block_ids(self) -> list[str]:
        return list(dict.fromkeys(eid for kind, eid in self._authoritative_selected_items() if kind == "text" and eid))

    def move_selected_to_previous_page(self, *, interactive: bool = True) -> DocumentEditResult:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        text_ids = self._selected_text_block_ids()
        if doc is None or (len(text_ids) <= 1 and not (st.selected_element_kind and st.selected_element_id)):
            return DocumentEditResult(ok=False, message="No element selected.")
        if st.selected_page_index <= 0:
            res = DocumentEditResult(ok=False, message="Selected element(s) are already on Page 1.")
            if interactive:
                self._apply_edit_result(res)
            return res
        if len(text_ids) > 1:
            res = move_text_blocks_between_pages(
                st,
                st.selected_page_index,
                st.selected_page_index - 1,
                text_ids,
                create_if_missing=False,
                machine=st.active_machine,
            )
            if res.ok:
                self._clear_all_selection_state()
            self._apply_edit_result(res, show_dialog=interactive)
            return res
        return self._execute_element_page_transfer(
            st.selected_page_index,
            st.selected_page_index - 1,
            st.selected_element_kind,
            st.selected_element_id,
            create_if_missing=False,
            interactive=interactive,
        )

    def move_selected_to_next_page(self, *, interactive: bool = True) -> DocumentEditResult:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        text_ids = self._selected_text_block_ids()
        if doc is None or (len(text_ids) <= 1 and not (st.selected_element_kind and st.selected_element_id)):
            return DocumentEditResult(ok=False, message="No element selected.")
        dest_idx = st.selected_page_index + 1
        create_new = False
        if dest_idx >= len(doc.pages):
            if interactive:
                label = f"{len(text_ids)} selected text blocks" if len(text_ids) > 1 else "the selected element"
                reply = QMessageBox.question(
                    self,
                    "Create New Page",
                    f"Page {dest_idx + 1} does not exist yet.\n\n"
                    f"Create a new page using the current page configuration and move {label} there?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Yes,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return DocumentEditResult(ok=False, message="Page creation cancelled.")
            create_new = True
        if len(text_ids) > 1:
            res = move_text_blocks_between_pages(
                st,
                st.selected_page_index,
                dest_idx,
                text_ids,
                create_if_missing=create_new,
                machine=st.active_machine,
            )
            if res.ok:
                self._clear_all_selection_state()
            self._apply_edit_result(res, show_dialog=interactive)
            return res
        return self._execute_element_page_transfer(
            st.selected_page_index,
            dest_idx,
            st.selected_element_kind,
            st.selected_element_id,
            create_if_missing=create_new,
            interactive=interactive,
        )

    def _prompt_move_element_page(self) -> None:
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
        if dest is None:
            return
        dest_idx, create_new = dest
        self._execute_element_page_transfer(
            st.selected_page_index,
            dest_idx,
            st.selected_element_kind,
            st.selected_element_id,
            create_if_missing=create_new,
            interactive=True,
        )

    def duplicate_selected_element(self) -> DocumentEditResult:
        st = self.container.active_state
        if not (st.selected_element_kind and st.selected_element_id):
            return DocumentEditResult(ok=False, message="No element selected.")
        res = duplicate_element(
            st,
            st.selected_page_index,
            st.selected_element_kind,
            st.selected_element_id,
            machine=st.active_machine,
        )
        self._apply_edit_result(res)
        return res

    def _show_element_list_context_menu(self, pos) -> None:
        item = self.element_list.itemAt(pos)
        if item is not None:
            self.element_list.setCurrentItem(item)
        st = self.container.active_state
        has_sel = bool(st.selected_element_kind and st.selected_element_id)
        menu = QMenu(self)
        act_prev = menu.addAction("Move to Previous Page")
        act_prev.setEnabled(has_sel and st.selected_page_index > 0)
        act_prev.triggered.connect(lambda: self.move_selected_to_previous_page(interactive=True))

        act_next = menu.addAction("Move to Next Page")
        act_next.setEnabled(has_sel)
        act_next.triggered.connect(lambda: self.move_selected_to_next_page(interactive=True))

        act_page = menu.addAction("Move to Page...")
        act_page.setEnabled(has_sel)
        act_page.triggered.connect(self._prompt_move_element_page)

        menu.addSeparator()
        act_dup = menu.addAction("Duplicate")
        act_dup.setEnabled(has_sel)
        act_dup.triggered.connect(self.duplicate_selected_element)

        act_del = menu.addAction("Delete")
        act_del.setEnabled(has_sel)
        act_del.triggered.connect(lambda: self.delete_selected_element(confirm=True))
        menu.exec(self.element_list.viewport().mapToGlobal(pos))

    def open_diagram_library_selector(self) -> None:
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
        self._apply_edit_result(res)

    def insert_library_diagram_by_uid(self, diagram_uid: str) -> None:
        rec = self.container.repo.get_library_diagram(diagram_uid)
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
        self._apply_edit_result(res)

    def _prompt_edit_text_block_dialog(self, initial_text: str) -> tuple[str, bool]:
        dlg = QDialog(self)
        dlg.setWindowTitle("Edit Text Block")
        dlg.resize(520, 260)
        lay = QVBoxLayout(dlg)
        hint = QLabel(
            "Edit handwriting text (Enter or Ctrl+Enter to apply, Shift+Enter for new line, empty to delete):"
        )
        hint.setWordWrap(True)
        lay.addWidget(hint)

        class _ApplyOnEnterTextEdit(QPlainTextEdit):
            def keyPressEvent(self, event) -> None:
                if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter} and not (
                    event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                ):
                    dlg.accept()
                    return
                super().keyPressEvent(event)

        ed = _ApplyOnEnterTextEdit(initial_text, dlg)
        ed.setMinimumHeight(140)
        cursor = ed.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        ed.setTextCursor(cursor)
        lay.addWidget(ed, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton("Cancel", dlg)
        cancel_btn.setProperty("secondary", True)
        cancel_btn.clicked.connect(dlg.reject)
        apply_btn = QPushButton("Apply", dlg)
        apply_btn.setDefault(True)
        apply_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(apply_btn)
        lay.addLayout(btn_row)

        ok = dlg.exec() == QDialog.DialogCode.Accepted
        return ed.toPlainText(), ok

    def edit_selected_element(self) -> None:
        st = self.container.active_state
        doc = st.drawing_document
        if doc is None or not (0 <= st.selected_page_index < len(doc.pages)):
            return
        dpage = doc.pages[st.selected_page_index]
        kind, eid = st.selected_element_kind, st.selected_element_id
        if kind == "table" and eid:
            tbl = next((t for t in dpage.table_blocks if t.table_id == eid), None)
            if tbl is None:
                return
            dlg = TableEditorDialog(tbl, self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                updated = dlg.build_updated_table()
                res = update_table_structure(
                    st,
                    st.selected_page_index,
                    updated,
                    synthesizer=self.container.synthesizer,
                    machine=st.active_machine,
                )
                self._apply_edit_result(res)
        elif kind == "text" and eid:
            tb = next((t for t in dpage.text_blocks if t.id == eid), None)
            if tb is None:
                return
            new_txt, ok = self._prompt_edit_text_block_dialog(tb.text)
            if ok:
                res = edit_text_block_with_format(
                    st,
                    st.selected_page_index,
                    eid,
                    new_txt,
                    synthesizer=self.container.synthesizer,
                    machine=st.active_machine,
                )
                self._apply_edit_result(res)
        elif kind == "diagram" and eid:
            st.selected_diagram_id = eid
            self.navigate_requested.emit("diagram_editor")

    def _reorder_selected(self, delta: int) -> None:
        st = self.container.active_state
        if not (st.selected_element_kind and st.selected_element_id):
            return
        res = reorder_page_element(
            st,
            st.selected_page_index,
            st.selected_element_kind,
            st.selected_element_id,
            delta,
            machine=st.active_machine,
        )
        self._apply_edit_result(res)

    def _on_element_list_selected(self, current: QListWidgetItem | None, _prev) -> None:
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole)
        if not data or not isinstance(data, tuple):
            return
        kind, eid = data
        st = self.container.active_state
        if st.selected_element_kind == kind and st.selected_element_id == eid:
            return
        st.selected_element_kind = kind
        st.selected_element_id = eid
        self.preview_widget.set_selection(kind, eid)
        self.container.editor_bridge.notify_selection_changed(st.selected_page_index, kind, eid)
        self._refresh_inspector_controls()

    def undo_document_edit(self) -> DocumentEditResult:
        res = undo_edit(self.container.active_state)
        self._apply_edit_result(res)
        return res

    def redo_document_edit(self) -> DocumentEditResult:
        res = redo_edit(self.container.active_state)
        self._apply_edit_result(res)
        return res

    def delete_selected_element(self, *, confirm: bool = True) -> DocumentEditResult:
        st = self.container.active_state
        items = self._authoritative_selected_items()
        if not items:
            return DocumentEditResult(ok=False, message="No element selected.")
        if len(items) > 1:
            prompt = f"Delete all {len(items)} selected elements from Page {st.selected_page_index + 1}?"
            if confirm and not confirm_destructive_action(self, "Delete Elements", prompt):
                return DocumentEditResult(ok=False, message="Deletion cancelled.")
            res = delete_elements(st, st.selected_page_index, items, machine=st.active_machine)
            if res.ok:
                self._clear_all_selection_state()
            self._apply_edit_result(res)
            return res
        kind, eid = items[0]
        if confirm and not confirm_destructive_action(
            self,
            "Delete Element",
            f"Delete selected {kind} element '{eid}' from Page {st.selected_page_index + 1}?",
        ):
            return DocumentEditResult(ok=False, message="Deletion cancelled.")
        res = delete_element(st, st.selected_page_index, kind, eid, machine=st.active_machine)
        if res.ok:
            self._clear_all_selection_state()
        self._apply_edit_result(res)
        return res

    def open_empty_space_current_page_dialog(self) -> DocumentEditResult:
        """Open non-destructive Empty-Space Detection & Preview dialog scoped to the current page only."""
        from ui.dialogs.empty_space_dialog import EmptySpaceRemovalDialog

        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or not doc.pages:
            res = DocumentEditResult(ok=False, message="No active document loaded.")
            self._apply_edit_result(res, show_dialog=True)
            return res
        dlg = EmptySpaceRemovalDialog(
            doc,
            self,
            scope="current_page",
            target_page_index=st.selected_page_index,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return DocumentEditResult(ok=False, message="Current-page empty-space cleanup cancelled.")
        return self.remove_empty_space_current_page(selected_region_ids=dlg.selected_region_ids())

    def remove_empty_space_current_page(self, *, selected_region_ids: set[str] | None = None) -> DocumentEditResult:
        """Compact unused vertical space strictly on the current page (one undoable transaction)."""
        st = self.container.active_state
        res = compact_current_page_empty_space(
            st,
            st.selected_page_index,
            selected_region_ids=selected_region_ids,
            machine=st.active_machine,
        )
        if res.ok and res.message.startswith("Empty space removed"):
            self._clear_all_selection_state()
            self._apply_edit_result(res, show_dialog=False)
        elif not res.ok:
            self._apply_edit_result(res, show_dialog=True)
        elif res.message:
            self.status_message.emit(res.message)
        return res

    def open_empty_space_dialog(self) -> DocumentEditResult:
        """Open interactive Empty-Space Detection & Preview dialog for the entire document."""
        from ui.dialogs.empty_space_dialog import EmptySpaceRemovalDialog

        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or not doc.pages:
            res = DocumentEditResult(ok=False, message="No active document loaded.")
            self._apply_edit_result(res, show_dialog=True)
            return res
        dlg = EmptySpaceRemovalDialog(doc, self, scope="document")
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return DocumentEditResult(ok=False, message="Empty-space cleanup cancelled.")
        return self.remove_empty_space(selected_region_ids=dlg.selected_region_ids())

    def remove_empty_space(self, *, selected_region_ids: set[str] | None = None) -> DocumentEditResult:
        """One-click intelligent vertical empty-space compaction across all document pages."""
        st = self.container.active_state
        res = compact_document_empty_space(
            st,
            selected_region_ids=selected_region_ids,
            machine=st.active_machine,
        )
        if res.ok and res.message.startswith("Empty space removed"):
            self._clear_all_selection_state()
            self._apply_edit_result(res, show_dialog=False)
        elif not res.ok:
            self._apply_edit_result(res, show_dialog=True)
        elif res.message:
            self.status_message.emit(res.message)
        return res

    def _apply_edit_result(self, res: DocumentEditResult, *, show_dialog: bool = True) -> None:
        if not res.ok:
            if res.message:
                self.status_message.emit(res.message)
                if show_dialog:
                    QMessageBox.warning(self, "Cannot Apply Document Edit", res.message)
            self.container.editor_bridge.notify_edit_result(res)
            return

        self.container.editor_bridge.notify_edit_result(res)
        self.state_changed.emit()
        if res.message:
            self.status_message.emit(res.message)

    def _on_bridge_document_changed(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        traj = st.trajectories
        if doc is None or traj is None or not doc.pages:
            self._refresh_inspector_controls()
            return
        idx = min(max(0, st.selected_page_index), len(doc.pages) - 1)
        st.selected_page_index = idx
        self.page_spin.blockSignals(True)
        self.page_spin.setMaximum(len(doc.pages))
        self.page_spin.setValue(idx + 1)
        self.page_spin.blockSignals(False)
        self._show_page(idx, reset_zoom=False)

    def _on_bridge_selection_changed(self, page_idx: int, kind: str, eid: str) -> None:
        self.preview_widget.set_selection(kind, eid, preserve_multi=True)
        self._refresh_compact_thumbnail()
        self._refresh_inspector_controls()

    def move_current_page_backward(self) -> DocumentEditResult:
        st = self.container.active_state
        res = move_page_backward(st, st.selected_page_index, machine=st.active_machine)
        if res.ok:
            self._multi_selected_items = []
            self.preview_widget.set_multi_selection([])
        self._apply_edit_result(res)
        return res

    def move_current_page_forward(self) -> DocumentEditResult:
        st = self.container.active_state
        res = move_page_forward(st, st.selected_page_index, machine=st.active_machine)
        if res.ok:
            self._multi_selected_items = []
            self.preview_widget.set_multi_selection([])
        self._apply_edit_result(res)
        return res

    def move_current_page_to(self, target_page_number_1based: int) -> DocumentEditResult:
        st = self.container.active_state
        res = move_page(st, st.selected_page_index, int(target_page_number_1based) - 1, machine=st.active_machine)
        if res.ok:
            self._multi_selected_items = []
            self.preview_widget.set_multi_selection([])
        self._apply_edit_result(res)
        return res

    def _move_current_page_to_spin(self) -> None:
        self.move_current_page_to(int(self.page_move_target_spin.value()))

    def delete_current_page(self, *, confirm: bool = True) -> DocumentEditResult:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is None or not doc.pages:
            return DocumentEditResult(ok=False, message="No pages available to delete.")
        if len(doc.pages) <= 1:
            res = DocumentEditResult(ok=False, message="Cannot delete the only remaining page in the document.")
            self._apply_edit_result(res, show_dialog=confirm)
            return res
        if confirm and not confirm_destructive_action(
            self,
            "Delete Page",
            f"Delete entire Page {st.selected_page_index + 1} of {len(doc.pages)} and all of its content?",
        ):
            return DocumentEditResult(ok=False, message="Page deletion cancelled.")
        res = delete_page(st, st.selected_page_index, machine=st.active_machine)
        if res.ok:
            self._multi_selected_items = []
            self.preview_widget.set_multi_selection([])
        self._apply_edit_result(res)
        return res

    def _on_bridge_page_changed(self, idx: int) -> None:
        traj = self.container.active_state.trajectories
        if traj is None or not (0 <= idx < len(traj.pages)):
            return
        self.page_spin.blockSignals(True)
        self.page_spin.setValue(idx + 1)
        self.page_spin.blockSignals(False)
        self._show_page(idx, reset_zoom=True)

    def _on_thumbnail_page_clicked(self, idx: int) -> None:
        st = self.container.active_state
        st.selected_page_index = idx
        st.selected_element_kind = ""
        st.selected_element_id = ""
        self.container.editor_bridge.notify_page_changed(idx)

    def _refresh_inspector_controls(self) -> None:
        st = self.container.active_state
        doc = st.drawing_document
        self.btn_undo.setEnabled(bool(st.editor_undo_stack))
        self.btn_redo.setEnabled(bool(st.editor_redo_stack))
        has_sel = bool((st.selected_element_kind and st.selected_element_id) or self._multi_selected_items)
        self.btn_delete_elem.setEnabled(has_sel)
        self.btn_duplicate_elem.setEnabled(bool(st.selected_element_kind and st.selected_element_id))
        self.btn_edit_elem.setEnabled(st.selected_element_kind in {"text", "table", "diagram"} and bool(st.selected_element_id))
        self.btn_reorder_up.setEnabled(st.selected_element_kind in {"text", "table", "diagram"} and bool(st.selected_element_id))
        self.btn_reorder_down.setEnabled(st.selected_element_kind in {"text", "table", "diagram"} and bool(st.selected_element_id))
        self.btn_move_prev.setEnabled(has_sel and doc is not None and st.selected_page_index > 0)
        self.btn_move_next.setEnabled(has_sel and doc is not None)
        self.btn_move_to_page.setEnabled(has_sel and doc is not None)

        page_count = len(doc.pages) if doc is not None else 0
        self.btn_page_move_back.setEnabled(page_count > 1 and st.selected_page_index > 0)
        self.btn_page_move_fwd.setEnabled(page_count > 1 and st.selected_page_index < page_count - 1)
        self.page_move_target_spin.blockSignals(True)
        self.page_move_target_spin.setRange(1, max(1, page_count))
        self.page_move_target_spin.setValue(min(max(1, st.selected_page_index + 1), max(1, page_count)))
        self.page_move_target_spin.blockSignals(False)
        self.page_move_target_spin.setEnabled(page_count > 1)
        self.btn_page_move_go.setEnabled(page_count > 1)
        self.btn_delete_page.setEnabled(page_count > 1)
        self._refresh_element_list()

        warn_parts: list[str] = []
        if st.gcode_outdated and st.generated_gcode is not None:
            warn_parts.append("G-code is outdated after layout edit — regenerate before exporting.")

        if doc is None or not (0 <= st.selected_page_index < len(doc.pages)):
            self.sel_info_lbl.setText("Selected element: None")
            self.edit_warn_lbl.setVisible(bool(warn_parts))
            self.edit_warn_lbl.setText(" ".join(warn_parts))
            return

        dpage = doc.pages[st.selected_page_index]
        warn_parts.extend(detect_page_overlaps(dpage))
        self.edit_warn_lbl.setVisible(bool(warn_parts))
        self.edit_warn_lbl.setText(" | ".join(warn_parts))

        if len(self._multi_selected_items) > 1:
            n_txt = sum(1 for k, _ in self._multi_selected_items if k == "text")
            self.sel_info_lbl.setText(
                f"Page {dpage.page_index + 1} | Multi-selected: {len(self._multi_selected_items)} item(s) "
                f"({n_txt} text line(s)) — use Move to Previous/Next Page to transfer together."
            )
            return

        kind, eid = st.selected_element_kind, st.selected_element_id
        if kind == "text" and eid:
            tb = next((t for t in dpage.text_blocks if t.id == eid), None)
            if tb is not None:
                self.sel_info_lbl.setText(
                    f"Page {dpage.page_index + 1} | Text Block '{tb.id}' | "
                    f"Pos: ({tb.bbox_mm.x0:.1f}, {tb.bbox_mm.y0:.1f}) mm | "
                    f"Size: {tb.bbox_mm.width:.1f} × {tb.bbox_mm.height:.1f} mm"
                )
                return
        elif kind == "table" and eid:
            tbl = next((t for t in getattr(dpage, "table_blocks", []) if t.table_id == eid), None)
            if tbl is not None:
                self.sel_info_lbl.setText(
                    f"Page {dpage.page_index + 1} | Table '{tbl.table_id}' ({tbl.rows_count}×{tbl.cols_count}) | "
                    f"Pos: ({tbl.bbox_mm.x0:.1f}, {tbl.bbox_mm.y0:.1f}) mm | "
                    f"Size: {tbl.bbox_mm.width:.1f} × {tbl.bbox_mm.height:.1f} mm"
                )
                return
        elif kind == "diagram" and eid:
            db = next((d for d in dpage.diagram_blocks if d.diagram_id == eid), None)
            if db is not None:
                self.sel_info_lbl.setText(
                    f"Page {dpage.page_index + 1} | Diagram '{db.diagram_id}' | "
                    f"Pos: ({db.bbox_mm.x0:.1f}, {db.bbox_mm.y0:.1f}) mm | "
                    f"Size: {db.bbox_mm.width:.1f} × {db.bbox_mm.height:.1f} mm"
                )
                return
        elif kind == "reserved" and eid:
            rr = next((r for r in dpage.reserved_regions if r.diagram_id == eid), None)
            if rr is not None:
                self.sel_info_lbl.setText(
                    f"Page {dpage.page_index + 1} | Reserved Region '{rr.diagram_id}' | "
                    f"Pos: ({rr.bbox_mm.x0:.1f}, {rr.bbox_mm.y0:.1f}) mm | "
                    f"Size: {rr.bbox_mm.width:.1f} × {rr.bbox_mm.height:.1f} mm"
                )
                return

        self.sel_info_lbl.setText(
            f"Page {dpage.page_index + 1} of {len(doc.pages)} | "
            f"Text blocks: {len(dpage.text_blocks)} | Tables: {len(getattr(dpage, 'table_blocks', []))} | "
            f"Diagrams: {len(dpage.diagram_blocks)} — click an element to edit"
        )

    def _refresh_element_list(self) -> None:
        st = self.container.active_state
        doc = st.drawing_document
        cat = str(self.category_filter_combo.currentData() or "all")
        dpage = (
            doc.pages[st.selected_page_index]
            if (doc is not None and 0 <= st.selected_page_index < len(doc.pages))
            else None
        )
        sig: tuple = (
            st.selected_page_index,
            cat,
            tuple((tb.id, len(tb.text), getattr(tb, "block_kind", "paragraph")) for tb in dpage.text_blocks)
            if dpage is not None
            else (),
            tuple(tbl.table_id for tbl in getattr(dpage, "table_blocks", []))
            if dpage is not None
            else (),
            tuple(db.diagram_id for db in dpage.diagram_blocks)
            if dpage is not None
            else (),
            tuple(rr.diagram_id for rr in dpage.reserved_regions)
            if dpage is not None
            else (),
        )
        self.element_list.blockSignals(True)
        if sig == getattr(self, "_elem_list_sig", None):
            # Structure unchanged: just highlight the selected item without clearing/rebuilding
            target = (st.selected_element_kind, st.selected_element_id)
            matched = -1
            for row in range(self.element_list.count()):
                it = self.element_list.item(row)
                if it is not None and it.data(Qt.ItemDataRole.UserRole) == target:
                    matched = row
                    break
            self.element_list.setCurrentRow(matched)
            self.element_list.blockSignals(False)
            return

        self._elem_list_sig = sig
        self.element_list.clear()
        if dpage is not None:
            for tb in dpage.text_blocks:
                bkind = getattr(tb, "block_kind", "paragraph")
                if cat in {"all", bkind} or (cat == "paragraph" and bkind == "heading"):
                    tag = "Numbered List" if bkind == "numbered_list" else ("Heading" if bkind == "heading" else "Paragraph")
                    item = QListWidgetItem(f"[{tag}] {tb.text[:65].replace(chr(10), ' ')}")
                    item.setData(Qt.ItemDataRole.UserRole, ("text", tb.id))
                    self.element_list.addItem(item)
                    if st.selected_element_kind == "text" and st.selected_element_id == tb.id:
                        self.element_list.setCurrentItem(item)
            for tbl in getattr(dpage, "table_blocks", []):
                if cat in {"all", "table"}:
                    item = QListWidgetItem(
                        f"[Table {tbl.rows_count}×{tbl.cols_count}] {tbl.title or tbl.table_id}"
                    )
                    item.setData(Qt.ItemDataRole.UserRole, ("table", tbl.table_id))
                    self.element_list.addItem(item)
                    if st.selected_element_kind == "table" and st.selected_element_id == tbl.table_id:
                        self.element_list.setCurrentItem(item)
            for db in dpage.diagram_blocks:
                if cat in {"all", "diagram"}:
                    lib_tag = f" (Library: {db.library_asset_id})" if getattr(db, "library_asset_id", None) else ""
                    item = QListWidgetItem(f"[Diagram: {db.diagram_type}] {db.diagram_id}{lib_tag}")
                    item.setData(Qt.ItemDataRole.UserRole, ("diagram", db.diagram_id))
                    self.element_list.addItem(item)
                    if st.selected_element_kind == "diagram" and st.selected_element_id == db.diagram_id:
                        self.element_list.setCurrentItem(item)
            for rr in dpage.reserved_regions:
                if cat in {"all", "reserved"}:
                    item = QListWidgetItem(f"[Reserved Blank Area] {rr.diagram_id}")
                    item.setData(Qt.ItemDataRole.UserRole, ("reserved", rr.diagram_id))
                    self.element_list.addItem(item)
                    if st.selected_element_kind == "reserved" and st.selected_element_id == rr.diagram_id:
                        self.element_list.setCurrentItem(item)
        self.element_list.blockSignals(False)

    def _refresh_compact_thumbnail(self) -> None:
        st = self.container.active_state
        doc = st.drawing_document
        traj = st.trajectories
        if doc is None or traj is None or not doc.pages:
            return
        idx = min(max(0, st.selected_page_index), len(doc.pages) - 1)
        dpage = doc.pages[idx]
        tpage = traj.pages[idx] if idx < len(traj.pages) else None
        self.compact_thumbnail.set_page_data(
            drawing_page=dpage,
            page_traj=tpage,
            page_index=idx,
            page_count=len(doc.pages),
            selected_kind=st.selected_element_kind,
            selected_id=st.selected_element_id,
        )
        self.page_preview_section.set_summary(f"Page {idx + 1}/{len(doc.pages)}")

    # --- Save / Load Style & Side-by-Side Comparison ---
    def _save_custom_style(self) -> None:
        name, ok = QInputDialog.getText(
            self,
            "Save Custom Handwriting Style",
            "Enter a name for this humanization style preset:",
        )
        if not ok or not name.strip():
            return
        hum = self.container.active_state.synthesis_config.humanization
        self.container.repo.save_custom_style(name.strip(), hum.model_dump(mode="json"))
        self.status_message.emit(f"Saved custom style '{name.strip()}'.")

    def _load_custom_style(self) -> None:
        styles = self.container.repo.list_custom_styles()
        if not styles:
            QMessageBox.information(self, "No Saved Styles", "No custom handwriting styles saved yet.")
            return
        names = [s.name for s in styles]
        choice, ok = QInputDialog.getItem(
            self,
            "Load Saved Handwriting Style",
            "Select a saved style preset:",
            names,
            0,
            False,
        )
        if not ok or not choice:
            return
        rec = self.container.repo.get_custom_style(choice)
        if rec is None:
            return
        loaded = HumanizationSettings.model_validate(json.loads(rec.humanization_json))
        loaded.active_preset = "Custom"
        self.apply_humanization_settings(loaded)

    def _open_comparison_dialog(self) -> None:
        st = self.container.active_state
        traj = st.trajectories
        idx = max(0, self.page_spin.value() - 1)
        adj_page = traj.pages[idx] if (traj and idx < len(traj.pages)) else None
        qr = None
        if traj and traj.quality_report:
            try:
                qr = HandwritingQualityReport.model_validate(traj.quality_report)
            except Exception:
                qr = None
        dlg = SampleComparisonDialog(
            profile=st.active_profile,
            original_page=self._initial_baseline_page,
            adjusted_page=adj_page,
            quality_report=qr,
            stroke_thickness_pct=st.synthesis_config.humanization.stroke_thickness_pct,
            theme_name=self.container.config.theme,
            parent=self,
        )
        dlg.exec()

    def _refresh_quality_summary(self) -> None:
        traj = self.container.active_state.trajectories
        if traj is None or not traj.quality_report:
            self.quality_summary_lbl.setText("No quality metrics recorded.")
            self.quality_warn_lbl.setText("")
            return
        try:
            qr = HandwritingQualityReport.model_validate(traj.quality_report)
        except Exception:
            return
        self.quality_summary_lbl.setText(
            f"Feature Similarity: {qr.character_shape_similarity * 100:.1f}% | "
            f"Slant Consistency: {qr.slant_consistency * 100:.1f}% | "
            f"Width Consistency: {qr.character_width_consistency * 100:.1f}% | "
            f"Cursive Connections: {qr.letter_connection_pct:.1f}%\n"
            f"Word Spacing: {qr.word_spacing_consistency * 100:.1f}% | "
            f"Baseline: {qr.baseline_consistency * 100:.1f}% | "
            f"Smoothness: {qr.curve_smoothness * 100:.1f}% | "
            f"Glyphs: {qr.extracted_glyph_count} extracted / {qr.inferred_glyph_count} fallback"
        )
        self.quality_warn_lbl.setText(" ".join(qr.warnings) if qr.warnings else "")

    def _on_page_changed(self, page_num: int) -> None:
        idx = max(0, page_num - 1)
        st = self.container.active_state
        st.selected_page_index = idx
        st.selected_element_kind = ""
        st.selected_element_id = ""
        self.container.editor_bridge.notify_page_changed(idx)

    def _on_pass_view_changed(self) -> None:
        self.preview_widget.set_multipass_overlay(
            getattr(self, "_cur_page_passes", []),
            self.pass_view_combo.currentData(),
        )

    def _show_page(self, idx: int, *, reset_zoom: bool = True) -> None:
        st = self.container.active_state
        traj = st.trajectories
        doc = ensure_drawing_document(st)
        if traj is None or doc is None or not (0 <= idx < len(traj.pages)):
            return

        st.selected_page_index = idx
        page = traj.pages[idx]
        dpage = doc.pages[idx] if idx < len(doc.pages) else None
        machine = st.active_machine
        pc = st.page_config
        page_passes = []
        if machine is not None:
            single_page_traj = type(traj)(
                pages=[page],
                seed=traj.seed,
                profile_name=traj.profile_name,
            )
            plan = build_multipass_plan(single_page_traj, machine, orientation=pc.orientation)
            page_passes = [pp.model_copy(update={"page_index": idx}) for pp in plan.passes]
        self._cur_page_passes = page_passes

        self.pass_view_combo.blockSignals(True)
        self.pass_view_combo.clear()
        self.pass_view_combo.addItem("All Passes", None)
        for pp in page_passes:
            self.pass_view_combo.addItem(
                f"Pass {pp.pass_index + 1} (Y {pp.doc_y_start_mm:.0f}..{pp.doc_y_end_mm:.0f} mm)",
                pp.pass_index,
            )
        self.pass_view_combo.setVisible(len(page_passes) > 1)
        self.pass_view_combo.blockSignals(False)

        printable_rect = None
        oob_indices: set[int] = set()
        thick_note = ""
        bounds_warn = ""
        if machine is not None:
            enable_mp = getattr(st.gcode_config, "enable_multipass", True)
            rep = inspect_page_printable_bounds(
                page,
                machine,
                orientation=pc.orientation,
                enable_multipass=enable_mp,
            )
            printable_rect = rep.printable_rect_mm
            oob_indices = set(rep.out_of_bounds_stroke_indices)
            if rep.warnings:
                bounds_warn = " | Clipping/Bounds: " + "; ".join(rep.warnings)
            try:
                zp = machine.resolve_z_profile(book_thickness_mm=pc.book_thickness_for_page(idx))
                thick_note = (
                    f"Book {zp.book_thickness_mm:.1f} mm -> Pen Z{zp.pen_down_z_mm:.2f} / Up Z{zp.pen_up_z_mm:.2f}"
                )
            except ValueError as exc:
                thick_note = f"Z Warning: {exc}"
        else:
            thick_note = f"Book {pc.book_thickness_for_page(idx):.1f} mm"

        self.preview_widget.set_multipass_overlay(page_passes, None)
        self.preview_widget.set_plotter_overlay(
            printable_rect_mm=printable_rect,
            overflow_stroke_indices=oob_indices,
            page_number_text=f"Page {idx + 1} of {traj.total_pages}",
            book_thickness_note=thick_note,
        )
        self.preview_widget.set_selection(st.selected_element_kind, st.selected_element_id)
        self.preview_widget.set_drawing_page(dpage, page, reset_zoom=reset_zoom)

        self.compact_thumbnail.set_page_data(
            drawing_page=dpage,
            page_traj=page,
            page_index=idx,
            page_count=len(doc.pages),
            selected_kind=st.selected_element_kind,
            selected_id=st.selected_element_id,
        )
        self.page_thumbnails.refresh(
            drawing_doc=doc,
            trajectories=traj,
            selected_page_index=idx,
            selected_element_id=st.selected_element_id,
        )
        self._refresh_overflow_bar()
        self._refresh_approval_label()
        self._refresh_inspector_controls()

        hum = st.synthesis_config.humanization
        mp_tag = f" | Passes: {len(page_passes)}" if len(page_passes) > 1 else ""
        self.stats_label.setText(
            f"Profile: {traj.profile_name} | {pc.preset} ({page.width_mm:.0f}×{page.height_mm:.0f} mm, "
            f"{pc.orientation.title()}, {'Ruled' if pc.paper_type == 'ruled' else 'Unruled'}){mp_tag} | "
            f"{thick_note} | Scale: {pc.handwriting_scale_pct}% | "
            f"Pages: {traj.total_pages} | Page {idx + 1} Strokes: {len(page.strokes)} | "
            f"Path Length: {page.total_writing_length_mm():.1f} mm{bounds_warn}"
        )
        self.doc_info_section.set_summary(f"Page {idx + 1}/{traj.total_pages}")
        self.page_preview_section.set_summary(f"Page {idx + 1}/{traj.total_pages}")

    def _export_svg(self) -> None:
        traj = self.container.active_state.trajectories
        if traj is None or not traj.pages:
            QMessageBox.warning(self, "No Trajectories", "Generate handwriting trajectories first.")
            return
        idx = self.page_spin.value() - 1
        page = traj.pages[idx]
        out_str, _ = QFileDialog.getSaveFileName(
            self,
            "Export Page Vector SVG",
            str(self.container.config.projects_dir / f"page_{idx + 1}.svg"),
            "SVG Vector (*.svg)",
        )
        if not out_str:
            return
        svg = page_to_svg(page, show_pen_up=self.cb_pen_up.isChecked())
        atomic_write_text(Path(out_str), svg)
        self.status_message.emit(f"Exported SVG to {Path(out_str).name}")
