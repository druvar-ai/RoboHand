"""Page 14: Logs and Diagnostics — rotating log viewer, database health, and runtime checks."""

from __future__ import annotations

import platform
import sys

import cv2
import numpy as np
import PySide6
import torch
from PySide6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from app.container import ServiceContainer
from app.logging_config import get_memory_log_handler
from core.document.extractor import is_tesseract_available
from ui.pages.base_page import BasePage


class LogsDiagnosticsPage(BasePage):
    page_key = "logs"
    page_title = "Logs and Diagnostics"
    page_subtitle = "Live rotating application logs, SQLite health, and local dependency diagnostics"

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        refresh_btn = QPushButton("Refresh Diagnostics")
        refresh_btn.clicked.connect(self.on_activated)
        self.header_actions.addWidget(refresh_btn)

        diag_box = QGroupBox("System & Dependency Diagnostics")
        diag_lay = QVBoxLayout(diag_box)
        self.diag_label = QLabel()
        self.diag_label.setWordWrap(True)
        diag_lay.addWidget(self.diag_label)
        self.root_layout.addWidget(diag_box)

        log_box = QGroupBox("Application Logs")
        log_lay = QVBoxLayout(log_box)
        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Level Filter:"))
        self.level_filter = QComboBox()
        self.level_filter.addItems(["ALL", "INFO", "WARNING", "ERROR"])
        self.level_filter.currentTextChanged.connect(self._reload_logs)
        filter_row.addWidget(self.level_filter)
        filter_row.addStretch(1)
        log_lay.addLayout(filter_row)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        log_lay.addWidget(self.log_view, 1)
        self.root_layout.addWidget(log_box, 1)

    def on_activated(self) -> None:
        tess = "Available" if is_tesseract_available(self.container.config.tesseract_cmd) else "Missing"
        proj_cnt = len(self.container.repo.list_projects())
        prof_cnt = len(self.container.repo.list_handwriting_profiles())
        job_cnt = len(self.container.repo.list_writing_jobs(limit=500))
        self.diag_label.setText(
            f"OS: {platform.system()} {platform.release()} | Python: {sys.version.split()[0]}\n"
            f"PySide6: {PySide6.__version__} | OpenCV: {cv2.__version__} | NumPy: {np.__version__} | "
            f"PyTorch: {torch.__version__}\n"
            f"Tesseract OCR: {tess} | ML Pipeline: {self.container.ml_pipeline.status_message}\n"
            f"SQLite Schema v{self.container.schema_version} ({self.container.config.db_path}) | "
            f"Projects: {proj_cnt} | Profiles: {prof_cnt} | Jobs: {job_cnt}\n"
            f"Log File: {self.container.log_file}"
        )
        self._reload_logs()

    def _reload_logs(self) -> None:
        lines = get_memory_log_handler().get_lines(limit=500)
        lvl = self.level_filter.currentText()
        if lvl != "ALL":
            lines = [l for l in lines if f"| {lvl}" in l]
        self.log_view.setPlainText("\n".join(lines))
