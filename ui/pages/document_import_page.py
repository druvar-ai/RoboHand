"""Page 6: Document Import — multi-PDF queue, handwriting OCR (TrOCR), OCR review, and Diagram Management."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtGui import QColor, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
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
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.diagram.diagram_models import BBox, DetectedDiagram
from core.document.extractor import inspect_pdf_page_count, is_tesseract_available
from core.document.handwriting_ocr import (
    OCRCancelledError,
    TrOCRHandwritingRecognizer,
    check_handwriting_ocr_status,
)
from core.document.models import DocumentPage, ExtractedDocument
from core.document.ocr_utils import is_any_ocr_available
from ui.pages.base_page import BasePage
from ui.workers import BackgroundWorker


@dataclass
class _QueuedPDF:
    path: Path
    page_count: int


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
        form.addRow("Combined Page:", self.page_spin)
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
        "Import TXT, DOCX, scanned images, or multiple ordered PDFs; run offline-cached TrOCR handwriting "
        "recognition on scanned pages, review OCR output, and manage detected PDF diagrams"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        self.browse_btn = QPushButton("Add PDF(s) / Document...")
        self.browse_btn.clicked.connect(self._browse_document)
        self.manual_diag_btn = QPushButton("+ Manual Diagram Region")
        self.manual_diag_btn.setProperty("secondary", True)
        self.manual_diag_btn.setEnabled(False)
        self.manual_diag_btn.clicked.connect(self._manual_region_detect)
        self.send_btn = QPushButton("Send Reviewed Text & Diagrams to Editor →")
        self.send_btn.setEnabled(False)
        self.send_btn.clicked.connect(self._send_to_editor)
        self.header_actions.addWidget(self.browse_btn)
        self.header_actions.addWidget(self.manual_diag_btn)
        self.header_actions.addWidget(self.send_btn)

        # --- OCR status, model setup & metadata ---
        info_box = QGroupBox("OCR Engine Status, Extraction Metadata & Progress")
        info_lay = QVBoxLayout(info_box)

        status_row = QHBoxLayout()
        self.ocr_status_label = QLabel()
        self.ocr_status_label.setWordWrap(True)
        self.setup_ocr_btn = QPushButton("Setup / Cache OCR Model")
        self.setup_ocr_btn.setProperty("secondary", True)
        self.setup_ocr_btn.setToolTip(
            "Download and cache the Microsoft TrOCR handwriting recognition model locally for offline use."
        )
        self.setup_ocr_btn.clicked.connect(self._setup_ocr_model)
        status_row.addWidget(self.ocr_status_label, 1)
        status_row.addWidget(self.setup_ocr_btn)
        info_lay.addLayout(status_row)

        self.doc_meta_label = QLabel("No document imported yet.")
        self.doc_meta_label.setWordWrap(True)
        info_lay.addWidget(self.doc_meta_label)

        prog_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_label = QLabel("")
        self.progress_label.setWordWrap(True)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("secondary", True)
        self.cancel_btn.clicked.connect(self._cancel_active_task)
        prog_row.addWidget(self.progress_bar, 2)
        prog_row.addWidget(self.progress_label, 3)
        prog_row.addWidget(self.cancel_btn)
        for w in (self.progress_bar, self.progress_label, self.cancel_btn):
            w.setVisible(False)
        info_lay.addLayout(prog_row)

        self.root_layout.addWidget(info_box)

        # --- Multi-PDF Upload Queue ---
        queue_box = QGroupBox("Uploaded PDFs (Processed in Exact Displayed Order)")
        queue_lay = QVBoxLayout(queue_box)
        queue_top = QHBoxLayout()

        self.pdf_queue_list = QListWidget()
        self.pdf_queue_list.setMaximumHeight(110)
        self.pdf_queue_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.pdf_queue_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.pdf_queue_list.model().rowsMoved.connect(self._sync_queue_from_widget)
        queue_top.addWidget(self.pdf_queue_list, 1)

        q_btn_col = QVBoxLayout()
        self.btn_pdf_up = QPushButton("Move Up")
        self.btn_pdf_up.setProperty("secondary", True)
        self.btn_pdf_up.clicked.connect(self._move_pdf_up)
        self.btn_pdf_down = QPushButton("Move Down")
        self.btn_pdf_down.setProperty("secondary", True)
        self.btn_pdf_down.clicked.connect(self._move_pdf_down)
        self.btn_pdf_remove = QPushButton("Remove")
        self.btn_pdf_remove.setProperty("secondary", True)
        self.btn_pdf_remove.clicked.connect(self._remove_selected_pdf)
        self.btn_pdf_clear = QPushButton("Clear All")
        self.btn_pdf_clear.setProperty("secondary", True)
        self.btn_pdf_clear.clicked.connect(self._clear_pdf_queue)
        self.btn_process_pdfs = QPushButton("Process PDF(s)")
        self.btn_process_pdfs.clicked.connect(lambda: self._process_pdf_queue(send_after=False))
        for b in (
            self.btn_pdf_up,
            self.btn_pdf_down,
            self.btn_pdf_remove,
            self.btn_pdf_clear,
            self.btn_process_pdfs,
        ):
            q_btn_col.addWidget(b)
        q_btn_col.addStretch(1)
        queue_top.addLayout(q_btn_col)
        queue_lay.addLayout(queue_top)

        self.queue_summary_label = QLabel("No PDFs queued. Use 'Add PDF(s) / Document...' to select one or more PDFs.")
        queue_lay.addWidget(self.queue_summary_label)
        self.root_layout.addWidget(queue_box)

        # --- Main Splitter: Extracted Text / OCR Review (Left) + Diagram Management (Right) ---
        split = QSplitter(Qt.Orientation.Horizontal)

        edit_box = QGroupBox("Extracted Text & OCR Review (Editable Before Proceeding)")
        edit_lay = QVBoxLayout(edit_box)

        edit_lay.addWidget(QLabel("Page Status (click a page to jump to its text — page breaks use form-feed):"))
        self.page_status_list = QListWidget()
        self.page_status_list.setMaximumHeight(115)
        self.page_status_list.currentRowChanged.connect(self._on_page_status_selected)
        edit_lay.addWidget(self.page_status_list)

        self.page_detail_label = QLabel("")
        self.page_detail_label.setWordWrap(True)
        edit_lay.addWidget(self.page_detail_label)

        self.preview_edit = QPlainTextEdit()
        edit_lay.addWidget(self.preview_edit, 1)
        split.addWidget(edit_box)

        # Right: Diagram Management (unchanged controls)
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
        split.setSizes([580, 500])
        self.root_layout.addWidget(split, 1)

        self._pdf_queue: list[_QueuedPDF] = []
        self._processed_queue_paths: list[str] = []
        self._last_doc: ExtractedDocument | None = None
        self._diagrams: list[DetectedDiagram] = []
        self._cancel_event: threading.Event | None = None
        self._refresh_queue_controls()

    def on_activated(self) -> None:
        self._refresh_ocr_status()
        if self.container.active_state.detected_diagrams and not self._diagrams:
            self._diagrams = self.container.active_state.detected_diagrams
            self._refresh_diagram_list()
        if self.container.active_state.extracted_document is not None and self._last_doc is None:
            self._last_doc = self.container.active_state.extracted_document
            self._refresh_page_status_list()

    def _refresh_ocr_status(self) -> None:
        hw_st = check_handwriting_ocr_status(
            self.container.config.handwriting_ocr_model,
            cache_dir=self.container.config.handwriting_ocr_cache_dir,
        )
        tess_ok = is_tesseract_available(self.container.config.tesseract_cmd)
        any_ocr = is_any_ocr_available(self.container.config.tesseract_cmd)
        aux = (
            " | Aux diagram OCR: Tesseract + Windows OCR"
            if tess_ok
            else (" | Aux diagram OCR: Windows OCR" if any_ocr else "")
        )
        self.ocr_status_label.setText(f"Handwriting OCR: {hw_st.message}{aux}")
        self.setup_ocr_btn.setEnabled(hw_st.dependencies_installed)
        self.setup_ocr_btn.setText("Verify Offline OCR Cache" if hw_st.ready_offline else "Setup / Cache OCR Model")

    # ------------------------------------------------------------------ Progress & cancellation helper

    def _set_progress_visible(self, visible: bool, message: str = "", pct: int = 0) -> None:
        for w in (self.progress_bar, self.progress_label, self.cancel_btn):
            w.setVisible(visible)
        self.progress_bar.setValue(max(0, min(100, int(pct))))
        self.progress_label.setText(message)
        self.browse_btn.setEnabled(not visible)
        self.setup_ocr_btn.setEnabled(not visible)
        self.btn_process_pdfs.setEnabled((not visible) and bool(self._pdf_queue))
        self.send_btn.setEnabled((not visible) and (self._last_doc is not None or bool(self._pdf_queue)))

    def _cancel_active_task(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self.progress_label.setText("Cancelling after current step...")
            self.cancel_btn.setEnabled(False)

    def _run_cancellable_task(
        self,
        fn,
        *,
        busy_message: str,
        on_success,
        on_cancelled=None,
    ) -> None:
        cancel_ev = threading.Event()
        self._cancel_event = cancel_ev
        self.cancel_btn.setEnabled(True)
        self._set_progress_visible(True, busy_message, 0)
        self.busy_changed.emit(True, busy_message)

        worker_ref: dict[str, BackgroundWorker] = {}

        def _invoke():
            worker = worker_ref["w"]
            return fn(worker.signals.progress.emit, cancel_ev)

        worker = BackgroundWorker(_invoke)
        worker_ref["w"] = worker
        self._active_workers.append(worker)

        def _on_progress(pct: int, msg: str) -> None:
            self.progress_bar.setValue(max(0, min(100, int(pct))))
            self.progress_label.setText(msg)

        def _on_result(res) -> None:
            on_success(res)

        def _on_error(err: str) -> None:
            if "OCRCancelledError" in err or "cancelled by user" in err.lower():
                self.status_message.emit("Operation cancelled by user.")
                if on_cancelled:
                    on_cancelled()
                return
            QMessageBox.critical(self, "Import / OCR Failed", err)

        def _on_finished() -> None:
            if worker in self._active_workers:
                self._active_workers.remove(worker)
            self._cancel_event = None
            self._set_progress_visible(False)
            self._refresh_queue_controls()
            self.busy_changed.emit(False, "Ready")

        worker.signals.progress.connect(_on_progress)
        worker.signals.result.connect(_on_result)
        worker.signals.error.connect(_on_error)
        worker.signals.finished.connect(_on_finished)
        QThreadPool.globalInstance().start(worker)

    def _setup_ocr_model(self) -> None:
        def _work(progress_cb, cancel_ev):
            rec = TrOCRHandwritingRecognizer(
                self.container.config.handwriting_ocr_model,
                cache_dir=self.container.config.handwriting_ocr_cache_dir,
                allow_download=True,
            )
            return rec.download_model(progress_callback=progress_cb, cancel_event=cancel_ev)

        def _done(st) -> None:
            self._refresh_ocr_status()
            self.status_message.emit(st.message)
            QMessageBox.information(self, "Handwriting OCR Model Ready", st.message)

        self._run_cancellable_task(
            _work,
            busy_message="Preparing TrOCR handwriting recognition model...",
            on_success=_done,
        )

    # ------------------------------------------------------------------ Multi-PDF Queue Management

    def add_pdf_files(self, paths: list[str | Path]) -> int:
        """Validate and append one or more PDF files to the ordered queue; returns count added."""
        added = 0
        errors: list[str] = []
        existing = {str(item.path.resolve()) for item in self._pdf_queue}
        for raw_p in paths:
            p = Path(raw_p)
            if p.suffix.lower() != ".pdf":
                errors.append(f"{p.name}: not a PDF file.")
                continue
            try:
                resolved = p.resolve()
                if str(resolved) in existing:
                    continue
                pg_cnt = inspect_pdf_page_count(
                    resolved,
                    max_upload_bytes=self.container.config.max_upload_bytes,
                )
                self._pdf_queue.append(_QueuedPDF(path=resolved, page_count=pg_cnt))
                existing.add(str(resolved))
                added += 1
            except Exception as exc:
                errors.append(f"{p.name}: {exc}")

        self._render_pdf_queue()
        if errors:
            QMessageBox.warning(
                self,
                "Some PDFs Could Not Be Added",
                "\n".join(errors),
            )
        return added

    def _render_pdf_queue(self, select_row: int | None = None) -> None:
        self.pdf_queue_list.clear()
        for idx, item in enumerate(self._pdf_queue, start=1):
            label = f"{idx}. {item.path.name} — {item.page_count} page{'s' if item.page_count != 1 else ''}"
            li = QListWidgetItem(label)
            li.setToolTip(str(item.path))
            li.setData(Qt.ItemDataRole.UserRole, (str(item.path), item.page_count))
            self.pdf_queue_list.addItem(li)
        if select_row is not None and 0 <= select_row < len(self._pdf_queue):
            self.pdf_queue_list.setCurrentRow(select_row)
        self._refresh_queue_controls()

    def _sync_queue_from_widget(self, *_args) -> None:
        reordered: list[_QueuedPDF] = []
        for i in range(self.pdf_queue_list.count()):
            data = self.pdf_queue_list.item(i).data(Qt.ItemDataRole.UserRole)
            if isinstance(data, tuple) and len(data) == 2:
                reordered.append(_QueuedPDF(path=Path(data[0]), page_count=int(data[1])))
        if len(reordered) == len(self._pdf_queue):
            self._pdf_queue = reordered
        self._render_pdf_queue()

    def _refresh_queue_controls(self) -> None:
        count = len(self._pdf_queue)
        total_pages = sum(it.page_count for it in self._pdf_queue)
        if count > 0:
            self.queue_summary_label.setText(
                f"Queued: {count} PDF file{'s' if count != 1 else ''} — {total_pages} total page{'s' if total_pages != 1 else ''}"
            )
        else:
            self.queue_summary_label.setText(
                "No PDFs queued. Use 'Add PDF(s) / Document...' to select one or more PDFs."
            )
        busy = self._cancel_event is not None
        self.btn_pdf_up.setEnabled((not busy) and count > 1)
        self.btn_pdf_down.setEnabled((not busy) and count > 1)
        self.btn_pdf_remove.setEnabled((not busy) and count > 0)
        self.btn_pdf_clear.setEnabled((not busy) and count > 0)
        self.btn_process_pdfs.setEnabled((not busy) and count > 0)
        self.send_btn.setEnabled((not busy) and (self._last_doc is not None or count > 0))

    def _move_pdf_up(self) -> None:
        row = self.pdf_queue_list.currentRow()
        if row <= 0 or row >= len(self._pdf_queue):
            return
        self._pdf_queue[row - 1], self._pdf_queue[row] = self._pdf_queue[row], self._pdf_queue[row - 1]
        self._render_pdf_queue(select_row=row - 1)

    def _move_pdf_down(self) -> None:
        row = self.pdf_queue_list.currentRow()
        if row < 0 or row >= len(self._pdf_queue) - 1:
            return
        self._pdf_queue[row + 1], self._pdf_queue[row] = self._pdf_queue[row], self._pdf_queue[row + 1]
        self._render_pdf_queue(select_row=row + 1)

    def _remove_selected_pdf(self) -> None:
        row = self.pdf_queue_list.currentRow()
        if 0 <= row < len(self._pdf_queue):
            self._pdf_queue.pop(row)
            next_row = min(row, len(self._pdf_queue) - 1) if self._pdf_queue else None
            self._render_pdf_queue(select_row=next_row)

    def _clear_pdf_queue(self) -> None:
        self._pdf_queue.clear()
        self._processed_queue_paths.clear()
        self._render_pdf_queue()

    def _queue_matches_processed(self) -> bool:
        if not self._pdf_queue:
            return True
        return [str(q.path) for q in self._pdf_queue] == self._processed_queue_paths and self._last_doc is not None

    # ------------------------------------------------------------------ Document Browse & Processing

    def _browse_document(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Import PDF(s) or Document",
            str(self.container.config.workspace_root),
            "Documents (*.pdf *.txt *.docx *.jpg *.jpeg *.png *.tiff *.tif);;PDF Files (*.pdf)",
        )
        if not paths:
            return

        exts = {Path(p).suffix.lower() for p in paths}
        if exts == {".pdf"}:
            added = self.add_pdf_files(paths)
            if added > 0:
                self.status_message.emit(
                    f"Added {added} PDF(s) to queue ({sum(q.page_count for q in self._pdf_queue)} total pages). "
                    "Reorder if needed, then click 'Process PDF(s)'."
                )
            return

        if len(paths) > 1:
            QMessageBox.warning(
                self,
                "Mixed File Selection",
                "Multi-file import supports selecting multiple PDF files together. "
                "Please select either multiple PDFs or a single TXT/DOCX/image file.",
            )
            return

        # Single non-PDF document (TXT/DOCX/image)
        path_str = paths[0]
        self._pdf_queue.clear()
        self._processed_queue_paths.clear()
        self._render_pdf_queue()

        def _work(progress_cb, cancel_ev):
            return self.container.document_extractor.extract(
                path_str,
                progress_callback=progress_cb,
                cancel_event=cancel_ev,
            )

        self._run_cancellable_task(
            _work,
            busy_message="Extracting document text and running OCR if needed...",
            on_success=self._apply_extracted_document,
        )

    def _process_pdf_queue(self, *, send_after: bool = False) -> None:
        if not self._pdf_queue:
            QMessageBox.warning(self, "No PDFs Queued", "Add one or more PDF files first.")
            return
        ordered_paths = [q.path for q in self._pdf_queue]
        ordered_strs = [str(p) for p in ordered_paths]

        def _work(progress_cb, cancel_ev):
            return self.container.document_extractor.extract_multiple_pdfs(
                ordered_paths,
                progress_callback=progress_cb,
                cancel_event=cancel_ev,
            )

        def _done(doc: ExtractedDocument) -> None:
            self._processed_queue_paths = list(ordered_strs)
            self._apply_extracted_document(doc)
            if send_after:
                self._finalize_send_to_editor()

        self._run_cancellable_task(
            _work,
            busy_message=f"Processing {len(ordered_paths)} PDF(s) in order...",
            on_success=_done,
        )

    def _apply_extracted_document(self, doc: ExtractedDocument) -> None:
        self._last_doc = doc
        self._diagrams = doc.all_diagrams()
        self.container.active_state.extracted_document = doc
        self.container.active_state.detected_diagrams = self._diagrams
        self.preview_edit.setPlainText(doc.full_text)
        self.send_btn.setEnabled(True)
        self.manual_diag_btn.setEnabled(doc.source_type == "pdf")

        warn_str = "\n".join(f"⚠ {w}" for w in doc.warnings[:8]) if doc.warnings else "No extraction warnings."
        tbl_cnt = len(doc.all_tables())
        ocr_cnt = len(doc.ocr_pages())
        dig_cnt = len(doc.digital_pages())
        rev_cnt = len(doc.pages_requiring_review())
        fail_cnt = len(doc.failed_ocr_pages())
        src_info = (
            f"Files: {len(doc.source_files)} | " if doc.source_files else ""
        )
        self.doc_meta_label.setText(
            f"Title: {doc.title} | {src_info}Pages: {len(doc.pages)} "
            f"(Digital: {dig_cnt}, Handwriting OCR: {ocr_cnt}, Needs Review: {rev_cnt}, OCR Failed: {fail_cnt}) | "
            f"Tables: {tbl_cnt} | Diagrams: {len(self._diagrams)} | Characters: {doc.char_count}\n{warn_str}"
        )
        self._refresh_page_status_list()
        self._refresh_diagram_list()
        self._refresh_ocr_status()
        self.status_message.emit(
            f"Imported '{doc.title}' ({len(doc.pages)} page(s), {doc.char_count} chars, "
            f"{tbl_cnt} table(s), {len(self._diagrams)} diagram(s), {fail_cnt} failed OCR page(s))."
        )

    # ------------------------------------------------------------------ OCR Review Panel

    def _refresh_page_status_list(self) -> None:
        self.page_status_list.clear()
        self.page_detail_label.setText("")
        if self._last_doc is None:
            return
        for pg in self._last_doc.pages:
            src_tag = (
                f"{pg.source_filename} p.{pg.source_page_number}"
                if pg.source_filename and pg.source_page_number
                else f"Page {pg.page_number}"
            )
            if pg.ocr_status == "failed" or pg.extraction_method == "ocr_failed":
                badge, color = "OCR FAILED", QColor("#B91C1C")
                detail = pg.ocr_error or "Unknown OCR error"
            elif pg.requires_manual_review or pg.ocr_status == "needs_review":
                badge, color = "NEEDS REVIEW", QColor("#B45309")
                conf_txt = f" ({pg.ocr_confidence:.0%})" if pg.ocr_confidence is not None else ""
                method_lbl = "Mixed OCR" if pg.extraction_method == "mixed" else "Handwriting OCR"
                detail = f"{method_lbl}{conf_txt} — inspect manually"
            elif pg.extraction_method == "handwriting_ocr":
                badge, color = "HANDWRITING OCR", QColor("#1D4ED8")
                conf_txt = f" ({pg.ocr_confidence:.0%})" if pg.ocr_confidence is not None else ""
                detail = f"Recognized {pg.ocr_line_count} line(s){conf_txt}"
            elif pg.extraction_method == "empty":
                badge, color = "EMPTY", QColor("#6B7280")
                detail = "Blank page (no ink or text detected)"
            else:
                badge, color = "DIGITAL", QColor("#15803D")
                detail = "Embedded digital text"

            item = QListWidgetItem(f"P{pg.page_number} [{badge}] ({src_tag}) — {detail}")
            item.setForeground(color)
            item.setData(Qt.ItemDataRole.UserRole, pg.page_number)
            self.page_status_list.addItem(item)

    def _on_page_status_selected(self, row: int) -> None:
        if self._last_doc is None or not (0 <= row < len(self._last_doc.pages)):
            return
        pg: DocumentPage = self._last_doc.pages[row]
        parts = [f"Combined Page {pg.page_number}"]
        if pg.source_filename:
            parts.append(f"Source: {pg.source_filename} (page {pg.source_page_number})")
        parts.append(f"Method: {pg.extraction_method}")
        if pg.ocr_confidence is not None:
            parts.append(f"Confidence: {pg.ocr_confidence:.0%}")
        if pg.ocr_error:
            parts.append(f"Error: {pg.ocr_error}")
        self.page_detail_label.setText(" | ".join(parts))

        # Jump editor cursor to the matching form-feed page segment
        full = self.preview_edit.toPlainText()
        pos = 0
        for _ in range(row):
            next_ff = full.find("\f", pos)
            if next_ff < 0:
                break
            pos = next_ff + 1
        cursor = self.preview_edit.textCursor()
        cursor.setPosition(min(pos, len(full)))
        cursor.movePosition(QTextCursor.MoveOperation.StartOfLine)
        self.preview_edit.setTextCursor(cursor)
        self.preview_edit.ensureCursorVisible()

    # ------------------------------------------------------------------ Diagram Management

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
        if self._last_doc is None or not self._last_doc.pages:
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
        pg_obj = self._last_doc.pages[pg_num - 1]
        pdf_path = pg_obj.source_path or self._last_doc.source_path
        local_pg_num = pg_obj.source_page_number or pg_num
        if not pdf_path:
            return

        def _work():
            diag = self.container.diagram_detector.detect_manual_region(pdf_path, local_pg_num, bbox)
            diag.page_number = pg_num
            diag.id = f"manual_p{pg_num}_{len(self._diagrams) + 1}"
            return diag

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
        if self._pdf_queue and not self._queue_matches_processed():
            self._process_pdf_queue(send_after=True)
            return
        self._finalize_send_to_editor()

    def _finalize_send_to_editor(self) -> None:
        reviewed = self.preview_edit.toPlainText()
        if not reviewed.strip() and not self._diagrams:
            QMessageBox.warning(self, "Empty Document", "Extracted text and diagram list are both empty.")
            return

        # Sync user-edited OCR text back to ExtractedDocument pages when form-feed boundaries match
        if self._last_doc is not None and self._last_doc.pages:
            segments = reviewed.split("\f")
            if len(segments) == len(self._last_doc.pages):
                for pg, seg in zip(self._last_doc.pages, segments):
                    pg.text = seg.strip("\n")
                    paras = [p.strip() for p in pg.text.split("\n\n") if p.strip()]
                    pg.paragraphs = paras if paras else ([pg.text.strip()] if pg.text.strip() else [])
                self._last_doc.full_text = reviewed
                self._last_doc.paragraphs = [p for pg in self._last_doc.pages for p in pg.paragraphs]
                self._last_doc.char_count = len(reviewed)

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
