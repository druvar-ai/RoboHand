"""Page 13: Settings — theme, OCR path, deterministic seed, resource limits, and ML toggle."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
)

from app.container import ServiceContainer
from core.document.extractor import is_tesseract_available
from ui.pages.base_page import BasePage


class SettingsPage(BasePage):
    page_key = "settings"
    page_title = "Settings"
    page_subtitle = "Application appearance, OCR path, security limits, deterministic seed, and local ML preferences"

    theme_changed = Signal(str)

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        save_btn = QPushButton("Save Settings")
        save_btn.clicked.connect(self._save_settings)
        self.header_actions.addWidget(save_btn)

        box = QGroupBox("Application Configuration")
        form = QFormLayout(box)

        self.theme_combo = QComboBox()
        self.theme_combo.addItems(["light_green", "dark"])

        tess_row = QHBoxLayout()
        self.tesseract_edit = QLineEdit()
        self.tesseract_edit.setPlaceholderText("Auto-detect from PATH or C:\\Program Files\\Tesseract-OCR\\tesseract.exe")
        browse_tess = QPushButton("Browse...")
        browse_tess.setProperty("secondary", True)
        browse_tess.clicked.connect(self._browse_tesseract)
        test_tess = QPushButton("Test OCR")
        test_tess.setProperty("secondary", True)
        test_tess.clicked.connect(self._test_tesseract)
        tess_row.addWidget(self.tesseract_edit, 1)
        tess_row.addWidget(browse_tess)
        tess_row.addWidget(test_tess)

        self.seed_spin = QSpinBox()
        self.seed_spin.setRange(0, 99999999)

        self.max_mb_spin = QSpinBox()
        self.max_mb_spin.setRange(5, 500)
        self.max_mb_spin.setSuffix(" MB")

        self.log_level_combo = QComboBox()
        self.log_level_combo.addItems(["INFO", "DEBUG", "WARNING", "ERROR"])

        self.cb_ml = QCheckBox("Enable optional PyTorch neural refinement when verified checkpoint is present")
        self.ml_status_label = QLabel()
        self.ml_status_label.setWordWrap(True)

        form.addRow("UI Theme:", self.theme_combo)
        form.addRow("Tesseract Executable:", tess_row)
        form.addRow("Default Random Seed:", self.seed_spin)
        form.addRow("Max Upload Size:", self.max_mb_spin)
        form.addRow("Log Level:", self.log_level_combo)
        form.addRow(self.cb_ml)
        form.addRow("ML Checkpoint Status:", self.ml_status_label)

        self.root_layout.addWidget(box)
        self.root_layout.addStretch(1)

    def on_activated(self) -> None:
        cfg = self.container.config
        from ui.theme import normalize_theme_name

        self.theme_combo.setCurrentText(normalize_theme_name(cfg.theme))
        self.tesseract_edit.setText(cfg.tesseract_cmd or "")
        self.seed_spin.setValue(cfg.random_seed)
        self.max_mb_spin.setValue(max(5, cfg.max_upload_bytes // (1024 * 1024)))
        self.log_level_combo.setCurrentText(cfg.log_level)
        self.cb_ml.setChecked(cfg.enable_ml_refinement)
        self.ml_status_label.setText(self.container.ml_pipeline.status_message)

    def _browse_tesseract(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Select tesseract.exe", "C:\\Program Files", "Executables (*.exe)"
        )
        if path_str:
            self.tesseract_edit.setText(path_str)

    def _test_tesseract(self) -> None:
        cmd = self.tesseract_edit.text().strip() or None
        if is_tesseract_available(cmd):
            QMessageBox.information(self, "Tesseract OCR", "Tesseract OCR executable is working.")
        else:
            QMessageBox.warning(
                self,
                "Tesseract Not Found",
                "Tesseract OCR executable was not detected. Scanned PDF/Image OCR will be unavailable until installed.",
            )

    def _save_settings(self) -> None:
        cfg = self.container.config
        cfg.theme = self.theme_combo.currentText()  # type: ignore[assignment]
        cfg.tesseract_cmd = self.tesseract_edit.text().strip() or None
        cfg.random_seed = self.seed_spin.value()
        cfg.max_upload_bytes = self.max_mb_spin.value() * 1024 * 1024
        cfg.log_level = self.log_level_combo.currentText()  # type: ignore[assignment]
        cfg.enable_ml_refinement = self.cb_ml.isChecked()
        cfg.save()

        self.container.document_extractor.tesseract_cmd = cfg.tesseract_cmd
        self.container.document_extractor.max_upload_bytes = cfg.max_upload_bytes
        self.container.diagram_detector.tesseract_cmd = cfg.tesseract_cmd
        self.theme_changed.emit(cfg.theme)
        self.status_message.emit("Saved application settings.")
