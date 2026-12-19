"""Page 1: Dashboard — project status, quick workflow actions, and recent jobs."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app.container import ServiceContainer
from ui.pages.base_page import BasePage


class DashboardPage(BasePage):
    page_key = "dashboard"
    page_title = "Dashboard"
    page_subtitle = "Local handwriting replication & Anycubic Kobra 2 Neo plotting workflow overview"

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        # Summary cards row
        cards_row = QHBoxLayout()
        self.project_card = self._make_card("Active Project", "Unsaved Workspace")
        self.profile_card = self._make_card("Handwriting Profile", "Parametric Default")
        self.machine_card = self._make_card("Persistent Printer Profile", "Anycubic Kobra 2 Neo")
        self.ml_card = self._make_card("Synthesis Engine", "Geometry + Optional PyTorch")
        for box, _ in (self.project_card, self.profile_card, self.machine_card, self.ml_card):
            cards_row.addWidget(box, 1)
        self.root_layout.addLayout(cards_row)

        # Quick workflow navigation (Normal plotting flow only; hardware config separated)
        actions_box = QGroupBox("Normal Plotting Workflow")
        actions_row = QHBoxLayout(actions_box)
        steps = [
            ("1. Import / Enter Content", "document_import"),
            ("2. Text Editor", "text_editor"),
            ("3. Thickness & Orientation", "page_config"),
            ("4. Preview & Approve", "handwriting_preview"),
            ("5. Export G-Code", "gcode_generator"),
        ]
        for label, target in steps:
            btn = QPushButton(label)
            btn.clicked.connect(lambda _=False, t=target: self.navigate_requested.emit(t))
            actions_row.addWidget(btn)
        setup_btn = QPushButton("Hardware Profile (Configure Once)")
        setup_btn.clicked.connect(lambda: self.navigate_requested.emit("printer_config"))
        actions_row.addWidget(setup_btn)
        self.root_layout.addWidget(actions_box)

        # Recent print jobs
        jobs_box = QGroupBox("Recent Print / Plotting Jobs")
        jobs_layout = QVBoxLayout(jobs_box)
        self.jobs_table = QTableWidget(0, 5)
        self.jobs_table.setHorizontalHeaderLabels(
            ["Job Name", "Status", "Pages", "Path Length (mm)", "Est. Duration (s)"]
        )
        self.jobs_table.horizontalHeader().setStretchLastSection(True)
        self.jobs_table.setAlternatingRowColors(True)
        jobs_layout.addWidget(self.jobs_table)
        self.root_layout.addWidget(jobs_box, 1)

    def _make_card(self, title: str, initial: str) -> tuple[QGroupBox, QLabel]:
        box = QGroupBox(title)
        lay = QVBoxLayout(box)
        lbl = QLabel(initial)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("font-size: 14px; font-weight: 600;")
        lay.addWidget(lbl)
        return box, lbl

    def on_activated(self) -> None:
        st = self.container.active_state
        proj_text = f"{st.name}\n(ID: {st.project_id})" if st.project_id else "Unsaved Workspace\n(Use File → New/Open)"
        self.project_card[1].setText(proj_text)

        if st.active_profile:
            self.profile_card[1].setText(
                f"{st.active_profile.name}\n"
                f"Templates: {st.active_profile.total_template_count()} | "
                f"Confidence: {st.active_profile.features.overall_confidence:.2f}"
            )
        else:
            self.profile_card[1].setText("Parametric Vector Default\n(Upload sample for personal style)")

        if st.active_machine:
            m = st.active_machine
            v_status = "Verified" if m.vertical_offset_verified else "Default Estimate"
            self.machine_card[1].setText(
                f"{m.model_name}\n"
                f"Pen Offset Z: {m.pen_offset_z_mm:+.1f} mm ({v_status}) | Pause: {m.pause_command}"
            )

        ml_ready = self.container.ml_pipeline.is_neural_model_ready
        self.ml_card[1].setText(
            "PyTorch Neural + Geometry" if ml_ready else "Geometry Fallback Active\n(No pretrained .pt checkpoint)"
        )

        jobs = self.container.repo.list_writing_jobs(limit=15)
        self.jobs_table.setRowCount(len(jobs))
        for r, job in enumerate(jobs):
            self.jobs_table.setItem(r, 0, QTableWidgetItem(job.name))
            self.jobs_table.setItem(r, 1, QTableWidgetItem(job.status))
            self.jobs_table.setItem(r, 2, QTableWidgetItem(str(job.page_count)))
            self.jobs_table.setItem(r, 3, QTableWidgetItem(f"{job.total_path_length_mm:.1f}"))
            self.jobs_table.setItem(r, 4, QTableWidgetItem(f"{job.estimated_duration_s:.1f}"))
