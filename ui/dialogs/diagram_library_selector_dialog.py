"""Modal selector dialog to browse, preview, and insert a stored Diagram Library asset onto the current page."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.diagram.diagram_models import DetectedDiagram
from database.models import DiagramLibraryRecord
from ui.pages.diagram_library_page import _pixmap_from_b64
from ui.widgets.diagram_editor_widget import DiagramVectorCanvas


class DiagramLibrarySelectorDialog(QDialog):
    """Allows selecting and previewing a reusable library diagram during Final Document Review."""

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(parent)
        self.container = container
        self.setWindowTitle("Insert from Diagram Library")
        self.resize(840, 560)
        self._records: list[DiagramLibraryRecord] = []

        root = QVBoxLayout(self)
        root.setSpacing(8)

        search_row = QHBoxLayout()
        search_row.addWidget(QLabel("Search Diagrams:"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter by name or source PDF...")
        self.search_edit.textChanged.connect(self._reload)
        search_row.addWidget(self.search_edit, 1)
        root.addLayout(search_row)

        split = QSplitter(Qt.Orientation.Horizontal)
        self.list_widget = QListWidget()
        self.list_widget.setIconSize(QSize(96, 64))
        self.list_widget.currentItemChanged.connect(self._on_selected)
        self.list_widget.itemDoubleClicked.connect(lambda _it: self.accept())
        split.addWidget(self.list_widget)

        from PySide6.QtWidgets import QWidget

        panel = QWidget()
        p_lay = QVBoxLayout(panel)
        self.info_lbl = QLabel("Select a diagram to preview.")
        self.info_lbl.setWordWrap(True)
        p_lay.addWidget(self.info_lbl)
        self.preview_canvas = DiagramVectorCanvas()
        self.preview_canvas.set_theme_name(container.config.theme)
        self.preview_canvas.set_edit_mode("components")
        p_lay.addWidget(self.preview_canvas, 1)
        split.addWidget(panel)
        split.setSizes([380, 440])
        root.addWidget(split, 1)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("Insert onto Current Page")
        self._ok_btn = btns.button(QDialogButtonBox.StandardButton.Ok)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

        self._reload()

    def _reload(self) -> None:
        q = self.search_edit.text().strip()
        self._records = self.container.repo.list_library_diagrams(search=q)
        self.list_widget.clear()
        for rec in self._records:
            text_state = "Labels Complete" if rec.text_extraction_complete else "Review Labels"
            item = QListWidgetItem(
                f"{rec.name}\n{rec.source_document or 'Document'} (p.{rec.source_page}) | "
                f"{rec.component_count} components | {text_state}"
            )
            pix = _pixmap_from_b64(rec.thumbnail_b64)
            if not pix.isNull():
                item.setIcon(QIcon(pix.scaled(96, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)))
            item.setData(Qt.ItemDataRole.UserRole, rec.diagram_uid)
            self.list_widget.addItem(item)

        if self._records:
            self.list_widget.setCurrentRow(0)
            self._ok_btn.setEnabled(True)
        else:
            self.info_lbl.setText("No saved diagrams in Diagram Library yet. Save diagrams during Document Import or Diagram Editor.")
            self.preview_canvas.set_data(None, None)
            self._ok_btn.setEnabled(False)

    def _on_selected(self) -> None:
        rec = self.selected_record()
        if rec is None:
            return
        diag = DetectedDiagram.model_validate_json(rec.diagram_json)
        self.info_lbl.setText(
            f"<b>{rec.name}</b> | Source: {rec.source_document or 'Document'} p.{rec.source_page} | "
            f"Shapes: {len(diag.active_shapes())}, Connectors: {len(diag.active_connectors())}, Labels: {len(diag.active_labels())}"
        )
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
        self.preview_canvas.set_page_frame(pw, ph, pc.margin_left_mm, pc.margin_top_mm, pc.margin_right_mm, pc.margin_bottom_mm)
        self.preview_canvas.set_data(diag, block)

    def selected_record(self) -> DiagramLibraryRecord | None:
        item = self.list_widget.currentItem()
        if item is None:
            return None
        uid = item.data(Qt.ItemDataRole.UserRole)
        return next((r for r in self._records if r.diagram_uid == uid), None)

    def selected_diagram(self) -> tuple[str, DetectedDiagram] | None:
        rec = self.selected_record()
        if rec is None:
            return None
        return rec.diagram_uid, DetectedDiagram.model_validate_json(rec.diagram_json)
