"""Separate resizable Full-Page Preview & Interactive Document Editing Window."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.container import ServiceContainer
from core.diagram.diagram_models import DetectedDiagram
from core.document.editor_session import (
    DocumentEditResult,
    delete_element,
    ensure_drawing_document,
    insert_library_diagram_into_page,
    move_diagram_between_pages,
    move_diagram_block,
    move_table_block,
    move_text_block,
    redo_edit,
    resize_diagram_block,
    resize_table_block,
    undo_edit,
    update_table_structure,
)
from core.printer.multipass import build_multipass_plan
from ui.dialogs.confirm_dialog import confirm_destructive_action
from ui.dialogs.diagram_library_selector_dialog import DiagramLibrarySelectorDialog
from ui.dialogs.table_editor_dialog import TableEditorDialog
from ui.widgets.page_thumbnail_panel import PageThumbnailNavigator
from ui.widgets.stroke_preview_widget import StrokePreviewWidget


class FullPagePreviewWindow(QWidget):
    """Resizable standalone window displaying full physical page with zoom, pan, scroll, and editing."""

    save_requested = Signal()

    def __init__(self, container: ServiceContainer, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.container = container
        self._syncing = False
        self.setWindowTitle("HandWrite Studio — Full-Page Document Preview & Editor")
        self.resize(1040, 800)
        self.setMinimumSize(560, 480)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(8)

        # Toolbar
        bar = QHBoxLayout()
        bar.setSpacing(6)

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

        self.btn_fit = QPushButton("Fit Window")
        self.btn_fit.setProperty("secondary", True)
        self.btn_fit.clicked.connect(self.fit_to_window)

        self.btn_actual = QPushButton("Actual Size")
        self.btn_actual.setProperty("secondary", True)
        self.btn_actual.clicked.connect(self.actual_size)

        self.zoom_lbl = QLabel("100%")
        self.zoom_lbl.setMinimumWidth(48)

        self.cb_pen_up = QCheckBox("Pen-Up")
        self.cb_pen_up.toggled.connect(lambda v: self.canvas.set_show_pen_up(v))

        self.cb_snap = QCheckBox("Snap")
        self.cb_snap.setChecked(True)
        self.cb_snap.toggled.connect(lambda v: self.canvas.set_snap_enabled(v))

        self.btn_insert_lib = QPushButton("Insert Diagram...")
        self.btn_insert_lib.setProperty("secondary", True)
        self.btn_insert_lib.setToolTip("Insert from Diagram Library onto current page")
        self.btn_insert_lib.clicked.connect(self._insert_from_library)

        self.btn_edit_table = QPushButton("Edit Table...")
        self.btn_edit_table.setProperty("secondary", True)
        self.btn_edit_table.setToolTip("Open Table Editor for selected table")
        self.btn_edit_table.clicked.connect(self._edit_selected_table)

        self.btn_undo = QPushButton("Undo")
        self.btn_undo.setProperty("secondary", True)
        self.btn_undo.setToolTip("Undo last edit (Ctrl+Z)")
        self.btn_undo.clicked.connect(self.undo)

        self.btn_redo = QPushButton("Redo")
        self.btn_redo.setProperty("secondary", True)
        self.btn_redo.setToolTip("Redo edit (Ctrl+Y)")
        self.btn_redo.clicked.connect(self.redo)

        self.btn_delete = QPushButton("Delete")
        self.btn_delete.setProperty("danger", True)
        self.btn_delete.setToolTip("Delete selected element after confirmation (Del)")
        self.btn_delete.clicked.connect(self.delete_selected)

        self.btn_save = QPushButton("Save")
        self.btn_save.setToolTip("Save project changes (Ctrl+S)")
        self.btn_save.clicked.connect(self.save_requested.emit)

        for w in (
            self.page_spin,
            self.btn_zoom_out,
            self.btn_zoom_in,
            self.btn_fit,
            self.btn_actual,
            self.zoom_lbl,
            self.cb_pen_up,
            self.cb_snap,
        ):
            bar.addWidget(w)
        bar.addStretch()
        for w in (self.btn_insert_lib, self.btn_edit_table, self.btn_undo, self.btn_redo, self.btn_delete, self.btn_save):
            bar.addWidget(w)
        root.addLayout(bar)

        # Body: Page strip on left + Scrollable full-page canvas on right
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
        self.canvas.text_moved.connect(self._on_text_moved)
        self.canvas.table_moved.connect(self._on_table_moved)
        self.canvas.table_resized.connect(self._on_table_resized)
        self.canvas.diagram_moved.connect(self._on_diagram_moved)
        self.canvas.diagram_resized.connect(self._on_diagram_resized)
        if hasattr(self.canvas, "library_diagram_dropped"):
            self.canvas.library_diagram_dropped.connect(self._insert_library_by_uid)
        self.canvas.zoom_changed.connect(self._on_zoom_changed)
        self.scroll_area.setWidget(self.canvas)
        body.addWidget(self.scroll_area, 1)
        root.addLayout(body, 1)

        # Footer selection & warning strip
        self.info_lbl = QLabel("Click any text block or diagram to select, drag, or resize.")
        self.info_lbl.setWordWrap(True)
        root.addWidget(self.info_lbl)

        # Shortcuts
        QShortcut(QKeySequence("Ctrl+Z"), self).activated.connect(self.undo)
        QShortcut(QKeySequence("Ctrl+Y"), self).activated.connect(self.redo)
        QShortcut(QKeySequence("Ctrl+S"), self).activated.connect(self.save_requested.emit)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self).activated.connect(self.delete_selected)

        # Listen to authoritative bridge updates
        bridge = container.editor_bridge
        bridge.document_changed.connect(self.refresh_from_state)
        bridge.selection_changed.connect(self._on_external_selection)
        bridge.page_changed.connect(self._on_external_page_changed)

    def set_theme_name(self, theme_name: str) -> None:
        self.canvas.set_theme_name(theme_name)
        self.page_nav.set_theme_name(theme_name)

    def zoom_in(self) -> None:
        self.canvas.zoom_in()

    def zoom_out(self) -> None:
        self.canvas.zoom_out()

    def fit_to_window(self) -> None:
        self.canvas.fit_to_window()

    def actual_size(self) -> None:
        self.canvas.actual_size()

    def _on_zoom_changed(self, zoom: float) -> None:
        self.zoom_lbl.setText(f"{int(round(zoom * 100))}%")
        self.container.active_state.preview_zoom = float(zoom)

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
        self.btn_undo.setEnabled(bool(st.editor_undo_stack))
        self.btn_redo.setEnabled(bool(st.editor_redo_stack))
        self.btn_delete.setEnabled(bool(kind and eid))

        if kind == "text" and eid:
            tb = next((t for t in dpage.text_blocks if t.id == eid), None)
            if tb is not None:
                self.info_lbl.setText(
                    f"Page {dpage.page_index + 1}/{len(doc.pages)} | Selected: Text Block ({tb.id}) | "
                    f"Pos: ({tb.bbox_mm.x0:.1f}, {tb.bbox_mm.y0:.1f}) mm | "
                    f"Size: {tb.bbox_mm.width:.1f} × {tb.bbox_mm.height:.1f} mm"
                )
                return
        elif kind == "diagram" and eid:
            db = next((d for d in dpage.diagram_blocks if d.diagram_id == eid), None)
            if db is not None:
                self.info_lbl.setText(
                    f"Page {dpage.page_index + 1}/{len(doc.pages)} | Selected: Diagram ({db.diagram_id}) | "
                    f"Pos: ({db.bbox_mm.x0:.1f}, {db.bbox_mm.y0:.1f}) mm | "
                    f"Size: {db.bbox_mm.width:.1f} × {db.bbox_mm.height:.1f} mm "
                    "(Drag corner handle to resize; Shift+Drag or use page thumbnails to move pages)"
                )
                return
        self.info_lbl.setText(
            f"Page {dpage.page_index + 1} of {len(doc.pages)} | "
            f"{dpage.width_mm:.0f} × {dpage.height_mm:.0f} mm | "
            f"Text blocks: {len(dpage.text_blocks)} | Diagrams: {len(dpage.diagram_blocks)}"
        )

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
        self.canvas.set_selection(kind, eid)
        self._update_info_label()

    def _on_element_selected(self, kind: str, eid: str) -> None:
        st = self.container.active_state
        st.selected_element_kind = kind
        st.selected_element_id = eid
        self.container.editor_bridge.notify_selection_changed(st.selected_page_index, kind, eid)
        self._update_info_label()

    def _handle_result(self, res: DocumentEditResult) -> None:
        self.container.editor_bridge.notify_edit_result(res)
        if not res.ok:
            QMessageBox.warning(self, "Edit Not Applied", res.message)
        elif res.warnings:
            self.info_lbl.setText(f"{res.message}  |  Warning: {' '.join(res.warnings)}")

    def _on_text_moved(self, block_id: str, dx_mm: float, dy_mm: float) -> None:
        st = self.container.active_state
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

    def _on_diagram_moved(self, diagram_id: str, dx_mm: float, dy_mm: float) -> None:
        st = self.container.active_state
        res = move_diagram_block(st, st.selected_page_index, diagram_id, dx_mm, dy_mm, machine=st.active_machine)
        self._handle_result(res)

    def _on_diagram_resized(self, diagram_id: str, new_w_mm: float) -> None:
        st = self.container.active_state
        res = resize_diagram_block(st, st.selected_page_index, diagram_id, new_w_mm, machine=st.active_machine)
        self._handle_result(res)

    def _on_move_diagram_to_page(self, src_idx: int, dest_idx: int, diagram_id: str) -> None:
        st = self.container.active_state
        res = move_diagram_between_pages(st, src_idx, dest_idx, diagram_id, machine=st.active_machine)
        self._handle_result(res)

    def undo(self) -> None:
        res = undo_edit(self.container.active_state)
        self.container.editor_bridge.notify_edit_result(res)

    def redo(self) -> None:
        res = redo_edit(self.container.active_state)
        self.container.editor_bridge.notify_edit_result(res)

    def delete_selected(self) -> None:
        st = self.container.active_state
        if not (st.selected_element_kind and st.selected_element_id):
            return
        if not confirm_destructive_action(
            self,
            "Delete Element",
            f"Delete selected {st.selected_element_kind} element '{st.selected_element_id}' from Page {st.selected_page_index + 1}?",
        ):
            return
        res = delete_element(
            st,
            st.selected_page_index,
            st.selected_element_kind,
            st.selected_element_id,
            machine=st.active_machine,
        )
        self._handle_result(res)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_from_state()
