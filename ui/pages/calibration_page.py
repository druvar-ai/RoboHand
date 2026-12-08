"""Page 9: Calibration — 9 guided calibration operations, test G-code export, and record logging."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.printer.calibration import CalibrationOperationResult
from core.security import atomic_write_text
from ui.dialogs.confirm_dialog import confirm_bare_bed_homing_clearance
from ui.dialogs.paper_surface_wizard import PaperSurfaceZCalibrationWizard
from ui.pages.base_page import BasePage
from ui.widgets.paper_surface_safety_widget import PaperSurfaceSafetyWidget


class CalibrationPage(BasePage):
    page_key = "calibration"
    page_title = "Calibration"
    page_subtitle = (
        "Interactive calibration G-code generation and user-verified measurement recording "
        "for Anycubic Kobra 2 Neo"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        self.wizard_btn = QPushButton("Paper Surface Z Calibration...")
        self.wizard_btn.clicked.connect(self._open_paper_surface_wizard)
        export_btn = QPushButton("Export Selected Calibration G-Code")
        export_btn.setProperty("secondary", True)
        export_btn.clicked.connect(self._export_calibration_gcode)
        self.header_actions.addWidget(self.wizard_btn)
        self.header_actions.addWidget(export_btn)

        self.paper_surface_widget = PaperSurfaceSafetyWidget(container)
        self.paper_surface_widget.calibration_changed.connect(self.on_activated)
        self.root_layout.addWidget(self.paper_surface_widget)

        body = QHBoxLayout()

        # Left: 9 required calibration operations
        ops_box = QGroupBox("Calibration Operations (Dry-Run & Test Snippets)")
        ops_lay = QVBoxLayout(ops_box)
        ops = [
            ("1. Home Axes", self._op_home),
            ("2. Determine / Check XY Origin", self._op_origin),
            ("3. Test XY Movement (Paper Perimeter)", self._op_xy_test),
            ("4. Determine Z Pen-Up Position", self._op_z_up),
            ("5. Determine Z Pen-Down Position", self._op_z_down),
            ("6. Test Paper Contact", self._op_contact),
            ("7. Test Writing Pressure", self._op_pressure),
            ("8. Test Writing Speed", self._op_speed),
            ("9. Generate Full Calibration Pattern", self._op_pattern),
        ]
        for label, handler in ops:
            btn = QPushButton(label)
            btn.setProperty("secondary", True)
            btn.clicked.connect(handler)
            ops_lay.addWidget(btn)
        ops_lay.addStretch(1)
        body.addWidget(ops_box, 2)

        # Middle: generated G-code & safety checklist
        mid_col = QVBoxLayout()
        code_box = QGroupBox("Generated Calibration G-Code & Safety Notes")
        code_lay = QVBoxLayout(code_box)
        self.safety_label = QLabel("Select a calibration operation on the left.")
        self.safety_label.setWordWrap(True)
        self.gcode_preview = QPlainTextEdit()
        self.gcode_preview.setReadOnly(True)
        code_lay.addWidget(self.safety_label)
        code_lay.addWidget(self.gcode_preview, 1)
        mid_col.addWidget(code_box, 1)
        body.addLayout(mid_col, 3)

        # Right: Enter verified measurements
        rec_box = QGroupBox("Record Verified Calibration Measurements")
        form = QFormLayout(rec_box)

        self.cal_origin_x = QDoubleSpinBox()
        self.cal_origin_x.setRange(0, 500)
        self.cal_origin_x.setSuffix(" mm")
        self.cal_origin_y = QDoubleSpinBox()
        self.cal_origin_y.setRange(0, 500)
        self.cal_origin_y.setSuffix(" mm")
        self.cal_z_up = QDoubleSpinBox()
        self.cal_z_up.setRange(0.5, 100)
        self.cal_z_up.setDecimals(2)
        self.cal_z_up.setSuffix(" mm")
        self.cal_z_down = QDoubleSpinBox()
        self.cal_z_down.setRange(0.0, 100)
        self.cal_z_down.setDecimals(2)
        self.cal_z_down.setSuffix(" mm")
        self.cal_paper_thick = QDoubleSpinBox()
        self.cal_paper_thick.setRange(0.0, 5.0)
        self.cal_paper_thick.setDecimals(2)
        self.cal_paper_thick.setSuffix(" mm")
        self.cal_test_speed = QDoubleSpinBox()
        self.cal_test_speed.setRange(120, 9000)
        self.cal_test_speed.setSuffix(" mm/min")
        self.cal_notes = QLineEdit()
        self.cal_notes.setPlaceholderText("e.g., Sharpie fine tip, spring mount compressed 1.2mm")
        self.cb_verified = QCheckBox("I physically verified these measurements on the printer")

        form.addRow("Verified Origin X:", self.cal_origin_x)
        form.addRow("Verified Origin Y:", self.cal_origin_y)
        form.addRow("Verified Z Pen-Up:", self.cal_z_up)
        form.addRow("Verified Z Pen-Down:", self.cal_z_down)
        form.addRow("Paper Thickness:", self.cal_paper_thick)
        form.addRow("Test Speed:", self.cal_test_speed)
        form.addRow("Notes:", self.cal_notes)
        form.addRow(self.cb_verified)

        save_cal_btn = QPushButton("Save Calibration Record & Apply")
        save_cal_btn.clicked.connect(self._save_calibration_record)
        form.addRow(save_cal_btn)

        self.history_label = QLabel()
        self.history_label.setWordWrap(True)
        form.addRow("Latest Record:", self.history_label)

        body.addWidget(rec_box, 2)
        self.root_layout.addLayout(body, 1)
        self._last_op: CalibrationOperationResult | None = None

    def on_activated(self) -> None:
        m = self.container.active_state.active_machine
        if m is None:
            return
        self.cal_origin_x.setValue(m.origin_x_mm)
        self.cal_origin_y.setValue(m.origin_y_mm)
        self.cal_z_up.setValue(m.z_pen_up_mm)
        self.cal_z_down.setValue(m.z_pen_down_mm)
        self.cal_paper_thick.setValue(m.paper_thickness_mm)
        self.cal_test_speed.setValue(m.writing_speed_mm_min)

        self.paper_surface_widget.refresh()
        mid = self.container.active_state.active_machine_id
        if mid is not None:
            recs = self.container.repo.list_calibration_records(mid)
            if recs:
                r0 = recs[0]
                self.history_label.setText(
                    f"{r0.operation_name} | Verified={r0.verified_by_user} | "
                    f"Z_up={r0.z_pen_up_mm:.2f}, Z_down={r0.z_pen_down_mm:.2f}"
                )
            else:
                self.history_label.setText("No physical calibration recorded yet.")

    def _show_op(self, op: CalibrationOperationResult) -> None:
        self._last_op = op
        notes = "\n".join(f"• {n}" for n in op.safety_notes)
        self.safety_label.setText(f"{op.operation_name}: {op.description}\n{notes}")
        self.gcode_preview.setPlainText(op.gcode_text)

    def _run_op(self, builder) -> None:
        m = self.container.active_state.active_machine
        if m is None:
            return
        try:
            self._show_op(builder(m))
        except Exception as exc:
            QMessageBox.critical(self, "Calibration Error", str(exc))

    def _open_paper_surface_wizard(self) -> None:
        wiz = PaperSurfaceZCalibrationWizard(self.container, self)
        if wiz.exec() == wiz.DialogCode.Accepted:
            self.on_activated()
            self.state_changed.emit()

    def _op_home(self) -> None:
        m = self.container.active_state.active_machine
        allowed, msg = confirm_bare_bed_homing_clearance(self, m)
        if not allowed:
            self.status_message.emit(msg)
            return
        self._run_op(lambda mach: self.container.calibration_service.generate_home_axes(mach, notebook_installed=False))

    def _op_origin(self) -> None:
        self._run_op(self.container.calibration_service.generate_origin_check)

    def _op_xy_test(self) -> None:
        self._run_op(self.container.calibration_service.generate_xy_boundary_test)

    def _op_z_up(self) -> None:
        self._run_op(lambda m: self.container.calibration_service.generate_z_pen_test(m, test_contact=False))

    def _op_z_down(self) -> None:
        self._run_op(lambda m: self.container.calibration_service.generate_z_pen_test(m, test_contact=True))

    def _op_contact(self) -> None:
        self._run_op(lambda m: self.container.calibration_service.generate_z_pen_test(m, test_contact=True))

    def _op_pressure(self) -> None:
        self._run_op(lambda m: self.container.calibration_service.generate_calibration_pattern(m))

    def _op_speed(self) -> None:
        spd = self.cal_test_speed.value()
        self._run_op(lambda m: self.container.calibration_service.generate_calibration_pattern(m, test_speed_mm_min=spd))

    def _op_pattern(self) -> None:
        m = self.container.active_state.active_machine
        if m and m.paper_surface.is_raised_surface_active() and m.paper_surface.is_calibrated:
            self._run_op(self.container.calibration_service.generate_safe_small_calibration_pattern)
        else:
            self._run_op(lambda mach: self.container.calibration_service.generate_calibration_pattern(mach))

    def _export_calibration_gcode(self) -> None:
        if self._last_op is None:
            QMessageBox.warning(self, "Nothing Generated", "Select a calibration operation first.")
            return
        m = self.container.active_state.active_machine
        if m:
            rep = self.container.gcode_validator.validate(self._last_op.gcode_text, m)
            if not rep.is_valid:
                msg = "\n".join(e.message for e in rep.errors)
                QMessageBox.critical(self, "Validation Blocked Export", msg)
                return

        out_str, _ = QFileDialog.getSaveFileName(
            self,
            "Export Calibration G-Code",
            str(self.container.config.projects_dir / "calibration_test.gcode"),
            "G-Code Files (*.gcode)",
        )
        if not out_str:
            return
        atomic_write_text(Path(out_str), self._last_op.gcode_text)
        self.status_message.emit(f"Exported calibration G-code to {Path(out_str).name}")

    def _save_calibration_record(self) -> None:
        m = self.container.active_state.active_machine
        if m is None:
            return
        try:
            updated = m.model_copy(
                update={
                    "origin_x_mm": self.cal_origin_x.value(),
                    "origin_y_mm": self.cal_origin_y.value(),
                    "z_pen_up_mm": self.cal_z_up.value(),
                    "z_pen_down_mm": self.cal_z_down.value(),
                    "paper_thickness_mm": self.cal_paper_thick.value(),
                    "writing_speed_mm_min": self.cal_test_speed.value(),
                    "is_calibrated": self.cb_verified.isChecked(),
                }
            )
            updated.effective_z_pen_down()
        except Exception as exc:
            QMessageBox.critical(self, "Invalid Calibration Values", str(exc))
            return

        mid = self.container.save_machine_profile(updated)
        self.container.repo.add_calibration_record(
            machine_id=mid,
            operation_name=self._last_op.operation_name if self._last_op else "Manual Entry",
            origin_x_mm=updated.origin_x_mm,
            origin_y_mm=updated.origin_y_mm,
            z_pen_up_mm=updated.z_pen_up_mm,
            z_pen_down_mm=updated.z_pen_down_mm,
            paper_thickness_mm=updated.paper_thickness_mm,
            verified_by_user=self.cb_verified.isChecked(),
            notes=self.cal_notes.text().strip(),
        )
        self.state_changed.emit()
        self.on_activated()
        QMessageBox.information(
            self,
            "Calibration Saved",
            "Calibration values applied to active machine profile and recorded in SQLite.",
        )
