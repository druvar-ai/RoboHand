"""Page 12: Print Job Manager — MicroSD G-code export, job history, logs, and transfer guide."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.gcode.exporter import GCodeExportError
from core.security import sanitize_filename
from ui.pages.base_page import BasePage


class PrintJobManagerPage(BasePage):
    page_key = "print_jobs"
    page_title = "Print Job Manager"
    page_subtitle = (
        "Name and export validated G-code jobs to MicroSD, inspect job history, "
        "validation reports, and reproducible generation settings"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        split = QHBoxLayout()

        # Left column: Create/Export Job + MicroSD instructions
        left_col = QVBoxLayout()
        export_box = QGroupBox("Export Current Job to MicroSD / Local Folder")
        form = QFormLayout(export_box)

        self.job_name_edit = QLineEdit()
        self.job_name_edit.setPlaceholderText("e.g., Lab_Report_Combined")

        self.export_btn = QPushButton("Export Combined G-code")
        self.export_btn.setToolTip(
            "Export Single Combined Validated G-code Job\n"
            "Validates prerequisites and exports the complete multi-page\n"
            "document (all pages and passes) as ONE .gcode file to your\n"
            "MicroSD or local folder and logs the job.\n"
            "• Generates new G-code: No\n"
            "• Validates existing G-code: Requires valid up-to-date G-code\n"
            "• Overwrites existing files: Never silently"
        )
        self.export_btn.clicked.connect(self._export_job)

        form.addRow("Job Name:", self.job_name_edit)
        form.addRow(self.export_btn)
        self.export_confirmation_label = QLabel("")
        self.export_confirmation_label.setWordWrap(True)
        self.export_confirmation_label.setVisible(False)
        form.addRow(self.export_confirmation_label)
        left_col.addWidget(export_box)

        guide_box = QGroupBox("Anycubic Kobra 2 Neo — MicroSD Transfer & Safety Guide")
        guide_lay = QVBoxLayout(guide_box)
        guide_txt = QTextEdit()
        guide_txt.setReadOnly(True)
        guide_txt.setPlainText(
            "1. Insert a FAT32-formatted MicroSD card into your PC.\n"
            "2. Click 'Export Combined G-code' and select the MicroSD root folder.\n"
            "3. Safely eject the MicroSD card and insert it into the Anycubic Kobra 2 Neo.\n"
            "4. Secure your paper flat on the print bed within the configured usable bounds.\n"
            "5. Mount the pen securely in your spring-loaded holder and confirm Z pen-up clearance.\n"
            "6. Select the .gcode file on the printer screen and monitor the first strokes carefully.\n\n"
            "Note: Direct USB serial printing is intentionally disabled until firmware serial "
            "flow-control is physically verified on your printer."
        )
        guide_lay.addWidget(guide_txt)
        left_col.addWidget(guide_box, 1)
        split.addLayout(left_col, 2)

        # Right column: Job history & inspector
        right_col = QVBoxLayout()
        hist_box = QGroupBox("Job History")
        hist_lay = QVBoxLayout(hist_box)
        self.jobs_table = QTableWidget(0, 5)
        self.jobs_table.setHorizontalHeaderLabels(
            ["ID", "Job Name", "Status", "Pages", "Length (mm)"]
        )
        self.jobs_table.horizontalHeader().setStretchLastSection(True)
        self.jobs_table.itemSelectionChanged.connect(self._on_job_selected)
        hist_lay.addWidget(self.jobs_table, 2)

        hist_lay.addWidget(QLabel("Selected Job Validation, Settings & Logs:"))
        self.job_detail_view = QTextEdit()
        self.job_detail_view.setReadOnly(True)
        hist_lay.addWidget(self.job_detail_view, 2)
        right_col.addWidget(hist_box, 1)

        split.addLayout(right_col, 3)
        self.root_layout.addLayout(split, 1)
        self._jobs_cache = []

    def on_activated(self) -> None:
        self._reload_jobs()
        if not self.job_name_edit.text().strip():
            self.job_name_edit.setText(self.container.active_state.document_title or "HandWrite_Job")

    def _reload_jobs(self) -> None:
        jobs = self.container.repo.list_writing_jobs(limit=100)
        self._jobs_cache = jobs
        self.jobs_table.setRowCount(len(jobs))
        for r, job in enumerate(jobs):
            id_item = QTableWidgetItem(str(job.id))
            id_item.setData(Qt.ItemDataRole.UserRole, job.id)
            self.jobs_table.setItem(r, 0, id_item)
            self.jobs_table.setItem(r, 1, QTableWidgetItem(job.name))
            self.jobs_table.setItem(r, 2, QTableWidgetItem(job.status))
            self.jobs_table.setItem(r, 3, QTableWidgetItem(str(job.page_count)))
            self.jobs_table.setItem(r, 4, QTableWidgetItem(f"{job.total_path_length_mm:.1f}"))

    def _on_job_selected(self) -> None:
        items = self.jobs_table.selectedItems()
        if not items:
            return
        row = items[0].row()
        if row < 0 or row >= len(self._jobs_cache):
            return
        job = self._jobs_cache[row]
        logs = self.container.repo.list_job_logs(job.id)
        log_lines = "\n".join(f"[{l.level}] {l.message}" for l in logs)
        self.job_detail_view.setPlainText(
            f"Job #{job.id}: {job.name}\n"
            f"Status: {job.status}\n"
            f"G-Code Path: {job.gcode_path}\n"
            f"Pages: {job.page_count} | Writing Length: {job.total_path_length_mm:.2f} mm | "
            f"Pen Lifts: {job.pen_lifts} | Est. Duration: {job.estimated_duration_s:.1f} s\n\n"
            f"Settings:\n{job.generation_settings_json}\n\n"
            f"Validation:\n{job.validation_report_json[:1200]}\n\n"
            f"Logs:\n{log_lines}"
        )

    def _export_job(self) -> None:
        st = self.container.active_state
        gen = st.generated_gcode
        machine = st.active_machine
        if gen is None:
            QMessageBox.warning(self, "No G-Code", "Generate G-code first in the G-Code Generator page.")
            return
        if st.gcode_outdated:
            QMessageBox.warning(
                self,
                "Outdated G-Code",
                "Document geometry changed since G-code was generated. Regenerate & validate in G-Code Generator first.",
            )
            return
        if not st.preview_approved:
            QMessageBox.warning(
                self,
                "Preview Approval Required",
                "Inspect and approve the handwriting preview before exporting G-code.",
            )
            return
        if machine is not None:
            pc = st.page_config
            pw, ph = pc.effective_dimensions()
            ready, reasons = self.container.gcode_validator.validate_export_readiness(
                gen.combined_gcode,
                machine,
                paper_width_mm=pw,
                paper_height_mm=ph,
                orientation=pc.orientation,
                is_multipass=bool(gen.multipass_plan.get("requires_multipass") or gen.pass_count > gen.page_count),
                require_verified_profile=False,
            )
            if not ready:
                QMessageBox.critical(
                    self,
                    "Export Blocked — Validation Failed",
                    "Cannot export G-code until safety checks pass:\n\n• " + "\n• ".join(reasons),
                )
                return

        target_dir_str = QFileDialog.getExistingDirectory(
            self,
            "Select MicroSD Drive or Export Folder",
            str(self.container.config.projects_dir),
        )
        if not target_dir_str:
            return

        target_dir = Path(target_dir_str)
        job_name = sanitize_filename(self.job_name_edit.text().strip() or "handwrite_job")
        out_path = target_dir / f"{job_name}.gcode"

        try:
            result = self.container.gcode_exporter.export_combined_gcode(
                generated=gen,
                dest_path=out_path,
                machine=machine,
                page_config=st.page_config,
                validator=self.container.gcode_validator,
                export_target="native_plotter",
                gcode_outdated=st.gcode_outdated,
                preview_approved=st.preview_approved,
            )
        except GCodeExportError as exc:
            if exc.is_warning:
                QMessageBox.warning(self, exc.title, exc.message)
            else:
                QMessageBox.critical(self, exc.title, exc.message)
            return

        # Record job & audit log in SQLite
        cal_id = None
        if st.active_machine_id is not None:
            cals = self.container.repo.list_calibration_records(st.active_machine_id)
            if cals:
                cal_id = cals[0].id

        job_rec = self.container.repo.create_writing_job(
            name=job_name,
            status="EXPORTED_MICROSD",
            project_id=st.project_id,
            handwriting_profile_id=st.active_profile_id,
            machine_profile_id=st.active_machine_id,
            calibration_id=cal_id,
            gcode_path=str(result.file_path),
            validation_report=gen.validation_report.model_dump(mode="json"),
            generation_settings={
                "synthesis": st.synthesis_config.model_dump(mode="json"),
                "gcode": st.gcode_config.model_dump(mode="json"),
            },
            page_count=result.page_count,
            estimated_duration_s=gen.estimated_duration_s,
            total_path_length_mm=gen.total_writing_length_mm,
            pen_lifts=gen.pen_lifts,
        )
        self.container.repo.add_job_log(
            job_rec.id,
            f"Exported single combined validated G-code file "
            f"({result.page_count} page(s), {result.pass_count} pass(es)): {result.file_path}",
        )

        self._reload_jobs()
        confirm_msg = (
            f"Exported single combined G-code file: {result.filename} "
            f"({result.page_count} page(s), {result.pass_count} pass(es)) — "
            f"Location: {result.file_path}"
        )
        self.export_confirmation_label.setText(confirm_msg)
        self.export_confirmation_label.setVisible(True)
        self.status_message.emit(confirm_msg)
        QMessageBox.information(
            self,
            "Combined G-Code Export Complete",
            f"Exported ONE combined G-code file containing all pages and passes:\n\n"
            f"Filename: {result.filename}\n"
            f"Location: {result.file_path}\n"
            f"Pages: {result.page_count} | Passes: {result.pass_count}\n\n"
            "Safely eject the MicroSD card before inserting into Anycubic Kobra 2 Neo.",
        )
