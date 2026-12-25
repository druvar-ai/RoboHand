"""Page 4: Red Ink Removal — automatic detection and interactive manual correction."""

from __future__ import annotations

import threading
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSlider,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.handwriting.preprocessing import load_image_bgr
from core.handwriting.red_ink_removal import (
    RedInkConfig,
    RedInkEditorSession,
    RedInkRemovalResult,
    export_pages_to_jpegs,
    export_pages_to_pdf,
    render_pdf_pages_for_red_ink,
)
from core.security import atomic_write_bytes, sanitize_filename
from ui.pages.base_page import BasePage
from ui.widgets.red_ink_editor_widget import EditorTool, RedInkEditorCanvas
from ui.workers import BackgroundWorker


class RedInkRemovalPage(BasePage):
    page_key = "red_ink"
    page_title = "Red Ink Removal"
    page_subtitle = (
        "Detect & remove red ticks, crosses, signatures, and annotations while protecting "
        "original black/blue handwriting; manually refine uncertain overlaps"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        self.load_btn = QPushButton("Load Image / PDF...")
        self.load_btn.clicked.connect(self._browse_image)
        self.save_btn = QPushButton("Save Cleaned Output...")
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._save_cleaned_image)
        self.save_jpgs_btn = QPushButton("Export Pages as JPGs...")
        self.save_jpgs_btn.setProperty("secondary", True)
        self.save_jpgs_btn.setVisible(False)
        self.save_jpgs_btn.setEnabled(False)
        self.save_jpgs_btn.clicked.connect(self._export_pdf_pages_as_jpegs)
        self.use_btn = QPushButton("Use Cleaned in Sample Analysis →")
        self.use_btn.setEnabled(False)
        self.use_btn.clicked.connect(self._send_to_analysis)
        self.header_actions.addWidget(self.load_btn)
        self.header_actions.addWidget(self.save_btn)
        self.header_actions.addWidget(self.save_jpgs_btn)
        self.header_actions.addWidget(self.use_btn)

        body = QHBoxLayout()

        # Left control column
        left_col = QVBoxLayout()

        hsv_box = QGroupBox("HSV & Chroma Detection Parameters")
        form = QFormLayout(hsv_box)
        self.hue_low = QSpinBox()
        self.hue_low.setRange(0, 45)
        self.hue_low.setValue(14)
        self.hue_high = QSpinBox()
        self.hue_high.setRange(130, 179)
        self.hue_high.setValue(162)
        self.min_sat = QSpinBox()
        self.min_sat.setRange(10, 255)
        self.min_sat.setValue(48)
        self.cb_faded = QCheckBox("Detect Faded Red (Lab a* + Chroma)")
        self.cb_faded.setChecked(True)
        self.cb_protect = QCheckBox("Protect Black & Blue Handwriting")
        self.cb_protect.setChecked(True)
        self.cb_lines = QCheckBox("Remove Red Ruled Lines")
        self.cb_lines.setChecked(True)

        form.addRow("Hue Low Max (0..45):", self.hue_low)
        form.addRow("Hue High Min (130..179):", self.hue_high)
        form.addRow("Min Saturation:", self.min_sat)
        form.addRow(self.cb_faded)
        form.addRow(self.cb_protect)
        form.addRow(self.cb_lines)

        self.detect_btn = QPushButton("Run Auto Red Ink Removal")
        self.detect_btn.clicked.connect(self._run_auto_removal)
        left_col.addWidget(hsv_box)
        left_col.addWidget(self.detect_btn)

        # Interactive editing tools
        tools_box = QGroupBox("Interactive Correction Tools")
        tools_lay = QVBoxLayout(tools_box)

        tool_row1 = QHBoxLayout()
        for label, mode in (
            ("Pan", "pan"),
            ("Brush Erase Red", "brush_erase"),
            ("Eraser / Restore Orig", "brush_restore"),
        ):
            btn = QPushButton(label)
            btn.setProperty("secondary", True)
            btn.clicked.connect(lambda _=False, m=mode: self._select_tool(m))
            tool_row1.addWidget(btn)
        tools_lay.addLayout(tool_row1)

        tool_row2 = QHBoxLayout()
        for label, mode in (
            ("Region Erase", "rect_erase"),
            ("Region Restore", "rect_restore"),
        ):
            btn = QPushButton(label)
            btn.setProperty("secondary", True)
            btn.clicked.connect(lambda _=False, m=mode: self._select_tool(m))
            tool_row2.addWidget(btn)
        tools_lay.addLayout(tool_row2)

        brush_row = QHBoxLayout()
        brush_row.addWidget(QLabel("Brush Size:"))
        self.brush_slider = QSlider(Qt.Orientation.Horizontal)
        self.brush_slider.setRange(3, 60)
        self.brush_slider.setValue(12)
        self.brush_slider.valueChanged.connect(lambda v: self.canvas.set_brush_radius(v))
        brush_row.addWidget(self.brush_slider)
        tools_lay.addLayout(brush_row)

        action_row = QHBoxLayout()
        self.undo_btn = QPushButton("Undo")
        self.undo_btn.setProperty("secondary", True)
        self.undo_btn.clicked.connect(self._undo)
        self.reset_btn = QPushButton("Reset Auto")
        self.reset_btn.setProperty("secondary", True)
        self.reset_btn.clicked.connect(self._reset_auto)
        action_row.addWidget(self.undo_btn)
        action_row.addWidget(self.reset_btn)
        tools_lay.addLayout(action_row)

        self.cb_before = QCheckBox("Show BEFORE (Original Image)")
        self.cb_before.toggled.connect(lambda v: self.canvas.set_show_before(v))
        self.cb_uncertain = QCheckBox("Highlight Flagged Overlap Regions")
        self.cb_uncertain.setChecked(True)
        self.cb_uncertain.toggled.connect(lambda v: self.canvas.set_show_uncertain(v))
        tools_lay.addWidget(self.cb_before)
        tools_lay.addWidget(self.cb_uncertain)

        left_col.addWidget(tools_box)

        report_box = QGroupBox("Detection Report")
        rep_lay = QVBoxLayout(report_box)
        self.report_text = QTextEdit()
        self.report_text.setReadOnly(True)
        rep_lay.addWidget(self.report_text)
        left_col.addWidget(report_box, 1)

        body.addLayout(left_col, 2)

        # Right interactive canvas
        right_col = QVBoxLayout()
        zoom_bar = QHBoxLayout()
        self.tool_status = QLabel("Active Tool: Pan")
        self.prev_page_btn = QPushButton("◀ Prev Page")
        self.prev_page_btn.setProperty("secondary", True)
        self.prev_page_btn.clicked.connect(lambda: self._switch_page(self._current_page_idx - 1))
        self.page_spin = QSpinBox()
        self.page_spin.setRange(1, 1)
        self.page_spin.setPrefix("Page ")
        self.page_spin.valueChanged.connect(lambda v: self._switch_page(v - 1))
        self.page_total_lbl = QLabel("/ 1")
        self.next_page_btn = QPushButton("Next Page ▶")
        self.next_page_btn.setProperty("secondary", True)
        self.next_page_btn.clicked.connect(lambda: self._switch_page(self._current_page_idx + 1))
        for w in (self.prev_page_btn, self.page_spin, self.page_total_lbl, self.next_page_btn):
            w.setVisible(False)
        z_in = QPushButton("Zoom +")
        z_in.setProperty("secondary", True)
        z_in.clicked.connect(lambda: self.canvas.zoom_in())
        z_out = QPushButton("Zoom -")
        z_out.setProperty("secondary", True)
        z_out.clicked.connect(lambda: self.canvas.zoom_out())
        z_fit = QPushButton("Fit")
        z_fit.setProperty("secondary", True)
        z_fit.clicked.connect(lambda: self.canvas.fit_view())
        zoom_bar.addWidget(self.tool_status, 1)
        zoom_bar.addWidget(self.prev_page_btn)
        zoom_bar.addWidget(self.page_spin)
        zoom_bar.addWidget(self.page_total_lbl)
        zoom_bar.addWidget(self.next_page_btn)
        zoom_bar.addWidget(z_in)
        zoom_bar.addWidget(z_out)
        zoom_bar.addWidget(z_fit)
        right_col.addLayout(zoom_bar)

        prog_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_lbl = QLabel("")
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("secondary", True)
        self.cancel_btn.clicked.connect(self._cancel_active_task)
        for w in (self.progress_bar, self.progress_lbl, self.cancel_btn):
            w.setVisible(False)
        prog_row.addWidget(self.progress_bar, 2)
        prog_row.addWidget(self.progress_lbl, 3)
        prog_row.addWidget(self.cancel_btn)
        right_col.addLayout(prog_row)

        self.canvas = RedInkEditorCanvas()
        self.canvas.session_changed.connect(self._on_canvas_edited)
        right_col.addWidget(self.canvas, 1)
        body.addLayout(right_col, 4)

        self.root_layout.addLayout(body, 1)

        self._raw_bgr: np.ndarray | None = None
        self._source_path: Path | None = None
        self._session: RedInkEditorSession | None = None
        self._is_pdf_mode: bool = False
        self._page_dims_pt: list[tuple[float, float]] = []
        self._page_sessions: list[RedInkEditorSession] = []
        self._page_reports: list[str] = []
        self._current_page_idx: int = 0
        self._cancel_event: threading.Event | None = None

    def _select_tool(self, mode: EditorTool) -> None:
        self.canvas.set_tool(mode)
        self.tool_status.setText(f"Active Tool: {mode}")

    def _set_progress_visible(self, visible: bool, msg: str = "", pct: int = 0) -> None:
        for w in (self.progress_bar, self.progress_lbl, self.cancel_btn):
            w.setVisible(visible)
        self.progress_bar.setValue(max(0, min(100, int(pct))))
        self.progress_lbl.setText(msg)
        self.load_btn.setEnabled(not visible)
        self.detect_btn.setEnabled(not visible)
        self.save_btn.setEnabled((not visible) and self._session is not None)
        self.save_jpgs_btn.setEnabled((not visible) and self._is_pdf_mode and bool(self._page_sessions))
        self.use_btn.setEnabled((not visible) and self._session is not None)

    def _cancel_active_task(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self.progress_lbl.setText("Cancelling after current page...")
            self.cancel_btn.setEnabled(False)

    def _run_cancellable_task(self, fn, *, busy_message: str, on_success) -> None:
        cancel_ev = threading.Event()
        self._cancel_event = cancel_ev
        self.cancel_btn.setEnabled(True)
        self._set_progress_visible(True, busy_message, 0)
        self.busy_changed.emit(True, busy_message)

        worker_ref: dict[str, BackgroundWorker] = {}

        def _invoke():
            return fn(worker_ref["w"].signals.progress.emit, cancel_ev)

        worker = BackgroundWorker(_invoke)
        worker_ref["w"] = worker
        self._active_workers.append(worker)

        def _on_progress(pct: int, msg: str) -> None:
            self.progress_bar.setValue(max(0, min(100, int(pct))))
            self.progress_lbl.setText(msg)

        def _on_error(err: str) -> None:
            if "cancelled by user" in err.lower():
                self.status_message.emit("Operation cancelled by user.")
                return
            QMessageBox.critical(self, "Red Ink Removal Failed", err)

        def _on_finished() -> None:
            if worker in self._active_workers:
                self._active_workers.remove(worker)
            self._cancel_event = None
            self._set_progress_visible(False)
            self.busy_changed.emit(False, "Ready")

        worker.signals.progress.connect(_on_progress)
        worker.signals.result.connect(on_success)
        worker.signals.error.connect(_on_error)
        worker.signals.finished.connect(_on_finished)
        QThreadPool.globalInstance().start(worker)

    def _update_page_nav(self) -> None:
        show = self._is_pdf_mode and len(self._page_sessions) > 0
        for w in (self.prev_page_btn, self.page_spin, self.page_total_lbl, self.next_page_btn):
            w.setVisible(show)
        self.save_jpgs_btn.setVisible(show)
        self.save_jpgs_btn.setEnabled(show)
        if not show:
            return
        total = len(self._page_sessions)
        self.page_spin.blockSignals(True)
        self.page_spin.setRange(1, total)
        self.page_spin.setValue(self._current_page_idx + 1)
        self.page_spin.blockSignals(False)
        self.page_total_lbl.setText(f"/ {total}")
        self.prev_page_btn.setEnabled(self._current_page_idx > 0)
        self.next_page_btn.setEnabled(self._current_page_idx < total - 1)

    def _switch_page(self, idx: int) -> None:
        if not self._is_pdf_mode or not (0 <= idx < len(self._page_sessions)):
            return
        self._current_page_idx = idx
        self._session = self._page_sessions[idx]
        self._raw_bgr = self._session.original_bgr
        self.canvas.set_session(self._session)
        self.report_text.setPlainText(self._page_reports[idx] if idx < len(self._page_reports) else "")
        self._update_page_nav()
        self._on_canvas_edited()

    def _make_raw_session(self, bgr: np.ndarray) -> RedInkEditorSession:
        empty = np.zeros(bgr.shape[:2], dtype=np.uint8)
        preview_res = RedInkRemovalResult(
            original_bgr=bgr,
            cleaned_bgr=bgr.copy(),
            red_mask=empty,
            removal_mask=empty,
            protected_ink_mask=empty,
            uncertain_overlap_mask=empty,
        )
        return RedInkEditorSession(preview_res)

    def _browse_image(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Select Image or PDF for Red Ink Removal",
            str(self.container.config.workspace_root),
            "Images & PDFs (*.pdf *.png *.jpg *.jpeg *.bmp *.tiff *.tif);;PDF Documents (*.pdf);;Images (*.png *.jpg *.jpeg *.bmp *.tiff *.tif)",
        )
        if not path_str:
            return
        path = Path(path_str)
        if path.suffix.lower() == ".pdf":
            def _work_pdf(progress_cb, cancel_ev):
                return render_pdf_pages_for_red_ink(
                    path,
                    dpi=250,
                    max_bytes=self.container.config.max_upload_bytes,
                    progress_callback=progress_cb,
                    cancel_event=cancel_ev,
                )

            def _done_pdf(rendered: list[tuple[np.ndarray, float, float]]) -> None:
                self._source_path = path
                self._is_pdf_mode = True
                self._page_dims_pt = [(w, h) for _, w, h in rendered]
                self._page_sessions = [self._make_raw_session(bgr) for bgr, _, _ in rendered]
                self._page_reports = [
                    f"Loaded PDF: {path.name} — Page {i + 1}/{len(rendered)} ({bgr.shape[1]}×{bgr.shape[0]} px)\n"
                    "Click 'Run Auto Red Ink Removal' to process all pages independently."
                    for i, (bgr, _, _) in enumerate(rendered)
                ]
                self._current_page_idx = 0
                self._session = self._page_sessions[0]
                self._raw_bgr = self._session.original_bgr
                self.canvas.set_session(self._session)
                self.report_text.setPlainText(self._page_reports[0])
                self._update_page_nav()
                self.save_btn.setEnabled(True)
                self.use_btn.setEnabled(True)
                self.status_message.emit(f"Loaded PDF '{path.name}' ({len(rendered)} page(s)) for red ink removal.")

            self._run_cancellable_task(
                _work_pdf,
                busy_message=f"Rendering PDF '{path.name}'...",
                on_success=_done_pdf,
            )
            return

        try:
            bgr = load_image_bgr(
                path,
                max_bytes=self.container.config.max_upload_bytes,
                max_pixels=self.container.config.max_image_pixels,
            )
            self._source_path = path
            self._is_pdf_mode = False
            self._page_dims_pt.clear()
            self._page_sessions.clear()
            self._page_reports.clear()
            self._current_page_idx = 0
            self._raw_bgr = bgr
            self.container.active_state.source_sample_path = str(path)
            self._session = self._make_raw_session(bgr)
            self.canvas.set_session(self._session)
            self.report_text.setPlainText(
                f"Loaded: {path.name} ({bgr.shape[1]}×{bgr.shape[0]} px)\n"
                "Click 'Run Auto Red Ink Removal' to detect and remove red markings."
            )
            self._update_page_nav()
            self.save_btn.setEnabled(True)
            self.use_btn.setEnabled(True)
        except Exception as exc:
            QMessageBox.critical(self, "Load Failed", str(exc))

    def _run_auto_removal(self) -> None:
        if self._raw_bgr is None:
            QMessageBox.warning(self, "No Input", "Load an image or PDF first.")
            return

        cfg = RedInkConfig(
            hue_low_max=self.hue_low.value(),
            hue_high_min=self.hue_high.value(),
            min_saturation=self.min_sat.value(),
            enable_faded_red_detection=self.cb_faded.isChecked(),
            protect_black_blue_ink=self.cb_protect.isChecked(),
            remove_red_ruled_lines=self.cb_lines.isChecked(),
        )

        if self._is_pdf_mode and self._page_sessions:
            raw_pages = [s.original_bgr.copy() for s in self._page_sessions]
            total = len(raw_pages)

            def _work_pdf(progress_cb, cancel_ev):
                results = []
                for idx, img in enumerate(raw_pages):
                    if cancel_ev.is_set():
                        raise RuntimeError("Red ink removal cancelled by user.")
                    progress_cb(
                        int(round((idx / max(1, total)) * 100.0)),
                        f"Removing red ink on page {idx + 1}/{total}...",
                    )
                    results.append(self.container.red_ink_remover.detect_and_remove(img, cfg))
                progress_cb(100, f"Completed red ink removal on {total} page(s).")
                return results

            def _done_pdf(results) -> None:
                self._page_sessions = [
                    RedInkEditorSession(res, inpaint_radius=cfg.inpaint_radius_px) for res in results
                ]
                self._page_reports = []
                for idx, res in enumerate(results):
                    cats = ", ".join(f"{k}: {v}" for k, v in sorted(res.summary_by_category.items())) or "None"
                    self._page_reports.append(
                        f"Page {idx + 1}/{len(results)}\n"
                        f"Components detected: {len(res.components)} ({cats})\n"
                        f"Removed red pixels: {res.removed_pixel_count}\n"
                        f"Flagged uncertain overlap regions (orange boxes): {res.flagged_overlap_count}\n\n"
                        "Use Brush Erase / Eraser Restore / Region tools if any overlap needs manual refinement."
                    )
                self.cb_before.setChecked(False)
                self._switch_page(min(self._current_page_idx, len(self._page_sessions) - 1))
                self.save_btn.setEnabled(True)
                self.save_jpgs_btn.setEnabled(True)
                self.use_btn.setEnabled(True)
                self.status_message.emit(f"Red ink removal finished for {len(results)} PDF page(s).")

            self._run_cancellable_task(
                _work_pdf,
                busy_message=f"Removing red ink across {total} PDF page(s)...",
                on_success=_done_pdf,
            )
            return

        img = self._raw_bgr.copy()

        def _work():
            return self.container.red_ink_remover.detect_and_remove(img, cfg)

        def _done(result) -> None:
            self._session = RedInkEditorSession(result, inpaint_radius=cfg.inpaint_radius_px)
            self.canvas.set_session(self._session)
            self.cb_before.setChecked(False)
            self.save_btn.setEnabled(True)
            self.use_btn.setEnabled(True)
            cats = ", ".join(f"{k}: {v}" for k, v in sorted(result.summary_by_category.items())) or "None"
            self.report_text.setPlainText(
                f"Components detected: {len(result.components)} ({cats})\n"
                f"Removed red pixels: {result.removed_pixel_count}\n"
                f"Flagged uncertain overlap regions (orange boxes): {result.flagged_overlap_count}\n\n"
                "Use Brush Erase / Eraser Restore / Region tools if any overlap needs manual refinement."
            )
            self.status_message.emit("Red ink detection and removal finished.")

        self.run_background(_work, busy_message="Detecting and removing red ink...", on_success=_done)

    def _on_canvas_edited(self) -> None:
        self.undo_btn.setEnabled(self._session is not None and self._session.can_undo())

    def _undo(self) -> None:
        if self._session and self._session.undo():
            self.canvas.refresh_display(fit=False)
            self._on_canvas_edited()

    def _reset_auto(self) -> None:
        if self._session:
            self._session.reset_to_auto()
            self.canvas.refresh_display(fit=False)
            self._on_canvas_edited()

    def _persist_cleaned_to_disk(self, target: Path) -> Path:
        assert self._session is not None
        ok, buf = cv2.imencode(".png", self._session.current_bgr)
        if not ok:
            raise RuntimeError("Failed to encode cleaned image to PNG.")
        return atomic_write_bytes(target, buf.tobytes())

    def _save_cleaned_image(self) -> None:
        if self._session is None:
            return
        if self._is_pdf_mode and self._page_sessions:
            default_pdf = (
                f"{self._source_path.stem}_cleaned.pdf" if self._source_path else "cleaned_document.pdf"
            )
            out_str, _ = QFileDialog.getSaveFileName(
                self,
                "Save Cleaned Multi-Page PDF",
                str(self.container.config.projects_dir / default_pdf),
                "PDF Files (*.pdf)",
            )
            if not out_str:
                return
            pages_with_size = [
                (s.current_bgr, dims[0], dims[1])
                for s, dims in zip(self._page_sessions, self._page_dims_pt)
            ]
            saved = export_pages_to_pdf(pages_with_size, Path(out_str))
            self.status_message.emit(
                f"Exported cleaned {len(pages_with_size)}-page PDF to {saved.name}"
            )
            QMessageBox.information(
                self,
                "Cleaned PDF Exported",
                f"Exported {len(pages_with_size)} cleaned page(s) to:\n{saved}",
            )
            return

        default_name = (
            f"{self._source_path.stem}_cleaned.png" if self._source_path else "cleaned_sample.png"
        )
        out_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save Cleaned Handwriting Sample",
            str(self.container.config.handwriting_profiles_dir / default_name),
            "PNG Image (*.png);;JPEG Image (*.jpg *.jpeg)",
        )
        if not out_str:
            return
        dest = Path(out_str)
        if dest.suffix.lower() in {".jpg", ".jpeg"}:
            ok, buf = cv2.imencode(".jpg", self._session.current_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
            if not ok:
                raise RuntimeError("Failed to encode cleaned image to JPEG.")
            saved = atomic_write_bytes(dest, buf.tobytes())
        else:
            saved = self._persist_cleaned_to_disk(dest)
        self.container.active_state.cleaned_sample_path = str(saved)
        self.status_message.emit(f"Saved cleaned sample to {saved.name}")

    def _export_pdf_pages_as_jpegs(self) -> None:
        if not self._is_pdf_mode or not self._page_sessions:
            return
        out_dir = QFileDialog.getExistingDirectory(
            self,
            "Select Folder for Cleaned Page JPGs",
            str(self.container.config.projects_dir),
        )
        if not out_dir:
            return
        stem = self._source_path.stem if self._source_path else "cleaned_document"
        saved_files = export_pages_to_jpegs(
            [s.current_bgr for s in self._page_sessions],
            Path(out_dir),
            stem=stem,
        )
        self.status_message.emit(f"Exported {len(saved_files)} cleaned JPEG page(s) to {out_dir}")
        QMessageBox.information(
            self,
            "Cleaned JPGs Exported",
            f"Exported {len(saved_files)} cleaned JPEG image(s) to:\n{out_dir}",
        )

    def _send_to_analysis(self) -> None:
        if self._session is None:
            return
        stem = sanitize_filename(self._source_path.stem if self._source_path else "sample")
        target = self.container.config.handwriting_profiles_dir / f"{stem}_cleaned.png"
        saved = self._persist_cleaned_to_disk(target)
        self.container.active_state.cleaned_sample_path = str(saved)
        self.navigate_requested.emit("sample_analysis")
