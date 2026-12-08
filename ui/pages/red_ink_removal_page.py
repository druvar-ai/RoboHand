"""Page 4: Red Ink Removal — automatic detection and interactive manual correction."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.handwriting.preprocessing import load_image_bgr
from core.handwriting.red_ink_removal import RedInkConfig, RedInkEditorSession
from core.security import atomic_write_bytes, sanitize_filename
from ui.pages.base_page import BasePage
from ui.widgets.red_ink_editor_widget import EditorTool, RedInkEditorCanvas


class RedInkRemovalPage(BasePage):
    page_key = "red_ink"
    page_title = "Red Ink Removal"
    page_subtitle = (
        "Detect & remove red ticks, crosses, signatures, and annotations while protecting "
        "original black/blue handwriting; manually refine uncertain overlaps"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        load_btn = QPushButton("Load Sample Image")
        load_btn.clicked.connect(self._browse_image)
        self.save_btn = QPushButton("Save Cleaned Image")
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._save_cleaned_image)
        self.use_btn = QPushButton("Use Cleaned in Sample Analysis →")
        self.use_btn.setEnabled(False)
        self.use_btn.clicked.connect(self._send_to_analysis)
        self.header_actions.addWidget(load_btn)
        self.header_actions.addWidget(self.save_btn)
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
        zoom_bar.addWidget(z_in)
        zoom_bar.addWidget(z_out)
        zoom_bar.addWidget(z_fit)
        right_col.addLayout(zoom_bar)

        self.canvas = RedInkEditorCanvas()
        self.canvas.session_changed.connect(self._on_canvas_edited)
        right_col.addWidget(self.canvas, 1)
        body.addLayout(right_col, 4)

        self.root_layout.addLayout(body, 1)

        self._raw_bgr: np.ndarray | None = None
        self._source_path: Path | None = None
        self._session: RedInkEditorSession | None = None

    def _select_tool(self, mode: EditorTool) -> None:
        self.canvas.set_tool(mode)
        self.tool_status.setText(f"Active Tool: {mode}")

    def _browse_image(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Select Handwriting Image for Red Ink Removal",
            str(self.container.config.workspace_root),
            "Images (*.png *.jpg *.jpeg *.bmp *.tiff *.tif)",
        )
        if not path_str:
            return
        try:
            path = Path(path_str)
            bgr = load_image_bgr(
                path,
                max_bytes=self.container.config.max_upload_bytes,
                max_pixels=self.container.config.max_image_pixels,
            )
            self._source_path = path
            self._raw_bgr = bgr
            self.container.active_state.source_sample_path = str(path)
            # Show raw preview immediately via temporary session
            from core.handwriting.red_ink_removal import RedInkRemovalResult

            empty = np.zeros(bgr.shape[:2], dtype=np.uint8)
            preview_res = RedInkRemovalResult(
                original_bgr=bgr,
                cleaned_bgr=bgr.copy(),
                red_mask=empty,
                removal_mask=empty,
                protected_ink_mask=empty,
                uncertain_overlap_mask=empty,
            )
            self._session = RedInkEditorSession(preview_res)
            self.canvas.set_session(self._session)
            self.report_text.setPlainText(
                f"Loaded: {path.name} ({bgr.shape[1]}x{bgr.shape[0]} px)\n"
                "Click 'Run Auto Red Ink Removal' to detect and remove red markings."
            )
            self.save_btn.setEnabled(True)
            self.use_btn.setEnabled(True)
        except Exception as exc:
            QMessageBox.critical(self, "Load Failed", str(exc))

    def _run_auto_removal(self) -> None:
        if self._raw_bgr is None:
            QMessageBox.warning(self, "No Image", "Load an image first.")
            return

        cfg = RedInkConfig(
            hue_low_max=self.hue_low.value(),
            hue_high_min=self.hue_high.value(),
            min_saturation=self.min_sat.value(),
            enable_faded_red_detection=self.cb_faded.isChecked(),
            protect_black_blue_ink=self.cb_protect.isChecked(),
            remove_red_ruled_lines=self.cb_lines.isChecked(),
        )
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
        default_name = (
            f"{self._source_path.stem}_cleaned.png" if self._source_path else "cleaned_sample.png"
        )
        out_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save Cleaned Handwriting Sample",
            str(self.container.config.handwriting_profiles_dir / default_name),
            "PNG Image (*.png)",
        )
        if not out_str:
            return
        saved = self._persist_cleaned_to_disk(Path(out_str))
        self.container.active_state.cleaned_sample_path = str(saved)
        self.status_message.emit(f"Saved cleaned sample to {saved.name}")

    def _send_to_analysis(self) -> None:
        if self._session is None:
            return
        stem = sanitize_filename(self._source_path.stem if self._source_path else "sample")
        target = self.container.config.handwriting_profiles_dir / f"{stem}_cleaned.png"
        saved = self._persist_cleaned_to_disk(target)
        self.container.active_state.cleaned_sample_path = str(saved)
        self.navigate_requested.emit("sample_analysis")
