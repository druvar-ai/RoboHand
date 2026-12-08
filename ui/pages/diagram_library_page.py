"""Section D: Reusable Diagram Library — store, search, preview, rename, duplicate, edit, and insert diagrams."""

from __future__ import annotations

import json

from PySide6.QtCore import QMimeData, QSize, Qt
from PySide6.QtGui import QDrag, QIcon, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.diagram.diagram_models import DetectedDiagram
from core.document.editor_session import insert_library_diagram_into_page
from database.models import DiagramLibraryRecord
from ui.dialogs.confirm_dialog import confirm_destructive_action
from ui.pages.base_page import BasePage
from ui.widgets.diagram_editor_widget import DiagramVectorCanvas

LIBRARY_DIAGRAM_MIME_TYPE = "application/x-handwrite-library-diagram"


def _pixmap_from_b64(b64: str) -> QPixmap:
    if not b64:
        return QPixmap()
    import base64

    pix = QPixmap()
    try:
        pix.loadFromData(base64.b64decode(b64))
    except Exception:
        return QPixmap()
    return pix


class _LibraryListWidget(QListWidget):
    """Thumbnail list supporting dragging stored library diagrams onto final review pages."""

    def startDrag(self, supportedActions) -> None:
        item = self.currentItem()
        if item is None:
            return
        uid = item.data(Qt.ItemDataRole.UserRole)
        if not uid:
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(LIBRARY_DIAGRAM_MIME_TYPE, json.dumps({"diagram_uid": str(uid)}).encode("utf-8"))
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


class DiagramLibraryPage(BasePage):
    page_key = "diagram_library"
    page_title = "Diagram Library"
    page_subtitle = (
        "Reusable structured vector diagrams (shapes, connectors, arrowheads, and labels); "
        "edit copies independently without modifying saved originals"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)
        self._records: list[DiagramLibraryRecord] = []

        # --- Top Header Actions ---
        self.btn_insert = QPushButton("Insert into Current Document")
        self.btn_insert.setObjectName("PrimaryButton")
        self.btn_insert.clicked.connect(self.insert_selected_into_document)

        self.btn_edit_copy = QPushButton("Edit Copy in Diagram Editor")
        self.btn_edit_copy.setProperty("secondary", True)
        self.btn_edit_copy.clicked.connect(self._edit_copy_in_editor)

        self.btn_dup = QPushButton("Duplicate")
        self.btn_dup.setProperty("secondary", True)
        self.btn_dup.clicked.connect(self.duplicate_selected)

        self.btn_rename = QPushButton("Rename...")
        self.btn_rename.setProperty("secondary", True)
        self.btn_rename.clicked.connect(self.rename_selected)

        self.btn_delete = QPushButton("Delete")
        self.btn_delete.setProperty("danger", True)
        self.btn_delete.clicked.connect(self.delete_selected)

        for w in (self.btn_insert, self.btn_edit_copy, self.btn_dup, self.btn_rename, self.btn_delete):
            self.header_actions.addWidget(w)

        # --- Search & Filter Bar ---
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        filter_row.addWidget(QLabel("Search:"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search by diagram name, source PDF, or type...")
        self.search_edit.textChanged.connect(self.refresh_library)
        filter_row.addWidget(self.search_edit, 1)

        filter_row.addWidget(QLabel("Source Document:"))
        self.source_filter_combo = QComboBox()
        self.source_filter_combo.addItem("All Sources", "")
        self.source_filter_combo.currentIndexChanged.connect(self.refresh_library)
        filter_row.addWidget(self.source_filter_combo)
        self.root_layout.addLayout(filter_row)

        # --- Split View: Thumbnail Grid/List (Left) + Structured Preview & Details (Right) ---
        split = QSplitter(Qt.Orientation.Horizontal)

        left_box = QGroupBox("Stored Reusable Diagrams (Drag or Select)")
        left_lay = QVBoxLayout(left_box)
        self.diag_list = _LibraryListWidget()
        self.diag_list.setIconSize(QSize(112, 72))
        self.diag_list.setDragEnabled(True)
        self.diag_list.currentItemChanged.connect(self._on_selection_changed)
        left_lay.addWidget(self.diag_list, 1)
        split.addWidget(left_box)

        right_box = QGroupBox("Vector Structure Preview & Asset Metadata")
        right_lay = QVBoxLayout(right_box)
        self.meta_lbl = QLabel("Select a diagram from the library to preview its vector geometry and labels.")
        self.meta_lbl.setWordWrap(True)
        right_lay.addWidget(self.meta_lbl)

        self.orig_thumb_lbl = QLabel("No preview thumbnail")
        self.orig_thumb_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.orig_thumb_lbl.setMinimumHeight(130)
        right_lay.addWidget(self.orig_thumb_lbl)

        self.vector_preview = DiagramVectorCanvas()
        self.vector_preview.setEditMode_safe = False
        self.vector_preview.set_edit_mode("components")
        self.vector_preview.setMinimumHeight(250)
        right_lay.addWidget(self.vector_preview, 1)

        self.labels_summary_lbl = QLabel("")
        self.labels_summary_lbl.setWordWrap(True)
        right_lay.addWidget(self.labels_summary_lbl)
        split.addWidget(right_box)

        split.setSizes([520, 540])
        self.root_layout.addWidget(split, 1)

    def set_theme_name(self, theme_name: str) -> None:
        self.vector_preview.set_theme_name(theme_name)

    def on_activated(self) -> None:
        self._reload_source_filter()
        self.refresh_library()

    def _reload_source_filter(self) -> None:
        cur_data = self.source_filter_combo.currentData() or ""
        all_rows = self.container.repo.list_library_diagrams()
        sources = sorted({r.source_document for r in all_rows if r.source_document})
        self.source_filter_combo.blockSignals(True)
        self.source_filter_combo.clear()
        self.source_filter_combo.addItem("All Sources", "")
        for src in sources:
            self.source_filter_combo.addItem(src, src)
        idx = max(0, self.source_filter_combo.findData(cur_data))
        self.source_filter_combo.setCurrentIndex(idx)
        self.source_filter_combo.blockSignals(False)

    def refresh_library(self) -> None:
        q = self.search_edit.text().strip()
        src = str(self.source_filter_combo.currentData() or "")
        self._records = self.container.repo.list_library_diagrams(search=q, source_document=src)
        self.diag_list.clear()
        for rec in self._records:
            date_str = rec.created_at.strftime("%Y-%m-%d %H:%M") if rec.created_at else ""
            text_tag = "Complete" if rec.text_extraction_complete else "Needs Review"
            item = QListWidgetItem(
                f"{rec.name}\n"
                f"Source: {rec.source_document or 'Document'} (p.{rec.source_page}) | "
                f"Components: {rec.component_count} | Text: {text_tag} | Added: {date_str}"
            )
            pix = _pixmap_from_b64(rec.thumbnail_b64)
            if not pix.isNull():
                item.setIcon(QIcon(pix.scaled(112, 72, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)))
            item.setData(Qt.ItemDataRole.UserRole, rec.diagram_uid)
            self.diag_list.addItem(item)

        has_items = bool(self._records)
        if has_items:
            self.diag_list.setCurrentRow(0)
        else:
            self._clear_preview()
        for b in (self.btn_insert, self.btn_edit_copy, self.btn_dup, self.btn_rename, self.btn_delete):
            b.setEnabled(has_items)

    def _clear_preview(self) -> None:
        self.meta_lbl.setText("Diagram Library is empty or no matches for filter.")
        self.orig_thumb_lbl.setPixmap(QPixmap())
        self.orig_thumb_lbl.setText("No diagram selected.")
        self.vector_preview.set_data(None, None)
        self.labels_summary_lbl.setText("")

    def selected_record(self) -> DiagramLibraryRecord | None:
        item = self.diag_list.currentItem()
        if item is None:
            return None
        uid = item.data(Qt.ItemDataRole.UserRole)
        return next((r for r in self._records if r.diagram_uid == uid), None)

    def _on_selection_changed(self) -> None:
        rec = self.selected_record()
        if rec is None:
            self._clear_preview()
            return
        try:
            diag = DetectedDiagram.model_validate_json(rec.diagram_json)
        except Exception:
            self._clear_preview()
            return

        date_str = rec.created_at.strftime("%Y-%m-%d %H:%M") if rec.created_at else ""
        text_status = "Complete" if rec.text_extraction_complete else "Incomplete / Review needed"
        self.meta_lbl.setText(
            f"<b>{rec.name}</b> | Type: {rec.diagram_type} | Source: {rec.source_document or 'Unknown'} "
            f"(Page {rec.source_page}) | Added: {date_str} | "
            f"Shapes: {len(diag.active_shapes())}, Connectors: {len(diag.active_connectors())}, "
            f"Labels: {len(diag.active_labels())} ({text_status})"
        )
        pix = _pixmap_from_b64(rec.thumbnail_b64 or diag.crop_b64)
        if not pix.isNull():
            self.orig_thumb_lbl.setPixmap(
                pix.scaled(360, 140, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )
        else:
            self.orig_thumb_lbl.setPixmap(QPixmap())
            self.orig_thumb_lbl.setText("Vector diagram asset (no raster preview)")

        # Reconstruct vector strokes cleanly for preview
        pc = self.container.active_state.page_config
        pw, ph = pc.effective_dimensions()
        block = self.container.layout_engine.vectorizer.vectorize_diagram(
            diag.model_copy(update={"scale": 1.0, "offset_x_mm": 0.0, "offset_y_mm": 0.0}),
            origin_x_mm=12.0,
            origin_y_mm=14.0,
            target_width_mm=min(120.0, pw - 24.0),
            target_height_mm=min(120.0, (pw - 24.0) * (diag.page_bbox_pt.height / max(1.0, diag.page_bbox_pt.width))),
            profile=self.container.active_state.active_profile,
            seed=diag.diagram_seed,
        )
        self.vector_preview.set_page_frame(pw, ph, pc.margin_left_mm, pc.margin_top_mm, pc.margin_right_mm, pc.margin_bottom_mm)
        self.vector_preview.set_data(diag, block)
        lbl_texts = [l.text for l in diag.active_labels() if l.text.strip()]
        self.labels_summary_lbl.setText("Preserved Labels: " + (", ".join(lbl_texts[:10]) if lbl_texts else "(none)"))

    def rename_selected(self) -> None:
        rec = self.selected_record()
        if rec is None:
            return
        new_name, ok = QInputDialog.getText(self, "Rename Diagram", "New diagram name:", text=rec.name)
        if ok and new_name.strip():
            self.container.repo.rename_library_diagram(rec.diagram_uid, new_name.strip())
            self.refresh_library()
            self.status_message.emit(f"Renamed library diagram to '{new_name.strip()}'.")

    def duplicate_selected(self) -> None:
        rec = self.selected_record()
        if rec is None:
            return
        dup = self.container.repo.duplicate_library_diagram(rec.diagram_uid)
        if dup is not None:
            self._reload_source_filter()
            self.refresh_library()
            self.status_message.emit(f"Duplicated '{rec.name}' as '{dup.name}'.")

    def delete_selected(self) -> None:
        rec = self.selected_record()
        if rec is None:
            return
        if not confirm_destructive_action(
            self,
            "Delete Library Diagram",
            f"Delete '{rec.name}' from the reusable Diagram Library?",
        ):
            return
        self.container.repo.delete_library_diagram(rec.diagram_uid)
        self._reload_source_filter()
        self.refresh_library()
        self.status_message.emit(f"Deleted '{rec.name}' from Diagram Library.")

    def _edit_copy_in_editor(self) -> None:
        rec = self.selected_record()
        if rec is None:
            return
        import uuid

        st = self.container.active_state
        diag = DetectedDiagram.model_validate_json(rec.diagram_json)
        # Clone independently so editing never alters original library asset
        copy_diag = diag.model_copy(
            deep=True,
            update={
                "id": f"edit_{uuid.uuid4().hex[:8]}",
                "library_asset_id": rec.diagram_uid,
            },
        )
        st.detected_diagrams.append(copy_diag)
        st.selected_diagram_id = copy_diag.id
        self.state_changed.emit()
        self.status_message.emit(f"Opened independent copy of '{rec.name}' in Diagram Editor.")
        self.navigate_requested.emit("diagram_editor")

    def insert_selected_into_document(self) -> None:
        rec = self.selected_record()
        if rec is None:
            return
        st = self.container.active_state
        diag = DetectedDiagram.model_validate_json(rec.diagram_json)
        res = insert_library_diagram_into_page(
            st,
            st.selected_page_index,
            diag,
            library_asset_id=rec.diagram_uid,
            vectorizer=self.container.layout_engine.vectorizer,
            machine=st.active_machine,
        )
        self.container.editor_bridge.notify_edit_result(res)
        if not res.ok:
            QMessageBox.warning(self, "Insert Library Diagram", res.message)
            return
        self.state_changed.emit()
        self.status_message.emit(res.message)
        self.navigate_requested.emit("handwriting_preview")
