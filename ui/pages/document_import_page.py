"""Page 6: Document Import — extract text and diagrams (PDF/DOCX/TXT/OCR) with Diagram Management."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.diagram.diagram_models import BBox, DetectedDiagram
from core.document.extractor import is_tesseract_available
from core.document.ocr_utils import is_any_ocr_available
from core.document.models import ExtractedDocument
from ui.pages.base_page import BasePage


class _ManualRegionDialog(QDialog):
    """Dialog to specify a manual PDF page region (pt) if a diagram was ambiguous or missed."""

    def __init__(self, max_pages: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Manual PDF Diagram Region Selection")
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.page_spin = QSpinBox()
        self.page_spin.setRange(1, max(1, max_pages))
        self.x0 = QDoubleSpinBox()
        self.x0.setRange(0, 1200)
        self.x0.setValue(60)
        self.y0 = QDoubleSpinBox()
        self.y0.setRange(0, 1600)
        self.y0.setValue(450)
        self.x1 = QDoubleSpinBox()
        self.x1.setRange(10, 1200)
        self.x1.setValue(540)
        self.y1 = QDoubleSpinBox()
        self.y1.setRange(10, 1600)
        self.y1.setValue(720)
        form.addRow("PDF Page:", self.page_spin)
        form.addRow("X0 (pt):", self.x0)
        form.addRow("Y0 (pt):", self.y0)
        form.addRow("X1 (pt):", self.x1)
        form.addRow("Y1 (pt):", self.y1)
        lay.addLayout(form)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)


class DocumentImportPage(BasePage):
    page_key = "document_import"
    page_title = "Document Import"
    page_subtitle = (
        "Import TXT, PDF, DOCX, or scanned images; inspect extracted text and detected PDF diagrams "
        "with inclusion & space-reservation choices"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        browse_btn = QPushButton("Browse Document...")
        browse_btn.clicked.connect(self._browse_document)
        self.manual_diag_btn = QPushButton("+ Manual Diagram Region")
        self.manual_diag_btn.setProperty("secondary", True)
        self.manual_diag_btn.setEnabled(False)
        self.manual_diag_btn.clicked.connect(self._manual_region_detect)
        self.send_btn = QPushButton("Send Reviewed Text & Diagrams to Editor →")
        self.send_btn.setEnabled(False)
        self.send_btn.clicked.connect(self._send_to_editor)
        self.header_actions.addWidget(browse_btn)
        self.header_actions.addWidget(self.manual_diag_btn)
        self.header_actions.addWidget(self.send_btn)

        info_box = QGroupBox("Extraction Metadata & Warnings")
        info_lay = QVBoxLayout(info_box)
        self.ocr_status_label = QLabel()
        self.doc_meta_label = QLabel("No document imported yet.")
        self.doc_meta_label.setWordWrap(True)
        info_lay.addWidget(self.ocr_status_label)
        info_lay.addWidget(self.doc_meta_label)
        self.root_layout.addWidget(info_box)

        split = QSplitter(Qt.Orientation.Horizontal)

        # Left: Extracted Text
        edit_box = QGroupBox("Extracted Text (Editable for Pre-Generation Review)")
        edit_lay = QVBoxLayout(edit_box)
        self.preview_edit = QPlainTextEdit()
        edit_lay.addWidget(self.preview_edit, 1)
        split.addWidget(edit_box)

        # Right: Diagram Management (Feature 2)
        diag_box = QGroupBox("Diagram Management (Detected Figures & Inclusion Controls)")
        diag_lay = QVBoxLayout(diag_box)

        self.diag_list = QListWidget()
        self.diag_list.currentItemChanged.connect(self._on_diagram_selected)
        diag_lay.addWidget(self.diag_list, 1)

        self.thumb_label = QLabel("No diagram selected.")
        self.thumb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setMinimumHeight(130)
        diag_lay.addWidget(self.thumb_label)

        self.diag_details_label = QLabel()
        self.diag_details_label.setWordWrap(True)
        diag_lay.addWidget(self.diag_details_label)

        # Inclusion choice controls
        choice_box = QGroupBox("Diagram Inclusion Choice")
        choice_lay = QVBoxLayout(choice_box)
        self.rb_include = QRadioButton("1. Include this diagram (vectorize shapes, connectors & handwritten labels)")
        self.rb_exclude = QRadioButton("2. Do not include this diagram")
        self._inc_group = QButtonGroup(self)
        self._inc_group.addButton(self.rb_include)
        self._inc_group.addButton(self.rb_exclude)
        choice_lay.addWidget(self.rb_include)
        choice_lay.addWidget(self.rb_exclude)

        self.reserve_question_lbl = QLabel("Should we reserve the original space for this diagram?")
        self.rb_reserve_yes = QRadioButton("Yes, leave blank space (preserve diagram dimensions)")
        self.rb_reserve_no = QRadioButton("No, automatically rearrange the remaining content (reflow)")
        self._res_group = QButtonGroup(self)
        self._res_group.addButton(self.rb_reserve_yes)
        self._res_group.addButton(self.rb_reserve_no)
        choice_lay.addWidget(self.reserve_question_lbl)
        choice_lay.addWidget(self.rb_reserve_yes)
        choice_lay.addWidget(self.rb_reserve_no)

        for rb in (self.rb_include, self.rb_exclude, self.rb_reserve_yes, self.rb_reserve_no):
            rb.toggled.connect(self._on_choice_toggled)

        diag_lay.addWidget(choice_box)

        self.edit_diag_btn = QPushButton("Open Selected in Diagram Editor →")
        self.edit_diag_btn.setEnabled(False)
        self.edit_diag_btn.clicked.connect(self._open_in_diagram_editor)

        lib_btn_row = QHBoxLayout()
        self.save_lib_btn = QPushButton("Save Selected to Diagram Library")
        self.save_lib_btn.setProperty("secondary", True)
        self.save_lib_btn.setEnabled(False)
        self.save_lib_btn.clicked.connect(self._save_selected_to_library)

        self.save_all_lib_btn = QPushButton("Save All to Library")
        self.save_all_lib_btn.setProperty("secondary", True)
        self.save_all_lib_btn.setEnabled(False)
        self.save_all_lib_btn.clicked.connect(self._save_all_to_library)
        lib_btn_row.addWidget(self.save_lib_btn, 1)
        lib_btn_row.addWidget(self.save_all_lib_btn)

        diag_lay.addWidget(self.edit_diag_btn)
        diag_lay.addLayout(lib_btn_row)

        split.addWidget(diag_box)
        split.setSizes([560, 520])
        self.root_layout.addWidget(split, 1)

        self._last_doc: ExtractedDocument | None = None
        self._diagrams: list[DetectedDiagram] = []

    def on_activated(self) -> None:
        tess_ok = is_tesseract_available(self.container.config.tesseract_cmd)
        any_ocr = is_any_ocr_available(self.container.config.tesseract_cmd)
        if tess_ok:
            ocr_txt = "OCR Engine: Tesseract + Built-in Windows OCR AVAILABLE"
        elif any_ocr:
            ocr_txt = "OCR Engine: Built-in Windows Offline OCR AVAILABLE (Diagram/table label OCR active)"
        else:
            ocr_txt = "OCR Engine: NOT FOUND (PDF vector text/shapes work; image label review in Diagram Editor)"
        self.ocr_status_label.setText(ocr_txt)
        if self.container.active_state.detected_diagrams and not self._diagrams:
            self._diagrams = self.container.active_state.detected_diagrams
            self._refresh_diagram_list()

    def _browse_document(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Import Document",
            str(self.container.config.workspace_root),
            "Documents (*.txt *.pdf *.docx *.jpg *.jpeg *.png *.tiff *.tif)",
        )
        if not path_str:
            return

        def _work():
            return self.container.document_extractor.extract(path_str)

        def _done(doc: ExtractedDocument) -> None:
            self._last_doc = doc
            self._diagrams = doc.all_diagrams()
            self.container.active_state.extracted_document = doc
            self.container.active_state.detected_diagrams = self._diagrams
            self.preview_edit.setPlainText(doc.full_text)
            self.send_btn.setEnabled(True)
            self.manual_diag_btn.setEnabled(doc.source_type == "pdf")
            warn_str = "\n".join(f"⚠ {w}" for w in doc.warnings[:6]) if doc.warnings else "No extraction warnings."
            tbl_cnt = len(doc.all_tables())
            self.doc_meta_label.setText(
                f"Title: {doc.title} | Type: {doc.source_type.upper()} | "
                f"Pages: {len(doc.pages)} | Paragraphs: {len(doc.paragraphs)} | "
                f"Tables Detected: {tbl_cnt} | Diagrams Detected: {len(self._diagrams)} | Characters: {doc.char_count}\n{warn_str}"
            )
            self._refresh_diagram_list()
            self.status_message.emit(
                f"Imported '{doc.title}' ({doc.char_count} chars, {tbl_cnt} table(s), {len(self._diagrams)} diagram(s))."
            )

        self.run_background(_work, busy_message="Extracting document text and diagrams...", on_success=_done)

    def _refresh_diagram_list(self) -> None:
        self.diag_list.clear()
        for d in self._diagrams:
            lbls = ", ".join(d.summary_labels()[:4]) or "(no OCR labels yet)"
            item = QListWidgetItem(
                f"Page {d.page_number} | {d.id} | {d.diagram_type} | conf={d.confidence:.2f} | [{d.inclusion_choice}]\nLabels: {lbls}"
            )
            item.setData(Qt.ItemDataRole.UserRole, d.id)
            self.diag_list.addItem(item)
        if self._diagrams:
            self.diag_list.setCurrentRow(0)
            self.edit_diag_btn.setEnabled(True)
            self.save_lib_btn.setEnabled(True)
            self.save_all_lib_btn.setEnabled(True)
        else:
            self.thumb_label.setText("No diagrams detected in this document.")
            self.diag_details_label.setText("")
            self.edit_diag_btn.setEnabled(False)
            self.save_lib_btn.setEnabled(False)
            self.save_all_lib_btn.setEnabled(False)
            self._set_choice_controls_enabled(False)

    def _selected_diagram(self) -> DetectedDiagram | None:
        item = self.diag_list.currentItem()
        if item is None:
            return None
        did = item.data(Qt.ItemDataRole.UserRole)
        for d in self._diagrams:
            if d.id == did:
                return d
        return None

    def _set_choice_controls_enabled(self, enabled: bool) -> None:
        for w in (self.rb_include, self.rb_exclude, self.rb_reserve_yes, self.rb_reserve_no):
            w.setEnabled(enabled)

    def _on_diagram_selected(self, current: QListWidgetItem | None, _prev) -> None:
        diag = self._selected_diagram()
        if diag is None:
            self._set_choice_controls_enabled(False)
            return
        self._set_choice_controls_enabled(True)
        self.container.active_state.selected_diagram_id = diag.id

        thumb_bytes = diag.get_thumbnail_png_bytes()
        if thumb_bytes:
            pm = QPixmap()
            pm.loadFromData(thumb_bytes, "PNG")
            self.thumb_label.setPixmap(
                pm.scaled(360, 150, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )
        else:
            self.thumb_label.setText("No preview thumbnail")

        labels_str = ", ".join(diag.summary_labels()[:6]) or "None"
        self.diag_details_label.setText(
            f"Page {diag.page_number} | Type: {diag.diagram_type} ({diag.source_kind}) | "
            f"Shapes: {len(diag.active_shapes())}, Connectors: {len(diag.active_connectors())} | "
            f"Confidence: {diag.confidence:.2f}\nLabels: {labels_str}"
        )

        for rb in (self.rb_include, self.rb_exclude, self.rb_reserve_yes, self.rb_reserve_no):
            rb.blockSignals(True)
        if diag.inclusion_choice == "include":
            self.rb_include.setChecked(True)
            self._set_reserve_visible(False)
        elif diag.inclusion_choice == "exclude_reserve_space":
            self.rb_exclude.setChecked(True)
            self.rb_reserve_yes.setChecked(True)
            self._set_reserve_visible(True)
        else:
            self.rb_exclude.setChecked(True)
            self.rb_reserve_no.setChecked(True)
            self._set_reserve_visible(True)
        for rb in (self.rb_include, self.rb_exclude, self.rb_reserve_yes, self.rb_reserve_no):
            rb.blockSignals(False)

    def _set_reserve_visible(self, visible: bool) -> None:
        self.reserve_question_lbl.setVisible(visible)
        self.rb_reserve_yes.setVisible(visible)
        self.rb_reserve_no.setVisible(visible)

    def _on_choice_toggled(self) -> None:
        diag = self._selected_diagram()
        if diag is None:
            return
        if self.rb_include.isChecked():
            diag.inclusion_choice = "include"
            self._set_reserve_visible(False)
        else:
            self._set_reserve_visible(True)
            if not self.rb_reserve_yes.isChecked() and not self.rb_reserve_no.isChecked():
                self.rb_reserve_yes.setChecked(True)
            diag.inclusion_choice = (
                "exclude_reserve_space" if self.rb_reserve_yes.isChecked() else "exclude_reflow"
            )
        cur_row = self.diag_list.currentRow()
        self._refresh_diagram_list()
        if cur_row >= 0:
            self.diag_list.setCurrentRow(cur_row)

    def _manual_region_detect(self) -> None:
        if self._last_doc is None or not self._last_doc.source_path:
            return
        dlg = _ManualRegionDialog(len(self._last_doc.pages), self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        bbox = BBox(
            x0=dlg.x0.value(),
            y0=dlg.y0.value(),
            x1=max(dlg.x0.value() + 20.0, dlg.x1.value()),
            y1=max(dlg.y0.value() + 20.0, dlg.y1.value()),
        )
        pg_num = dlg.page_spin.value()
        pdf_path = self._last_doc.source_path

        def _work():
            return self.container.diagram_detector.detect_manual_region(pdf_path, pg_num, bbox)

        def _done(diag: DetectedDiagram) -> None:
            self._diagrams.append(diag)
            if self._last_doc and 0 <= pg_num - 1 < len(self._last_doc.pages):
                self._last_doc.pages[pg_num - 1].diagrams.append(diag)
            self.container.active_state.detected_diagrams = self._diagrams
            self._refresh_diagram_list()

        self.run_background(_work, busy_message="Inspecting manual PDF region...", on_success=_done)

    def _open_in_diagram_editor(self) -> None:
        diag = self._selected_diagram()
        if diag:
            self.container.active_state.selected_diagram_id = diag.id
        self.navigate_requested.emit("diagram_editor")

    def _save_selected_to_library(self) -> None:
        diag = self._selected_diagram()
        if diag is None:
            return
        src_name = self._last_doc.title if self._last_doc else self.container.active_state.document_title
        default_name = diag.caption.strip()[:60] if diag.caption.strip() else f"{src_name}_{diag.id}"
        rec = self.container.repo.save_diagram_to_library(
            diag,
            name=default_name,
            source_document=src_name,
        )
        self.status_message.emit(f"Saved '{rec.name}' to Diagram Library.")

    def _save_all_to_library(self) -> None:
        if not self._diagrams:
            return
        src_name = self._last_doc.title if self._last_doc else self.container.active_state.document_title
        count = 0
        for diag in self._diagrams:
            default_name = diag.caption.strip()[:60] if diag.caption.strip() else f"{src_name}_{diag.id}"
            self.container.repo.save_diagram_to_library(
                diag,
                name=default_name,
                source_document=src_name,
            )
            count += 1
        self.status_message.emit(f"Saved {count} diagram(s) to Diagram Library.")

    def _send_to_editor(self) -> None:
        reviewed = self.preview_edit.toPlainText()
        if not reviewed.strip() and not self._diagrams:
            QMessageBox.warning(self, "Empty Document", "Extracted text and diagram list are both empty.")
            return
        st = self.container.active_state
        st.document_text = reviewed
        st.extracted_document = self._last_doc
        st.detected_diagrams = self._diagrams
        if self._last_doc:
            st.document_title = self._last_doc.title
            if st.project_id is not None and st.project_dir is not None:
                from core.security import atomic_write_text, sanitize_filename

                txt_path = st.project_dir / f"{sanitize_filename(self._last_doc.title)}.txt"
                atomic_write_text(txt_path, reviewed)
                self.container.repo.add_document(
                    project_id=st.project_id,
                    title=self._last_doc.title,
                    source_type=self._last_doc.source_type,
                    source_path=self._last_doc.source_path,
                    text_file_path=str(txt_path),
                    char_count=len(reviewed),
                    page_count=len(self._last_doc.pages),
                )
        self.state_changed.emit()
        self.navigate_requested.emit("text_editor")
