"""Page 9: Diagram Editor & Preview — drag/resize placement, outline-only humanization, and 3-mode preview."""

from __future__ import annotations

import copy

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.diagram.diagram_models import BBox, DetectedDiagram, DiagramLabel, DiagramShape
from ui.pages.base_page import BasePage
from ui.widgets.canvas_viewer import ZoomPanImageViewer
from ui.widgets.diagram_editor_widget import DiagramVectorCanvas


class DiagramEditorPage(BasePage):
    page_key = "diagram_editor"
    page_title = "Diagram Editor"
    page_subtitle = (
        "Pick, drag, resize, rotate, and style outline-only hand-drawn diagrams; "
        "compare Original, Clean Vector, and Humanized Pen-Path previews"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)
        self._syncing = False

        self.undo_btn = QPushButton("Undo")
        self.undo_btn.setProperty("secondary", True)
        self.undo_btn.clicked.connect(self._undo)
        self.redo_btn = QPushButton("Redo")
        self.redo_btn.setProperty("secondary", True)
        self.redo_btn.clicked.connect(self._redo)
        self.restore_pos_btn = QPushButton("Restore Original Position")
        self.restore_pos_btn.setProperty("secondary", True)
        self.restore_pos_btn.clicked.connect(self._restore_original_position)
        self.save_lib_btn = QPushButton("Save to Diagram Library")
        self.save_lib_btn.setProperty("secondary", True)
        self.save_lib_btn.clicked.connect(self._save_to_diagram_library)
        self.apply_layout_btn = QPushButton("Apply & Configure Page →")
        self.apply_layout_btn.clicked.connect(lambda: self.navigate_requested.emit("page_config"))
        self.header_actions.addWidget(self.undo_btn)
        self.header_actions.addWidget(self.redo_btn)
        self.header_actions.addWidget(self.restore_pos_btn)
        self.header_actions.addWidget(self.save_lib_btn)
        self.header_actions.addWidget(self.apply_layout_btn)

        # Row 1: Diagram selection, inclusion, scale, offset, rotation
        top_bar = QHBoxLayout()
        top_bar.addWidget(QLabel("Detected Diagram:"))
        self.diagram_combo = QComboBox()
        self.diagram_combo.currentIndexChanged.connect(self._on_diagram_selected)
        top_bar.addWidget(self.diagram_combo, 1)

        top_bar.addWidget(QLabel("Inclusion:"))
        self.inclusion_combo = QComboBox()
        self.inclusion_combo.addItem("Include diagram (Outline-only)", "include")
        self.inclusion_combo.addItem("Exclude — Reserve blank space", "exclude_reserve_space")
        self.inclusion_combo.addItem("Exclude — Reflow content", "exclude_reflow")
        self.inclusion_combo.currentIndexChanged.connect(self._on_inclusion_changed)
        top_bar.addWidget(self.inclusion_combo)

        top_bar.addWidget(QLabel("Scale:"))
        self.scale_spin = QDoubleSpinBox()
        self.scale_spin.setRange(0.25, 2.5)
        self.scale_spin.setSingleStep(0.05)
        self.scale_spin.setValue(1.0)
        self.scale_spin.valueChanged.connect(self._on_scale_changed)
        top_bar.addWidget(self.scale_spin)

        top_bar.addWidget(QLabel("Offset X/Y (mm):"))
        self.off_x_spin = QDoubleSpinBox()
        self.off_x_spin.setRange(-150.0, 150.0)
        self.off_x_spin.valueChanged.connect(self._on_offset_changed)
        self.off_y_spin = QDoubleSpinBox()
        self.off_y_spin.setRange(-200.0, 200.0)
        self.off_y_spin.valueChanged.connect(self._on_offset_changed)
        top_bar.addWidget(self.off_x_spin)
        top_bar.addWidget(self.off_y_spin)

        top_bar.addWidget(QLabel("Rotate (°):"))
        self.rot_spin = QDoubleSpinBox()
        self.rot_spin.setRange(-180.0, 180.0)
        self.rot_spin.setSingleStep(5.0)
        self.rot_spin.valueChanged.connect(self._on_rotation_changed)
        top_bar.addWidget(self.rot_spin)
        self.root_layout.addLayout(top_bar)

        # Row 2: Drawing Style, Seed, 3 Rendering Modes, Interaction Mode, Snap & Pen-Up
        style_bar = QHBoxLayout()
        style_bar.addWidget(QLabel("Drawing Style:"))
        self.style_combo = QComboBox()
        self.style_combo.addItem("1. Precise technical lines", "precise")
        self.style_combo.addItem("2. Natural hand-drawn lines", "natural_hand_drawn")
        self.style_combo.addItem("3. Slightly irregular hand-drawn lines", "expressive_hand_drawn")
        self.style_combo.setCurrentIndex(1)
        self.style_combo.currentIndexChanged.connect(self._on_style_changed)
        style_bar.addWidget(self.style_combo)

        style_bar.addWidget(QLabel("Seed:"))
        self.seed_spin = QSpinBox()
        self.seed_spin.setRange(0, 999999)
        self.seed_spin.setValue(42)
        self.seed_spin.valueChanged.connect(self._on_style_changed)
        style_bar.addWidget(self.seed_spin)

        style_bar.addWidget(QLabel("Rendering View:"))
        self.render_mode_combo = QComboBox()
        self.render_mode_combo.addItems(
            [
                "All Panes (Compare Original vs Humanized)",
                "1. Original Diagram",
                "2. Clean Vector Reconstruction",
                "3. Humanized Pen-Path Preview",
            ]
        )
        self.render_mode_combo.currentIndexChanged.connect(self._on_render_mode_changed)
        style_bar.addWidget(self.render_mode_combo)

        style_bar.addWidget(QLabel("Drag Mode:"))
        self.edit_mode_combo = QComboBox()
        self.edit_mode_combo.addItem("Move / Resize Diagram on Page", "page_placement")
        self.edit_mode_combo.addItem("Edit Shapes & Labels Inside", "components")
        self.edit_mode_combo.currentIndexChanged.connect(self._on_edit_mode_changed)
        style_bar.addWidget(self.edit_mode_combo)

        self.cb_snap = QCheckBox("Snap Guides")
        self.cb_snap.setChecked(True)
        self.cb_snap.toggled.connect(lambda v: self.vector_canvas.set_snap_to_guides(v))
        style_bar.addWidget(self.cb_snap)

        self.cb_pen_up = QCheckBox("Show Pen-Up")
        self.cb_pen_up.setChecked(True)
        self.cb_pen_up.toggled.connect(lambda v: self.vector_canvas.set_show_pen_up(v))
        style_bar.addWidget(self.cb_pen_up)

        self.root_layout.addLayout(style_bar)

        main_split = QSplitter(Qt.Orientation.Horizontal)

        # Left column: Component list + Label Editor
        left_panel = QGroupBox("Components & Label Verification (Outline-Only)")
        left_lay = QVBoxLayout(left_panel)
        self.comp_list = QListWidget()
        self.comp_list.currentItemChanged.connect(self._on_list_selection)
        left_lay.addWidget(self.comp_list, 2)

        prop_form = QFormLayout()
        prop_form.setVerticalSpacing(8)
        self.label_edit = QLineEdit()
        self.label_edit.setPlaceholderText("Select or correct a label...")
        self.apply_lbl_btn = QPushButton("Update Label Text")
        self.apply_lbl_btn.clicked.connect(self._update_label_text)

        self.add_shape_btn = QPushButton("+ Add Box")
        self.add_shape_btn.setProperty("secondary", True)
        self.add_shape_btn.clicked.connect(self._add_shape)
        self.add_label_btn = QPushButton("+ Add Label")
        self.add_label_btn.setProperty("secondary", True)
        self.add_label_btn.clicked.connect(self._add_label)

        self.del_btn = QPushButton("Delete Selected")
        self.del_btn.setProperty("danger", True)
        self.del_btn.clicked.connect(self._delete_selected)
        self.restore_btn = QPushButton("Restore Deleted")
        self.restore_btn.setProperty("secondary", True)
        self.restore_btn.clicked.connect(self._restore_deleted)

        prop_form.addRow("Label Text:", self.label_edit)
        prop_form.addRow(self.apply_lbl_btn)
        row_add = QHBoxLayout()
        row_add.addWidget(self.add_shape_btn)
        row_add.addWidget(self.add_label_btn)
        prop_form.addRow(row_add)
        row_del = QHBoxLayout()
        row_del.addWidget(self.del_btn)
        row_del.addWidget(self.restore_btn)
        prop_form.addRow(row_del)
        left_lay.addLayout(prop_form)

        self.diag_info_label = QLabel(
            "Drag the diagram rectangle on the canvas to position it on the page or drag the bottom-right handle to resize."
        )
        self.diag_info_label.setWordWrap(True)
        left_lay.addWidget(self.diag_info_label)
        main_split.addWidget(left_panel)

        # Right side: Dual/3-Mode Previews (Original PDF Diagram vs Clean/Humanized Pen-Path Canvas)
        preview_split = QSplitter(Qt.Orientation.Vertical)

        self.orig_box = QGroupBox("1. Original PDF / Image Diagram")
        orig_lay = QVBoxLayout(self.orig_box)
        self.orig_viewer = ZoomPanImageViewer()
        orig_lay.addWidget(self.orig_viewer)
        preview_split.addWidget(self.orig_box)

        self.vec_box = QGroupBox("2. Outline-Only Vector & Humanized Pen-Path Preview (Matches Final Printer Output)")
        vec_lay = QVBoxLayout(self.vec_box)
        vec_bar = QHBoxLayout()
        z_in = QPushButton("Zoom +")
        z_in.setProperty("secondary", True)
        z_in.clicked.connect(lambda: self.vector_canvas.zoom_in())
        z_out = QPushButton("Zoom -")
        z_out.setProperty("secondary", True)
        z_out.clicked.connect(lambda: self.vector_canvas.zoom_out())
        z_rst = QPushButton("Reset View")
        z_rst.setProperty("secondary", True)
        z_rst.clicked.connect(lambda: self.vector_canvas.reset_view())
        vec_bar.addStretch(1)
        vec_bar.addWidget(z_in)
        vec_bar.addWidget(z_out)
        vec_bar.addWidget(z_rst)
        vec_lay.addLayout(vec_bar)

        self.vector_canvas = DiagramVectorCanvas()
        self.vector_canvas.set_theme_name(container.config.theme)
        self.vector_canvas.component_selected.connect(self._on_canvas_selected)
        self.vector_canvas.component_moved.connect(self._on_canvas_moved)
        self.vector_canvas.component_resized.connect(self._on_canvas_resized)
        self.vector_canvas.diagram_transformed.connect(self._on_diagram_transformed)
        vec_lay.addWidget(self.vector_canvas, 1)
        preview_split.addWidget(self.vec_box)

        main_split.addWidget(preview_split)
        main_split.setSizes([350, 840])
        self.root_layout.addWidget(main_split, 1)

        self._undo_stacks: dict[str, list[DetectedDiagram]] = {}
        self._redo_stacks: dict[str, list[DetectedDiagram]] = {}
        self._selected_kind = ""
        self._selected_id = ""

    def set_theme_name(self, theme_name: str) -> None:
        self.vector_canvas.set_theme_name(theme_name)

    def on_activated(self) -> None:
        pc = self.container.active_state.page_config
        pw, ph = pc.effective_dimensions()
        self.vector_canvas.set_page_frame(
            pw, ph, pc.margin_left_mm, pc.margin_top_mm, pc.margin_right_mm, pc.margin_bottom_mm
        )
        diagrams = self.container.active_state.detected_diagrams
        self.diagram_combo.blockSignals(True)
        self.diagram_combo.clear()
        for d in diagrams:
            if d.original_placement is None:
                d.original_placement = (d.offset_x_mm, d.offset_y_mm, d.scale, d.rotation_deg)
            self.diagram_combo.addItem(
                f"{d.id} (Page {d.page_number} — {d.diagram_type}, conf={d.confidence:.2f})",
                d.id,
            )
        target_id = self.container.active_state.selected_diagram_id
        if target_id:
            idx = self.diagram_combo.findData(target_id)
            if idx >= 0:
                self.diagram_combo.setCurrentIndex(idx)
        self.diagram_combo.blockSignals(False)
        self._refresh_active_diagram()

    def _active_diagram(self) -> DetectedDiagram | None:
        did = self.diagram_combo.currentData()
        for d in self.container.active_state.detected_diagrams:
            if d.id == did:
                return d
        return None

    def _push_undo(self, diag: DetectedDiagram) -> None:
        self._undo_stacks.setdefault(diag.id, []).append(copy.deepcopy(diag))
        self._redo_stacks[diag.id] = []
        self._update_undo_buttons(diag.id)

    def _update_undo_buttons(self, diag_id: str) -> None:
        self.undo_btn.setEnabled(bool(self._undo_stacks.get(diag_id)))
        self.redo_btn.setEnabled(bool(self._redo_stacks.get(diag_id)))

    def _undo(self) -> None:
        diag = self._active_diagram()
        if diag is None or not self._undo_stacks.get(diag.id):
            return
        self._redo_stacks.setdefault(diag.id, []).append(copy.deepcopy(diag))
        prev = self._undo_stacks[diag.id].pop()
        self._replace_diagram(prev)
        self._refresh_active_diagram()

    def _redo(self) -> None:
        diag = self._active_diagram()
        if diag is None or not self._redo_stacks.get(diag.id):
            return
        self._undo_stacks.setdefault(diag.id, []).append(copy.deepcopy(diag))
        nxt = self._redo_stacks[diag.id].pop()
        self._replace_diagram(nxt)
        self._refresh_active_diagram()

    def _replace_diagram(self, updated: DetectedDiagram) -> None:
        diags = self.container.active_state.detected_diagrams
        for i, d in enumerate(diags):
            if d.id == updated.id:
                diags[i] = updated
                break
        doc = self.container.active_state.extracted_document
        if doc:
            for pg in doc.pages:
                for i, d in enumerate(pg.diagrams):
                    if d.id == updated.id:
                        pg.diagrams[i] = updated
                        break
        self.container.active_state.dirty = True

    def _on_diagram_selected(self) -> None:
        did = self.diagram_combo.currentData()
        self.container.active_state.selected_diagram_id = did
        self._refresh_active_diagram()

    def _refresh_active_diagram(self) -> None:
        diag = self._active_diagram()
        if diag is None:
            self.orig_viewer.clear_image()
            self.vector_canvas.set_data(None, None)
            self.comp_list.clear()
            self.diag_info_label.setText("No diagrams detected yet. Import a PDF in Document Import.")
            self.undo_btn.setEnabled(False)
            self.redo_btn.setEnabled(False)
            return

        self._update_undo_buttons(diag.id)
        crop_bytes = diag.get_crop_png_bytes()
        if crop_bytes:
            arr = np.frombuffer(crop_bytes, dtype=np.uint8)
            bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if bgr is not None:
                self.orig_viewer.set_bgr_image(bgr)

        self._syncing = True
        try:
            idx = self.inclusion_combo.findData(diag.inclusion_choice)
            if idx >= 0:
                self.inclusion_combo.setCurrentIndex(idx)
            s_idx = self.style_combo.findData(diag.drawing_style)
            if s_idx >= 0:
                self.style_combo.setCurrentIndex(s_idx)
            self.scale_spin.setValue(diag.scale)
            self.off_x_spin.setValue(diag.offset_x_mm)
            self.off_y_spin.setValue(diag.offset_y_mm)
            self.rot_spin.setValue(diag.rotation_deg)
            self.seed_spin.setValue(diag.diagram_seed)
        finally:
            self._syncing = False

        self._populate_components(diag)
        self._revectorize_preview(diag)

    def _populate_components(self, diag: DetectedDiagram) -> None:
        self.comp_list.blockSignals(True)
        self.comp_list.clear()
        for sh in diag.active_shapes():
            item = QListWidgetItem(f"[Shape] {sh.id}: {sh.kind} (outline)")
            item.setData(Qt.ItemDataRole.UserRole, ("shape", sh.id))
            self.comp_list.addItem(item)
        for conn in diag.active_connectors():
            item = QListWidgetItem(f"[Connector] {conn.id}: {conn.kind}")
            item.setData(Qt.ItemDataRole.UserRole, ("connector", conn.id))
            self.comp_list.addItem(item)
        for lbl in diag.active_labels():
            needs_review = (not lbl.text.strip()) or lbl.confidence < 0.55
            prefix = "⚠️ Review " if needs_review else ""
            item = QListWidgetItem(f"{prefix}[Label] {lbl.id}: {lbl.text or '<empty>'}")
            item.setData(Qt.ItemDataRole.UserRole, ("label", lbl.id))
            self.comp_list.addItem(item)
        self.comp_list.blockSignals(False)

    def _revectorize_preview(self, diag: DetectedDiagram) -> None:
        pc = self.container.active_state.page_config
        uw, uh = pc.usable_writing_area()
        aspect = diag.page_bbox_pt.height / max(1.0, diag.page_bbox_pt.width)
        base_w_mm = min(uw * 0.94, max(45.0, diag.page_bbox_pt.width * 0.28))
        base_h_mm = max(22.0, base_w_mm * aspect)
        if base_h_mm * diag.scale > uh * 0.85:
            base_h_mm = (uh * 0.85) / max(0.1, diag.scale)
            base_w_mm = base_h_mm / max(0.1, aspect)

        mode_idx = self.render_mode_combo.currentIndex()
        override_style = "precise" if mode_idx == 2 else None
        if mode_idx == 2:
            self.vector_canvas.set_show_pen_up(False)
        else:
            self.vector_canvas.set_show_pen_up(self.cb_pen_up.isChecked())

        block = self.container.diagram_vectorizer.vectorize_diagram(
            diag,
            origin_x_mm=0.0,
            origin_y_mm=0.0,
            target_width_mm=base_w_mm,
            target_height_mm=base_h_mm,
            profile=self.container.active_state.active_profile,
            seed=diag.diagram_seed,
            override_style=override_style,
        )
        self.vector_canvas.set_data(diag, block)
        low_lbls = sum(1 for l in diag.active_labels() if not l.text.strip() or l.confidence < 0.55)
        warn_parts = list(diag.warnings[:2])
        if low_lbls:
            warn_parts.append(f"{low_lbls} label(s) flagged for review/correction.")
        warn_str = " | ".join(warn_parts) if warn_parts else "No validation issues."
        self.diag_info_label.setText(
            f"Type: {diag.diagram_type} | Style: {diag.drawing_style} | Mode: Outline-Only | "
            f"Strokes: {len(block.all_strokes())} | {warn_str}"
        )

    def _on_render_mode_changed(self, idx: int) -> None:
        if idx == 1:  # Original only
            self.orig_box.setVisible(True)
            self.vec_box.setVisible(False)
        elif idx in {2, 3}:  # Clean Vector OR Humanized Pen-Path only
            self.orig_box.setVisible(False)
            self.vec_box.setVisible(True)
        else:
            self.orig_box.setVisible(True)
            self.vec_box.setVisible(True)
        diag = self._active_diagram()
        if diag is not None:
            self._revectorize_preview(diag)

    def _on_edit_mode_changed(self) -> None:
        mode = self.edit_mode_combo.currentData()
        self.vector_canvas.set_edit_mode(mode or "page_placement")

    def _on_inclusion_changed(self) -> None:
        if self._syncing:
            return
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        diag.inclusion_choice = self.inclusion_combo.currentData()
        self.container.active_state.dirty = True
        self.state_changed.emit()

    def _on_style_changed(self) -> None:
        if self._syncing:
            return
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        diag.drawing_style = self.style_combo.currentData()
        diag.diagram_seed = self.seed_spin.value()
        self.container.active_state.dirty = True
        self._revectorize_preview(diag)

    def _on_scale_changed(self, val: float) -> None:
        if self._syncing:
            return
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        diag.scale = val
        self.container.active_state.dirty = True
        self._revectorize_preview(diag)

    def _on_offset_changed(self) -> None:
        if self._syncing:
            return
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        diag.offset_x_mm = self.off_x_spin.value()
        diag.offset_y_mm = self.off_y_spin.value()
        self.container.active_state.dirty = True
        self._revectorize_preview(diag)

    def _on_rotation_changed(self, deg: float) -> None:
        if self._syncing:
            return
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        diag.rotation_deg = deg
        self.container.active_state.dirty = True
        self._revectorize_preview(diag)

    def _on_diagram_transformed(self, new_off_x: float, new_off_y: float, new_scale: float) -> None:
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        diag.offset_x_mm = new_off_x
        diag.offset_y_mm = new_off_y
        diag.scale = max(0.25, min(2.5, new_scale))
        self.container.active_state.dirty = True
        self._syncing = True
        try:
            self.off_x_spin.setValue(diag.offset_x_mm)
            self.off_y_spin.setValue(diag.offset_y_mm)
            self.scale_spin.setValue(diag.scale)
        finally:
            self._syncing = False
        self._revectorize_preview(diag)
        self.status_message.emit(
            f"Positioned diagram '{diag.id}': offset=({diag.offset_x_mm:.1f}, {diag.offset_y_mm:.1f}) mm, scale={diag.scale:.2f}x"
        )

    def _restore_original_position(self) -> None:
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        orig = diag.original_placement or (0.0, 0.0, 1.0, 0.0)
        diag.offset_x_mm, diag.offset_y_mm, diag.scale, diag.rotation_deg = orig
        self.container.active_state.dirty = True
        self._refresh_active_diagram()
        self.status_message.emit(f"Restored original diagram placement for '{diag.id}'.")

    def _on_list_selection(self, current: QListWidgetItem | None, _prev) -> None:
        if current is None:
            return
        kind, comp_id = current.data(Qt.ItemDataRole.UserRole)
        self._selected_kind, self._selected_id = kind, comp_id
        self.vector_canvas.set_selection(kind, comp_id)
        diag = self._active_diagram()
        if diag and kind == "label":
            for lbl in diag.active_labels():
                if lbl.id == comp_id:
                    self.label_edit.setText(lbl.text)
                    break

    def _on_canvas_selected(self, kind: str, comp_id: str) -> None:
        self._selected_kind, self._selected_id = kind, comp_id
        for i in range(self.comp_list.count()):
            item = self.comp_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == (kind, comp_id):
                self.comp_list.setCurrentRow(i)
                break

    def _on_canvas_moved(self, kind: str, comp_id: str, dx: float, dy: float) -> None:
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        items = diag.shapes if kind == "shape" else diag.labels
        for item in items:
            if item.id == comp_id:
                b = item.bbox
                nx0 = max(0.0, min(1.0 - b.width, b.x0 + dx))
                ny0 = max(0.0, min(1.0 - b.height, b.y0 + dy))
                item.bbox = BBox(x0=nx0, y0=ny0, x1=nx0 + b.width, y1=ny0 + b.height)
                break
        self.container.active_state.dirty = True
        self._revectorize_preview(diag)

    def _on_canvas_resized(self, kind: str, comp_id: str, nx1: float, ny1: float) -> None:
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        items = diag.shapes if kind == "shape" else diag.labels
        for item in items:
            if item.id == comp_id:
                b = item.bbox
                item.bbox = BBox(
                    x0=b.x0,
                    y0=b.y0,
                    x1=max(b.x0 + 0.04, min(1.0, nx1)),
                    y1=max(b.y0 + 0.04, min(1.0, ny1)),
                )
                break
        self.container.active_state.dirty = True
        self._revectorize_preview(diag)

    def _update_label_text(self) -> None:
        diag = self._active_diagram()
        if diag is None or self._selected_kind != "label":
            QMessageBox.information(self, "Select Label", "Select a label component first.")
            return
        new_txt = self.label_edit.text().strip()
        if not new_txt:
            return
        self._push_undo(diag)
        for lbl in diag.labels:
            if lbl.id == self._selected_id:
                lbl.text = new_txt
                lbl.source = "manual"
                lbl.confidence = 1.0
                break
        self.container.active_state.dirty = True
        self._populate_components(diag)
        self._revectorize_preview(diag)

    def _add_shape(self) -> None:
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        sid = f"shape_{len(diag.shapes) + 1}"
        diag.shapes.append(
            DiagramShape(id=sid, kind="rectangle", bbox=BBox(x0=0.35, y0=0.35, x1=0.60, y1=0.55), confidence=1.0)
        )
        self.container.active_state.dirty = True
        self._populate_components(diag)
        self._revectorize_preview(diag)

    def _add_label(self) -> None:
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        lid = f"lbl_{len(diag.labels) + 1}"
        diag.labels.append(
            DiagramLabel(
                id=lid,
                text="New Label",
                bbox=BBox(x0=0.38, y0=0.40, x1=0.58, y1=0.50),
                source="manual",
                confidence=1.0,
            )
        )
        self.container.active_state.dirty = True
        self._populate_components(diag)
        self._revectorize_preview(diag)

    def _delete_selected(self) -> None:
        diag = self._active_diagram()
        if diag is None or not self._selected_id:
            return
        self._push_undo(diag)
        for col in (diag.shapes, diag.connectors, diag.labels):
            for item in col:
                if item.id == self._selected_id:
                    item.deleted = True
        self.container.active_state.dirty = True
        self._populate_components(diag)
        self._revectorize_preview(diag)

    def _save_to_diagram_library(self) -> None:
        diag = self._active_diagram()
        if diag is None:
            return
        src_doc = self.container.active_state.document_title or "Edited Diagram"
        name = diag.caption.strip()[:60] if diag.caption.strip() else f"{src_doc}_{diag.id}"
        rec = self.container.repo.save_diagram_to_library(diag, name=name, source_document=src_doc)
        self.status_message.emit(f"Saved '{rec.name}' to Diagram Library.")

    def _restore_deleted(self) -> None:
        diag = self._active_diagram()
        if diag is None:
            return
        self._push_undo(diag)
        for col in (diag.shapes, diag.connectors, diag.labels):
            for item in col:
                item.deleted = False
        self.container.active_state.dirty = True
        self._populate_components(diag)
        self._revectorize_preview(diag)
