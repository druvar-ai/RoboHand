"""Sequential 8-step UI page for handwritten ruled-notebook document extraction.

Strictly separated, inspectable stages:
1. Upload Document (Stage 1: import & prepare, auto-rotate/deskew, untouched originals)
2. Remove Ruled Lines (Stage 2: color-aware, crossing-stroke preserving, adjustable)
3. Review Cleaned Page (3-panel: Original | Detected Mask | Cleaned)
4. Detect Handwriting Regions (adjustable preprocessing variant, CC layout & tight ink crop)
5. Review Detected Line Crops (region overlay + per-line raw crop & exact model input)
6. Recognize Handwriting (TrOCR on CLEANED crops only, configurable model & beam width)
7. Review & Edit Text (Original | Cleaned | Editable Text + raw model output + debug export)
8. Export Document (TXT, DOCX, PDF — never overwrites source files, never synthesizes G-code)
"""

from __future__ import annotations

import threading
from pathlib import Path

import cv2
import numpy as np
from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSlider,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from PIL import Image

from app.container import ServiceContainer
from core.document.extraction_pipeline import (
    ExtractedPageState,
    export_extracted_document,
    stage1_import_and_prepare,
    stage2_remove_ruled_lines,
    stage3_detect_handwriting_regions,
    stage4_recognize_handwriting,
)
from core.document.handwriting_ocr import (
    DEFAULT_HANDWRITING_OCR_MODEL,
    SUPPORTED_OCR_MODELS,
    DecodingConfig,
    PreprocessVariant,
    SegmentationConfig,
    check_handwriting_ocr_status,
)
from core.document.ocr_eval import create_controlled_debug_dir, save_page_debug_artifacts
from core.document.ruled_line_removal import RuledLineRemovalConfig
from ui.pages.base_page import BasePage
from ui.workers import BackgroundWorker

STEP_LABELS = [
    "1. Upload",
    "2. Remove Lines",
    "3. Review Clean",
    "4. Detect Regions",
    "5. Review Crops",
    "6. Recognize",
    "7. Review Text",
    "8. Export",
]


def _ndarray_to_pixmap(img: np.ndarray | None, max_w: int = 560, max_h: int = 680) -> QPixmap:
    if img is None or img.size == 0:
        return QPixmap()
    if img.ndim == 2:
        h, w = img.shape
        rgb = np.ascontiguousarray(img)
        qimg = QImage(rgb.data, w, h, w, QImage.Format.Format_Grayscale8).copy()
    else:
        rgb = np.ascontiguousarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
        h, w, ch = rgb.shape
        qimg = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
    pix = QPixmap.fromImage(qimg)
    if pix.width() > max_w or pix.height() > max_h:
        pix = pix.scaled(max_w, max_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return pix


def _pil_to_pixmap(img: Image.Image | None, max_w: int = 640, max_h: int = 200) -> QPixmap:
    if img is None:
        return QPixmap()
    arr = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    return _ndarray_to_pixmap(arr, max_w=max_w, max_h=max_h)


class _ImagePanel(QWidget):
    """Compact labeled image preview panel."""

    def __init__(self, title: str, min_h: int = 260, parent=None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(2, 2, 2, 2)
        self.title_lbl = QLabel(title)
        self.title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_lbl.setStyleSheet("font-weight: 600;")
        self.img_lbl = QLabel("No page loaded")
        self.img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_lbl.setMinimumSize(200, min_h)
        self.img_lbl.setStyleSheet("border: 1px solid #555; background: #222; color: #aaa;")
        lay.addWidget(self.title_lbl)
        lay.addWidget(self.img_lbl, 1)

    def set_image(self, img: np.ndarray | None, placeholder: str = "No image") -> None:
        pix = _ndarray_to_pixmap(img)
        if pix.isNull():
            self.img_lbl.clear()
            self.img_lbl.setText(placeholder)
        else:
            self.img_lbl.setPixmap(pix)

    def set_pil(self, img: Image.Image | None, placeholder: str = "No crop") -> None:
        pix = _pil_to_pixmap(img)
        if pix.isNull():
            self.img_lbl.clear()
            self.img_lbl.setText(placeholder)
        else:
            self.img_lbl.setPixmap(pix)


class HandwrittenExtractionPage(BasePage):
    page_key = "handwritten_extractor"
    page_title = "Handwritten Scan Extractor"
    page_subtitle = (
        "Inspectable 8-step pipeline: remove notebook ruling, detect & review line crops, "
        "recognize original handwriting with TrOCR, debug outputs, and export TXT/DOCX/PDF."
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)
        self._source_files: list[str] = []
        self._pages: list[ExtractedPageState] = []
        self._current_page_idx: int = 0
        self._current_step: int = 0
        self._cancel_event: threading.Event | None = None
        self._active_worker: BackgroundWorker | None = None
        self._syncing_editor: bool = False
        self._last_debug_dir: str | None = None
        self._pool = QThreadPool.globalInstance()

        # 8-step navigation bar
        step_bar = QHBoxLayout()
        step_bar.setSpacing(4)
        self._step_buttons: list[QPushButton] = []
        for idx, label in enumerate(STEP_LABELS):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setProperty("secondary", True)
            btn.clicked.connect(lambda _=False, s=idx: self.go_to_step(s))
            self._step_buttons.append(btn)
            step_bar.addWidget(btn)
        self.root_layout.addLayout(step_bar)

        # Stacked stage pages
        self.step_stack = QStackedWidget()
        self.step_stack.addWidget(self._build_step1_upload())
        self.step_stack.addWidget(self._build_step2_remove_lines())
        self.step_stack.addWidget(self._build_step3_review_cleaned())
        self.step_stack.addWidget(self._build_step4_detect_regions())
        self.step_stack.addWidget(self._build_step5_review_crops())
        self.step_stack.addWidget(self._build_step6_recognize())
        self.step_stack.addWidget(self._build_step7_review_text())
        self.step_stack.addWidget(self._build_step8_export())
        self.root_layout.addWidget(self.step_stack, 1)

        # Shared progress bar & cancellation footer
        prog_row = QHBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.stage_status_lbl = QLabel("Ready. Upload one or more scanned PDFs or images to begin.")
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("secondary", True)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_current_job)
        prog_row.addWidget(self.stage_status_lbl, 1)
        prog_row.addWidget(self.progress_bar, 1)
        prog_row.addWidget(self.cancel_btn)
        self.root_layout.addLayout(prog_row)

        self.go_to_step(0)

    # ── Stage UI Builders ─────────────────────────────────────────────

    def _build_step1_upload(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        box = QGroupBox("Step 1 — Upload & Prepare Original Document")
        blay = QVBoxLayout(box)
        desc = QLabel(
            "Select scanned handwritten PDFs or image files. Every page is rendered at high resolution, "
            "auto-rotated and deskewed once, and an untouched copy of every original page is preserved."
        )
        desc.setWordWrap(True)
        blay.addWidget(desc)

        btn_row = QHBoxLayout()
        self.btn_browse = QPushButton("Select PDF(s) / Images...")
        self.btn_browse.clicked.connect(self._browse_files)
        self.btn_remove_file = QPushButton("Remove Selected")
        self.btn_remove_file.setProperty("secondary", True)
        self.btn_remove_file.clicked.connect(self._remove_selected_file)
        self.btn_clear_files = QPushButton("Clear All")
        self.btn_clear_files.setProperty("secondary", True)
        self.btn_clear_files.clicked.connect(self._clear_files)
        btn_row.addWidget(self.btn_browse)
        btn_row.addWidget(self.btn_remove_file)
        btn_row.addWidget(self.btn_clear_files)
        btn_row.addStretch(1)
        blay.addLayout(btn_row)

        self.file_list = QListWidget()
        blay.addWidget(self.file_list, 1)

        opt_row = QHBoxLayout()
        opt_row.addWidget(QLabel("PDF Render DPI:"))
        self.dpi_spin = QSpinBox()
        self.dpi_spin.setRange(150, 400)
        self.dpi_spin.setSingleStep(25)
        self.dpi_spin.setValue(250)
        opt_row.addWidget(self.dpi_spin)
        opt_row.addStretch(1)
        self.btn_run_stage1 = QPushButton("Prepare Document →")
        self.btn_run_stage1.clicked.connect(self._run_stage1)
        opt_row.addWidget(self.btn_run_stage1)
        blay.addLayout(opt_row)
        lay.addWidget(box, 1)
        return w

    def _build_step2_remove_lines(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        box = QGroupBox("Step 2 — Ruled-Line Detection & Removal Settings")
        form = QFormLayout(box)

        sens_row = QHBoxLayout()
        self.sens_slider = QSlider(Qt.Orientation.Horizontal)
        self.sens_slider.setRange(0, 100)
        self.sens_slider.setValue(55)
        self.sens_val_lbl = QLabel("55%")
        self.sens_slider.valueChanged.connect(lambda v: self.sens_val_lbl.setText(f"{v}%"))
        sens_row.addWidget(self.sens_slider, 1)
        sens_row.addWidget(self.sens_val_lbl)
        form.addRow("Detection Sensitivity:", sens_row)

        self.cb_periodicity = QCheckBox("Use periodicity check (protect underlines, arrows, diagrams, math)")
        self.cb_periodicity.setChecked(True)
        self.cb_dotted = QCheckBox("Detect dotted / dashed ruled lines")
        self.cb_dotted.setChecked(True)
        self.cb_curved = QCheckBox("Handle slightly curved notebook lines")
        self.cb_curved.setChecked(True)
        self.cb_preserve_color = QCheckBox("Preserve colored handwriting crossing ruled lines")
        self.cb_preserve_color.setChecked(True)
        form.addRow(self.cb_periodicity)
        form.addRow(self.cb_dotted)
        form.addRow(self.cb_curved)
        form.addRow(self.cb_preserve_color)
        lay.addWidget(box)

        actions = QHBoxLayout()
        btn_back = QPushButton("← Back to Upload")
        btn_back.setProperty("secondary", True)
        btn_back.clicked.connect(lambda: self.go_to_step(0))
        self.btn_undo_stage2 = QPushButton("Undo Last Cleaning (Page)")
        self.btn_undo_stage2.setProperty("secondary", True)
        self.btn_undo_stage2.clicked.connect(self._undo_current_stage2)
        self.btn_reset_stage2 = QPushButton("Reset Current Page")
        self.btn_reset_stage2.setProperty("secondary", True)
        self.btn_reset_stage2.clicked.connect(self._reset_current_stage2)
        self.btn_run_stage2 = QPushButton("Remove Ruled Lines →")
        self.btn_run_stage2.clicked.connect(self._run_stage2)
        actions.addWidget(btn_back)
        actions.addWidget(self.btn_undo_stage2)
        actions.addWidget(self.btn_reset_stage2)
        actions.addStretch(1)
        actions.addWidget(self.btn_run_stage2)
        lay.addLayout(actions)
        lay.addStretch(1)
        return w

    def _build_step3_review_cleaned(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        nav = QHBoxLayout()
        self.s3_prev_btn = QPushButton("← Prev Page")
        self.s3_prev_btn.setProperty("secondary", True)
        self.s3_prev_btn.clicked.connect(lambda: self._change_page(-1))
        self.s3_page_lbl = QLabel("Page 0 / 0")
        self.s3_next_btn = QPushButton("Next Page →")
        self.s3_next_btn.setProperty("secondary", True)
        self.s3_next_btn.clicked.connect(lambda: self._change_page(1))
        self.s3_info_lbl = QLabel("")
        nav.addWidget(self.s3_prev_btn)
        nav.addWidget(self.s3_page_lbl)
        nav.addWidget(self.s3_next_btn)
        nav.addSpacing(16)
        nav.addWidget(self.s3_info_lbl, 1)
        lay.addLayout(nav)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.s3_orig_panel = _ImagePanel("1. Original / Deskewed Page")
        self.s3_mask_panel = _ImagePanel("2. Detected Ruled-Line Mask")
        self.s3_clean_panel = _ImagePanel("3. Cleaned Page")
        splitter.addWidget(self.s3_orig_panel)
        splitter.addWidget(self.s3_mask_panel)
        splitter.addWidget(self.s3_clean_panel)
        lay.addWidget(splitter, 1)

        actions = QHBoxLayout()
        btn_back = QPushButton("← Adjust Ruled-Line Removal")
        btn_back.setProperty("secondary", True)
        btn_back.clicked.connect(lambda: self.go_to_step(1))
        btn_undo = QPushButton("Undo Page")
        btn_undo.setProperty("secondary", True)
        btn_undo.clicked.connect(self._undo_current_stage2)
        btn_reset = QPushButton("Reset Page")
        btn_reset.setProperty("secondary", True)
        btn_reset.clicked.connect(self._reset_current_stage2)
        btn_next = QPushButton("Next: Detect Handwriting Regions →")
        btn_next.clicked.connect(lambda: self.go_to_step(3))
        actions.addWidget(btn_back)
        actions.addWidget(btn_undo)
        actions.addWidget(btn_reset)
        actions.addStretch(1)
        actions.addWidget(btn_next)
        lay.addLayout(actions)
        return w

    def _build_step4_detect_regions(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        box = QGroupBox("Step 4 — Preprocessing & Handwriting-Line Segmentation Settings")
        form = QFormLayout(box)

        self.variant_combo = QComboBox()
        self.variant_combo.addItem("Natural Color (recommended — preserves ink color & thin strokes)", "natural_color")
        self.variant_combo.addItem("Gentle Contrast (mild illumination normalization in RGB)", "gentle_contrast")
        self.variant_combo.addItem("Adaptive Gray (legacy grayscale CLAHE — faint scans only)", "adaptive_gray")
        form.addRow("Preprocessing Variant:", self.variant_combo)

        self.cb_cc_layout = QCheckBox("Use connected-component line clustering (handles slanted/irregular lines)")
        self.cb_cc_layout.setChecked(True)
        self.cb_tight_crop = QCheckBox("Tight ink cropping (prevents TrOCR right-margin hallucinations)")
        self.cb_tight_crop.setChecked(True)
        self.cb_split_tall = QCheckBox("Split merged tall multi-line bands")
        self.cb_split_tall.setChecked(True)
        form.addRow(self.cb_cc_layout)
        form.addRow(self.cb_tight_crop)
        form.addRow(self.cb_split_tall)

        self.pad_x_spin = QSpinBox()
        self.pad_x_spin.setRange(4, 40)
        self.pad_x_spin.setValue(14)
        self.pad_x_spin.setSuffix(" % height")
        form.addRow("Horizontal Crop Padding:", self.pad_x_spin)

        lay.addWidget(box)

        actions = QHBoxLayout()
        btn_back = QPushButton("← Back to Review Cleaned Page")
        btn_back.setProperty("secondary", True)
        btn_back.clicked.connect(lambda: self.go_to_step(2))
        self.btn_run_segment = QPushButton("Detect Handwriting Regions →")
        self.btn_run_segment.clicked.connect(self._run_detect_regions)
        actions.addWidget(btn_back)
        actions.addStretch(1)
        actions.addWidget(self.btn_run_segment)
        lay.addLayout(actions)
        lay.addStretch(1)
        return w

    def _build_step5_review_crops(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        nav = QHBoxLayout()
        self.s5c_prev_btn = QPushButton("← Prev Page")
        self.s5c_prev_btn.setProperty("secondary", True)
        self.s5c_prev_btn.clicked.connect(lambda: self._change_page(-1))
        self.s5c_page_lbl = QLabel("Page 0 / 0")
        self.s5c_next_btn = QPushButton("Next Page →")
        self.s5c_next_btn.setProperty("secondary", True)
        self.s5c_next_btn.clicked.connect(lambda: self._change_page(1))
        self.s5c_info_lbl = QLabel("")
        nav.addWidget(self.s5c_prev_btn)
        nav.addWidget(self.s5c_page_lbl)
        nav.addWidget(self.s5c_next_btn)
        nav.addSpacing(16)
        nav.addWidget(self.s5c_info_lbl, 1)
        lay.addLayout(nav)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.s5c_overlay_panel = _ImagePanel("Detected Text Regions (Reading Order)")

        right_wrap = QWidget()
        rlay = QVBoxLayout(right_wrap)
        rlay.setContentsMargins(2, 2, 2, 2)
        rlay.addWidget(QLabel("Detected Line Crops (click to inspect):"))
        self.s5c_crop_list = QListWidget()
        self.s5c_crop_list.currentRowChanged.connect(self._on_crop_selected)
        rlay.addWidget(self.s5c_crop_list, 1)
        self.s5c_raw_crop_panel = _ImagePanel("Raw Line Crop", min_h=120)
        self.s5c_model_input_panel = _ImagePanel("Exact Image Passed to Model", min_h=120)
        rlay.addWidget(self.s5c_raw_crop_panel)
        rlay.addWidget(self.s5c_model_input_panel)

        splitter.addWidget(self.s5c_overlay_panel)
        splitter.addWidget(right_wrap)
        lay.addWidget(splitter, 1)

        actions = QHBoxLayout()
        btn_back = QPushButton("← Adjust Region Detection")
        btn_back.setProperty("secondary", True)
        btn_back.clicked.connect(lambda: self.go_to_step(3))
        btn_next = QPushButton("Next: Recognize Handwriting →")
        btn_next.clicked.connect(lambda: self.go_to_step(5))
        actions.addWidget(btn_back)
        actions.addStretch(1)
        actions.addWidget(btn_next)
        lay.addLayout(actions)
        return w

    def _build_step6_recognize(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        box = QGroupBox("Step 6 — Handwriting Recognition (TrOCR)")
        blay = QVBoxLayout(box)
        form = QFormLayout()

        self.model_combo = QComboBox()
        for mid, info in SUPPORTED_OCR_MODELS.items():
            self.model_combo.addItem(info["label"], mid)
        self.model_combo.currentIndexChanged.connect(lambda: self._refresh_ocr_status())
        form.addRow("Recognition Model:", self.model_combo)

        self.beams_spin = QSpinBox()
        self.beams_spin.setRange(1, 6)
        self.beams_spin.setValue(1)
        self.beams_spin.setToolTip("1 = fast greedy (matched beams=4 on benchmark), 4 = beam search")
        form.addRow("Decoding Beam Width:", self.beams_spin)
        blay.addLayout(form)

        self.ocr_status_lbl = QLabel("Checking handwriting OCR model status...")
        self.ocr_status_lbl.setWordWrap(True)
        blay.addWidget(self.ocr_status_lbl)

        self.cb_allow_download = QCheckBox("Allow downloading model weights if not cached locally")
        self.cb_allow_download.setChecked(False)
        blay.addWidget(self.cb_allow_download)

        self.cb_save_debug = QCheckBox("Save visual OCR debug artifacts to temporary folder")
        self.cb_save_debug.setChecked(False)
        blay.addWidget(self.cb_save_debug)

        self.s6_ocr_summary = QPlainTextEdit()
        self.s6_ocr_summary.setReadOnly(True)
        self.s6_ocr_summary.setPlaceholderText("Per-page OCR status will appear here after recognition.")
        blay.addWidget(self.s6_ocr_summary, 1)

        actions = QHBoxLayout()
        btn_back = QPushButton("← Review Detected Line Crops")
        btn_back.setProperty("secondary", True)
        btn_back.clicked.connect(lambda: self.go_to_step(4))
        self.btn_run_stage3 = QPushButton("Recognize Handwriting →")
        self.btn_run_stage3.clicked.connect(self._run_recognize)
        actions.addWidget(btn_back)
        actions.addStretch(1)
        actions.addWidget(self.btn_run_stage3)
        blay.addLayout(actions)
        lay.addWidget(box, 1)
        return w

    def _build_step7_review_text(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        nav = QHBoxLayout()
        self.s5_prev_btn = QPushButton("← Prev Page")
        self.s5_prev_btn.setProperty("secondary", True)
        self.s5_prev_btn.clicked.connect(lambda: self._change_page(-1))
        self.s5_page_lbl = QLabel("Page 0 / 0")
        self.s5_next_btn = QPushButton("Next Page →")
        self.s5_next_btn.setProperty("secondary", True)
        self.s5_next_btn.clicked.connect(lambda: self._change_page(1))
        self.s5_badge_lbl = QLabel("[PENDING]")
        self.s5_badge_lbl.setStyleSheet("font-weight: 700;")
        self.btn_dump_debug = QPushButton("Save Debug Folder...")
        self.btn_dump_debug.setProperty("secondary", True)
        self.btn_dump_debug.clicked.connect(self._save_debug_snapshot)
        nav.addWidget(self.s5_prev_btn)
        nav.addWidget(self.s5_page_lbl)
        nav.addWidget(self.s5_next_btn)
        nav.addSpacing(16)
        nav.addWidget(self.s5_badge_lbl, 1)
        nav.addWidget(self.btn_dump_debug)
        lay.addLayout(nav)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.s5_orig_panel = _ImagePanel("Original Scan")
        self.s5_clean_panel = _ImagePanel("Cleaned Page")

        right_wrap = QWidget()
        rlay = QVBoxLayout(right_wrap)
        rlay.setContentsMargins(2, 2, 2, 2)
        rlay.addWidget(QLabel("Editable Recognized Original Text:"))
        self.s5_text_edit = QPlainTextEdit()
        self.s5_text_edit.setPlaceholderText("Recognized text for the current page appears here...")
        self.s5_text_edit.textChanged.connect(self._on_text_edited)
        rlay.addWidget(self.s5_text_edit, 3)
        rlay.addWidget(QLabel("Raw Model Output & Review Notes (no silent autocorrect):"))
        self.s5_notes_list = QListWidget()
        self.s5_notes_list.setMaximumHeight(140)
        rlay.addWidget(self.s5_notes_list, 1)

        splitter.addWidget(self.s5_orig_panel)
        splitter.addWidget(self.s5_clean_panel)
        splitter.addWidget(right_wrap)
        lay.addWidget(splitter, 1)

        actions = QHBoxLayout()
        btn_back = QPushButton("← Re-run Recognition")
        btn_back.setProperty("secondary", True)
        btn_back.clicked.connect(lambda: self.go_to_step(5))
        btn_next = QPushButton("Proceed to Export →")
        btn_next.clicked.connect(lambda: self.go_to_step(7))
        actions.addWidget(btn_back)
        actions.addStretch(1)
        actions.addWidget(btn_next)
        lay.addLayout(actions)
        return w

    def _build_step8_export(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        box = QGroupBox("Step 8 — Export Extracted Document")
        blay = QVBoxLayout(box)
        desc = QLabel(
            "Export the editable recognized original text as TXT, DOCX, or PDF. "
            "Original source PDF/image files are never overwritten, and recognized text is not "
            "sent to handwriting synthesis or G-code generation."
        )
        desc.setWordWrap(True)
        blay.addWidget(desc)

        self.s6_summary_lbl = QLabel("No pages loaded yet.")
        self.s6_summary_lbl.setWordWrap(True)
        blay.addWidget(self.s6_summary_lbl)

        btn_row = QHBoxLayout()
        self.btn_export_txt = QPushButton("Export as TXT...")
        self.btn_export_txt.clicked.connect(lambda: self._export("txt"))
        self.btn_export_docx = QPushButton("Export as DOCX...")
        self.btn_export_docx.clicked.connect(lambda: self._export("docx"))
        self.btn_export_pdf = QPushButton("Export as PDF...")
        self.btn_export_pdf.clicked.connect(lambda: self._export("pdf"))
        btn_row.addWidget(self.btn_export_txt)
        btn_row.addWidget(self.btn_export_docx)
        btn_row.addWidget(self.btn_export_pdf)
        btn_row.addStretch(1)
        blay.addLayout(btn_row)

        self.s6_export_status = QLabel("")
        self.s6_export_status.setWordWrap(True)
        blay.addWidget(self.s6_export_status)

        actions = QHBoxLayout()
        btn_back = QPushButton("← Back to Review Text")
        btn_back.setProperty("secondary", True)
        btn_back.clicked.connect(lambda: self.go_to_step(6))
        actions.addWidget(btn_back)
        actions.addStretch(1)
        blay.addLayout(actions)
        lay.addWidget(box)
        lay.addStretch(1)
        return w

    # ── Navigation & State Sync ───────────────────────────────────────

    def go_to_step(self, step_idx: int) -> None:
        step_idx = max(0, min(len(STEP_LABELS) - 1, int(step_idx)))
        self._current_step = step_idx
        self.step_stack.setCurrentIndex(step_idx)
        for i, btn in enumerate(self._step_buttons):
            btn.setChecked(i == step_idx)
        if step_idx == 2:
            self._refresh_stage3_view()
        elif step_idx == 4:
            self._refresh_crops_view()
        elif step_idx == 5:
            self._refresh_ocr_status()
        elif step_idx == 6:
            self._refresh_review_text_view()
        elif step_idx == 7:
            self._refresh_export_summary()

    def _change_page(self, delta: int) -> None:
        if not self._pages:
            return
        self._current_page_idx = max(0, min(len(self._pages) - 1, self._current_page_idx + delta))
        self._refresh_stage3_view()
        self._refresh_crops_view()
        self._refresh_review_text_view()

    def _refresh_stage3_view(self) -> None:
        total = len(self._pages)
        if total == 0:
            self.s3_page_lbl.setText("Page 0 / 0")
            self.s3_info_lbl.setText("Upload and prepare a document first.")
            self.s3_orig_panel.set_image(None, "No page loaded")
            self.s3_mask_panel.set_image(None, "No mask yet")
            self.s3_clean_panel.set_image(None, "Run Step 2")
            return
        pg = self._pages[self._current_page_idx]
        self.s3_page_lbl.setText(f"Page {self._current_page_idx + 1} / {total}")
        warn_txt = f" | Warnings: {'; '.join(pg.stage2_warnings)}" if pg.stage2_warnings else ""
        self.s3_info_lbl.setText(
            f"{pg.source_filename} (p.{pg.source_page_number}) | "
            f"Lines: {pg.ruled_lines_detected} | "
            f"Removed px: {pg.ruled_pixels_removed} | "
            f"Skew: {pg.skew_angle_deg:.1f}°{warn_txt}"
        )
        self.s3_orig_panel.set_image(pg.prepared_bgr)
        self.s3_mask_panel.set_image(pg.ruled_line_mask, "Run Step 2 to detect lines")
        self.s3_clean_panel.set_image(pg.cleaned_bgr, "Run Step 2 to clean page")

    def _refresh_crops_view(self) -> None:
        total = len(self._pages)
        self.s5c_crop_list.clear()
        if total == 0:
            self.s5c_page_lbl.setText("Page 0 / 0")
            self.s5c_info_lbl.setText("Run Step 4 to detect handwriting regions.")
            self.s5c_overlay_panel.set_image(None, "No overlay")
            self.s5c_raw_crop_panel.set_pil(None, "No crop")
            self.s5c_model_input_panel.set_pil(None, "No model input")
            return
        pg = self._pages[self._current_page_idx]
        self.s5c_page_lbl.setText(f"Page {self._current_page_idx + 1} / {total}")
        self.s5c_info_lbl.setText(
            f"Detected {len(pg.detected_crops)} line crop(s) | variant: {pg.preprocess_variant}"
        )
        self.s5c_overlay_panel.set_image(pg.regions_overlay_bgr or pg.effective_cleaned_bgr())
        for c in pg.detected_crops:
            x0, y0, x1, y1 = c.bbox_px
            self.s5c_crop_list.addItem(f"Line #{c.line_index + 1}: ({x0},{y0})–({x1},{y1}) [{x1-x0}×{y1-y0}px]")
        if pg.detected_crops:
            self.s5c_crop_list.setCurrentRow(0)
        else:
            self.s5c_raw_crop_panel.set_pil(None, "No lines detected")
            self.s5c_model_input_panel.set_pil(None, "No model input")

    def _on_crop_selected(self, row: int) -> None:
        if not self._pages:
            return
        pg = self._pages[self._current_page_idx]
        if 0 <= row < len(pg.detected_crops):
            crop = pg.detected_crops[row]
            self.s5c_raw_crop_panel.set_pil(crop.raw_crop_rgb or crop.image_rgb)
            self.s5c_model_input_panel.set_pil(crop.image_rgb)

    def _refresh_ocr_status(self) -> None:
        model_id = self.model_combo.currentData() or DEFAULT_HANDWRITING_OCR_MODEL
        try:
            st = check_handwriting_ocr_status(str(model_id))
            if st.ready_offline:
                self.ocr_status_lbl.setText(f"TrOCR ready offline: {st.model_id} (device: {st.device})")
            elif st.dependencies_installed:
                self.ocr_status_lbl.setText(f"Deps installed ({st.device}), download required: {st.message}")
            else:
                self.ocr_status_lbl.setText(f"Unavailable: {st.message}")
        except Exception as exc:
            self.ocr_status_lbl.setText(f"Unable to check TrOCR status: {exc}")

    def _refresh_review_text_view(self) -> None:
        total = len(self._pages)
        if total == 0:
            self.s5_page_lbl.setText("Page 0 / 0")
            self.s5_badge_lbl.setText("[NO PAGES]")
            self.s5_orig_panel.set_image(None)
            self.s5_clean_panel.set_image(None)
            self._syncing_editor = True
            self.s5_text_edit.clear()
            self._syncing_editor = False
            self.s5_notes_list.clear()
            return
        pg = self._pages[self._current_page_idx]
        self.s5_page_lbl.setText(f"Page {self._current_page_idx + 1} / {total}")
        status_map = {
            "ok": "[OK]",
            "needs_review": "[NEEDS REVIEW]",
            "failed": "[OCR FAILED]",
            "blank": "[BLANK]",
            "pending": "[PENDING]",
        }
        badge = status_map.get(pg.ocr_status, f"[{pg.ocr_status.upper()}]")
        if pg.ocr_result is not None and not pg.ocr_result.is_blank and pg.ocr_result.average_confidence is not None:
            badge += f" (avg conf: {pg.ocr_result.average_confidence:.2f})"
        self.s5_badge_lbl.setText(badge)
        self.s5_orig_panel.set_image(pg.original_bgr)
        self.s5_clean_panel.set_image(pg.effective_cleaned_bgr())

        self._syncing_editor = True
        self.s5_text_edit.setPlainText(pg.recognized_text)
        self._syncing_editor = False

        self.s5_notes_list.clear()
        if pg.ocr_error:
            self.s5_notes_list.addItem(f"Error: {pg.ocr_error}")
        if pg.ocr_result is not None:
            for w in pg.ocr_result.warnings:
                self.s5_notes_list.addItem(f"Warning: {w}")
            for i, ln in enumerate(pg.ocr_result.lines, start=1):
                flag = " [review]" if ln.needs_review else ""
                raw_val = ln.raw_model_text or ln.text
                self.s5_notes_list.addItem(f"Line {i} (conf={ln.confidence:.2f}){flag} RAW: {raw_val}")

    def _refresh_export_summary(self) -> None:
        if not self._pages:
            self.s6_summary_lbl.setText("No pages loaded yet. Complete Steps 1–7 first.")
            return
        counts: dict[str, int] = {}
        for pg in self._pages:
            counts[pg.ocr_status] = counts.get(pg.ocr_status, 0) + 1
        parts = [f"{k}: {v}" for k, v in sorted(counts.items())]
        self.s6_summary_lbl.setText(
            f"Ready to export {len(self._pages)} page(s). Status breakdown — {', '.join(parts)}."
        )

    def _on_text_edited(self) -> None:
        if self._syncing_editor or not self._pages:
            return
        self._pages[self._current_page_idx].recognized_text = self.s5_text_edit.toPlainText()

    # ── File Queue Actions ────────────────────────────────────────────

    def _browse_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Scanned PDF(s) or Images",
            "",
            "Documents & Images (*.pdf *.png *.jpg *.jpeg *.bmp *.tif *.tiff);;PDF Files (*.pdf);;Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff)",
        )
        if not paths:
            return
        existing = {str(Path(p).resolve()).lower() for p in self._source_files}
        for p in paths:
            key = str(Path(p).resolve()).lower()
            if key not in existing:
                self._source_files.append(p)
                self.file_list.addItem(p)
                existing.add(key)

    def _remove_selected_file(self) -> None:
        row = self.file_list.currentRow()
        if 0 <= row < len(self._source_files):
            self._source_files.pop(row)
            self.file_list.takeItem(row)

    def _clear_files(self) -> None:
        self._source_files.clear()
        self.file_list.clear()

    # ── Background Job Runner ─────────────────────────────────────────

    def _set_running(self, running: bool) -> None:
        self.cancel_btn.setEnabled(running)
        self.btn_run_stage1.setEnabled(not running)
        self.btn_run_stage2.setEnabled(not running)
        self.btn_run_segment.setEnabled(not running)
        self.btn_run_stage3.setEnabled(not running)
        self.busy_changed.emit(running)

    def _cancel_current_job(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self.stage_status_lbl.setText("Cancelling current stage...")

    def _start_worker(self, fn, on_result, on_error_prefix: str) -> None:
        cancel_ev = threading.Event()
        self._cancel_event = cancel_ev
        worker = BackgroundWorker(fn, cancel_ev)
        self._active_worker = worker

        def _on_progress(pct: int, msg: str) -> None:
            self.progress_bar.setValue(max(0, min(100, pct)))
            self.stage_status_lbl.setText(msg)

        def _on_err(tb: str) -> None:
            if "OCRCancelledError" in tb or "cancelled" in tb.lower():
                self.stage_status_lbl.setText("Operation cancelled by user.")
            else:
                self.stage_status_lbl.setText(f"{on_error_prefix} failed.")
                QMessageBox.warning(self, on_error_prefix, tb.splitlines()[0])

        worker.signals.progress.connect(_on_progress)
        worker.signals.result.connect(on_result)
        worker.signals.error.connect(_on_err)
        worker.signals.finished.connect(lambda: self._set_running(False))
        self._set_running(True)
        self.progress_bar.setValue(0)
        self._pool.start(worker)

    # ── Stage Execution ───────────────────────────────────────────────

    def _run_stage1(self) -> None:
        if not self._source_files:
            QMessageBox.information(self, "Upload Document", "Please select at least one PDF or image file.")
            return
        files = list(self._source_files)
        dpi = int(self.dpi_spin.value())

        def _task(cancel_ev: threading.Event):
            return stage1_import_and_prepare(
                files,
                dpi=dpi,
                progress_callback=lambda p, m: self._active_worker and self._active_worker.signals.progress.emit(p, m),
                cancel_event=cancel_ev,
            )

        def _done(pages: list[ExtractedPageState]) -> None:
            self._pages = pages
            self._current_page_idx = 0
            self.progress_bar.setValue(100)
            self.stage_status_lbl.setText(f"Prepared {len(pages)} page(s).")
            self.go_to_step(1)

        self._start_worker(_task, _done, "Step 1 Import")

    def _current_stage2_config(self) -> RuledLineRemovalConfig:
        return RuledLineRemovalConfig(
            enabled=True,
            sensitivity=float(self.sens_slider.value()) / 100.0,
            periodicity_check=self.cb_periodicity.isChecked(),
            handle_dotted_lines=self.cb_dotted.isChecked(),
            handle_curved_lines=self.cb_curved.isChecked(),
            preserve_colored_handwriting=self.cb_preserve_color.isChecked(),
        )

    def _run_stage2(self) -> None:
        if not self._pages:
            QMessageBox.information(self, "Remove Ruled Lines", "Run Step 1 first to load pages.")
            return
        pages = self._pages
        cfg = self._current_stage2_config()

        def _task(cancel_ev: threading.Event):
            return stage2_remove_ruled_lines(
                pages,
                cfg,
                progress_callback=lambda p, m: self._active_worker and self._active_worker.signals.progress.emit(p, m),
                cancel_event=cancel_ev,
            )

        def _done(_results) -> None:
            self.progress_bar.setValue(100)
            self.stage_status_lbl.setText(f"Cleaned {len(self._pages)} page(s).")
            self.go_to_step(2)

        self._start_worker(_task, _done, "Step 2 Ruled-Line Removal")

    def _undo_current_stage2(self) -> None:
        if not self._pages:
            return
        if self._pages[self._current_page_idx].undo_stage2():
            self.stage_status_lbl.setText(f"Undid last cleaning on page {self._current_page_idx + 1}.")
            self._refresh_stage3_view()

    def _reset_current_stage2(self) -> None:
        if not self._pages:
            return
        self._pages[self._current_page_idx].reset_stage2()
        self.stage_status_lbl.setText(f"Reset page {self._current_page_idx + 1} to uncleaned copy.")
        self._refresh_stage3_view()

    def _current_seg_config(self) -> SegmentationConfig:
        return SegmentationConfig(
            use_cc_layout=self.cb_cc_layout.isChecked(),
            tight_crop_ink=self.cb_tight_crop.isChecked(),
            pad_x_ratio=float(self.pad_x_spin.value()) / 100.0,
            split_tall_lines=self.cb_split_tall.isChecked(),
        )

    def _current_variant(self) -> PreprocessVariant:
        return str(self.variant_combo.currentData() or "natural_color")  # type: ignore[return-value]

    def _run_detect_regions(self) -> None:
        if not self._pages:
            QMessageBox.information(self, "Detect Regions", "Run Steps 1–2 first.")
            return
        pages = self._pages
        variant = self._current_variant()
        seg_cfg = self._current_seg_config()

        def _task(cancel_ev: threading.Event):
            stage3_detect_handwriting_regions(
                pages,
                variant=variant,
                segmentation=seg_cfg,
                progress_callback=lambda p, m: self._active_worker and self._active_worker.signals.progress.emit(p, m),
                cancel_event=cancel_ev,
            )
            return pages

        def _done(_pages) -> None:
            total_lines = sum(len(p.detected_crops) for p in self._pages)
            self.progress_bar.setValue(100)
            self.stage_status_lbl.setText(f"Detected {total_lines} line crop(s) across {len(self._pages)} page(s).")
            self.go_to_step(4)

        self._start_worker(_task, _done, "Step 4 Region Detection")

    def _run_recognize(self) -> None:
        if not self._pages:
            QMessageBox.information(self, "Recognize Handwriting", "Run Steps 1–5 first.")
            return
        pages = self._pages
        model_id = str(self.model_combo.currentData() or DEFAULT_HANDWRITING_OCR_MODEL)
        allow_dl = self.cb_allow_download.isChecked()
        variant = self._current_variant()
        seg_cfg = self._current_seg_config()
        dec_cfg = DecodingConfig(num_beams=int(self.beams_spin.value()))
        debug_root = create_controlled_debug_dir() if self.cb_save_debug.isChecked() else None
        if debug_root is not None:
            self._last_debug_dir = str(debug_root)

        def _task(cancel_ev: threading.Event):
            stage4_recognize_handwriting(
                pages,
                model_id=model_id,
                allow_download=allow_dl,
                variant=variant,
                segmentation=seg_cfg,
                decoding=dec_cfg,
                debug_root=debug_root,
                progress_callback=lambda p, m: self._active_worker and self._active_worker.signals.progress.emit(p, m),
                cancel_event=cancel_ev,
            )
            return pages

        def _done(_pages) -> None:
            lines = [
                f"Page {pg.page_number} ({pg.source_filename} p.{pg.source_page_number}): {pg.ocr_status}"
                + (f" — {pg.ocr_error}" if pg.ocr_error else "")
                for pg in self._pages
            ]
            if debug_root is not None:
                lines.append(f"\nVisual debug artifacts saved to: {debug_root}")
            self.s6_ocr_summary.setPlainText("\n".join(lines))
            self.progress_bar.setValue(100)
            self.stage_status_lbl.setText(f"Recognized {len(self._pages)} page(s).")
            self.go_to_step(6)

        self._start_worker(_task, _done, "Step 6 Handwriting Recognition")

    def _save_debug_snapshot(self) -> None:
        if not self._pages:
            return
        folder = QFileDialog.getExistingDirectory(self, "Choose Folder for Visual OCR Debug Artifacts")
        if not folder:
            return
        for pg in self._pages:
            pg.debug_artifacts = save_page_debug_artifacts(
                folder,
                pg.page_number,
                original_bgr=pg.original_bgr,
                prepared_bgr=pg.prepared_bgr,
                ruled_line_mask=pg.ruled_line_mask,
                cleaned_bgr=pg.effective_cleaned_bgr(),
                bboxes=[c.bbox_px for c in pg.detected_crops],
                raw_crops=[c.raw_crop_rgb or c.image_rgb for c in pg.detected_crops],
                model_inputs=[c.image_rgb for c in pg.detected_crops],
                metadata={
                    "page_number": pg.page_number,
                    "source_filename": pg.source_filename,
                    "preprocess_variant": pg.preprocess_variant,
                    "raw_model_text": pg.raw_model_text,
                    "recognized_text": pg.recognized_text,
                    "lines": [lr.to_metadata_dict() for lr in (pg.ocr_result.lines if pg.ocr_result else [])],
                },
            )
        self.stage_status_lbl.setText(f"Saved visual OCR debug artifacts to {folder}")

    def _export(self, fmt: str) -> None:
        if not self._pages:
            QMessageBox.information(self, "Export Document", "No extracted pages available to export.")
            return
        ext_map = {
            "txt": ("Text File (*.txt)", "extracted_handwriting.txt"),
            "docx": ("Word Document (*.docx)", "extracted_handwriting.docx"),
            "pdf": ("PDF Document (*.pdf)", "extracted_handwriting.pdf"),
        }
        filt, default_name = ext_map[fmt]
        out_path, _ = QFileDialog.getSaveFileName(self, f"Export Extracted {fmt.upper()}", default_name, filt)
        if not out_path:
            return
        try:
            saved = export_extracted_document(
                self._pages,
                out_path,
                fmt,  # type: ignore[arg-type]
                source_paths_to_protect=self._source_files,
            )
            self.s6_export_status.setText(f"Exported {fmt.upper()} successfully: {saved}")
            self.stage_status_lbl.setText(f"Saved {saved.name}")
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", str(exc))
