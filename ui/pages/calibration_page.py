"""Page 9: Manual Calibration — signed pen offsets, paper surface ref, Z heights, and manual test positions."""

from __future__ import annotations

from datetime import datetime, timezone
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
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.container import ServiceContainer
from core.geometry.transforms import (
    NOMINAL_PEN_OFFSET_X_MM,
    NOMINAL_PEN_OFFSET_Y_MM,
    NOMINAL_PEN_OFFSET_Z_MM,
)
from core.printer.calibration import CalibrationOperationResult
from core.security import atomic_write_text
from ui.dialogs.confirm_dialog import confirm_bare_bed_homing_clearance
from ui.dialogs.paper_surface_wizard import PaperSurfaceZCalibrationWizard
from ui.pages.base_page import BasePage
from ui.widgets.paper_surface_safety_widget import PaperSurfaceSafetyWidget


class CalibrationPage(BasePage):
    page_key = "calibration"
    page_title = "Manual Calibration"
    page_subtitle = (
        "One-time hardware verification: verify side-mounted pen XY/Z offsets (~10 mm nominal), "
        "nozzle clearance, and firmware pause/resume (not required during normal document printing)"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)
        self._syncing = False
        self._last_op: CalibrationOperationResult | None = None

        self.wizard_btn = QPushButton("Guided Step Wizard...")
        self.wizard_btn.setProperty("secondary", True)
        self.wizard_btn.setToolTip("Optional guided calibration dialog (manual entry below does not require Z-probing).")
        self.wizard_btn.clicked.connect(self._open_paper_surface_wizard)

        export_btn = QPushButton("Export Selected Test G-Code")
        export_btn.setProperty("secondary", True)
        export_btn.clicked.connect(self._export_calibration_gcode)

        self.header_actions.addWidget(self.wizard_btn)
        self.header_actions.addWidget(export_btn)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        root_content = QWidget()
        root_col = QVBoxLayout(root_content)
        root_col.setSpacing(12)

        info_banner = QLabel(
            "MANUAL CALIBRATION WORKFLOW (No Automatic Z-Probe / G29 Required):  "
            "Measure pen-to-nozzle offsets (nominal X=+65.0, Y=0.0, Z=-10.0 mm), place your notebook "
            "on the bed, verify pen-down contact leaves the nozzle >= 10 mm above the paper, set "
            "Pen-Up & Safe Travel heights, and save."
        )
        info_banner.setWordWrap(True)
        root_col.addWidget(info_banner)

        body = QHBoxLayout()
        body.setSpacing(14)

        # Left column: Manual Calibration Form (all required fields + live clearance check)
        rec_box = QGroupBox("1. Manual Offsets, Heights & Notebook Compensation")
        form = QFormLayout(rec_box)
        form.setVerticalSpacing(8)
        form.setHorizontalSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.cal_off_x = self._spin(-150.0, 150.0, NOMINAL_PEN_OFFSET_X_MM, " mm", decimals=2, step=0.5)
        self.cal_off_x.setToolTip("Pen tip X minus Nozzle tip X (+65.0 mm nominal = 65 mm right of nozzle).")
        self.cal_off_y = self._spin(-150.0, 150.0, NOMINAL_PEN_OFFSET_Y_MM, " mm", decimals=2, step=0.5)
        self.cal_off_y.setToolTip("Pen tip Y minus Nozzle tip Y (0.0 mm nominal).")
        self.cal_off_z = self._spin(-60.0, 60.0, NOMINAL_PEN_OFFSET_Z_MM, " mm", decimals=2, step=0.5)
        self.cal_off_z.setToolTip("Pen tip Z minus Nozzle tip Z (-10.0 mm nominal = pen sits 10 mm BELOW nozzle).")

        self.cal_surface_ref = self._spin(-5.0, 150.0, 0.0, " mm", decimals=2, step=0.5)
        self.cal_surface_ref.setToolTip("Measured reference height of empty bed/plate before adding notebook.")
        self.cal_nb_thick = self._spin(0.0, 80.0, 14.0, " mm", decimals=2, step=0.5)
        self.cal_plate_thick = self._spin(0.0, 40.0, 0.0, " mm", decimals=2, step=0.5)

        self.cal_z_down = self._spin(0.0, 200.0, 24.0, " mm", decimals=2, step=0.25)
        self.cal_z_down.setToolTip("Carriage Z coordinate where pen tip gently contacts paper.")
        self.cal_z_up = self._spin(0.5, 220.0, 29.0, " mm", decimals=2, step=0.5)
        self.cal_z_up.setToolTip("Carriage Z coordinate lifting pen >= 2 mm cleanly above writing surface.")
        self.cal_safe_z = self._spin(2.0, 240.0, 36.0, " mm", decimals=2, step=0.5)
        self.cal_safe_z.setToolTip("Safe rapid travel height clearing clips, notebook bindings, and mounts.")

        self.cal_origin_x = self._spin(0.0, 500.0, 75.0, " mm", decimals=1, step=1.0)
        self.cal_origin_y = self._spin(0.0, 500.0, 10.0, " mm", decimals=1, step=1.0)
        self.cal_test_speed = self._spin(120.0, 9000.0, 1500.0, " mm/min", decimals=0, step=100.0)

        self.cb_notebook_installed = QCheckBox("Notebook is placed on bed during this calibration")
        self.cb_notebook_installed.setChecked(True)
        self.cal_notes = QLineEdit()
        self.cal_notes.setPlaceholderText("e.g., Side clamp verified right +65 mm, 14 mm notebook, gel pen")
        self.cb_verified = QCheckBox("I physically verified offsets, clearances, and Z heights")

        self.live_clearance_lbl = QLabel("-")
        self.live_clearance_lbl.setWordWrap(True)
        self.live_delta_lbl = QLabel("-")
        self.live_delta_lbl.setWordWrap(True)

        form.addRow("Nozzle-to-Pen X Offset:", self.cal_off_x)
        form.addRow("Nozzle-to-Pen Y Offset:", self.cal_off_y)
        form.addRow("Nozzle-to-Pen Z Offset:", self.cal_off_z)
        form.addRow("Paper Surface Reference:", self.cal_surface_ref)
        form.addRow("Notebook Thickness:", self.cal_nb_thick)
        form.addRow("Plate / Spacer Thickness:", self.cal_plate_thick)
        form.addRow("Pen-Down Position (Z):", self.cal_z_down)
        form.addRow("Pen-Up Position (Z):", self.cal_z_up)
        form.addRow("Safe Travel Height (Z):", self.cal_safe_z)
        form.addRow("Paper Origin X (Bed):", self.cal_origin_x)
        form.addRow("Paper Origin Y (Bed):", self.cal_origin_y)
        form.addRow("Test Speed:", self.cal_test_speed)
        form.addRow("Estimated Nozzle Clearance:", self.live_clearance_lbl)
        form.addRow("Delta vs Nominal:", self.live_delta_lbl)
        form.addRow("Notes:", self.cal_notes)
        form.addRow(self.cb_notebook_installed)
        form.addRow(self.cb_verified)

        save_cal_btn = QPushButton("Validate & Save Manual Calibration")
        save_cal_btn.clicked.connect(self._save_calibration_record)
        form.addRow(save_cal_btn)

        self.history_label = QLabel()
        self.history_label.setWordWrap(True)
        form.addRow("Latest Record:", self.history_label)
        body.addWidget(rec_box, 3)

        # Middle column: Safe Manual Test-Position Interface (never auto-plunges nozzle)
        mid_col = QVBoxLayout()
        ops_box = QGroupBox("2. Manual Test-Position Interface (Safe Dry-Run Moves)")
        ops_lay = QVBoxLayout(ops_box)
        ops_hint = QLabel(
            "Select a safe test move below to inspect coordinates & export a short test file. "
            "All moves transform pen target -> nozzle carriage using (pen - offset), omit heaters, "
            "and never execute automatic Z-probing."
        )
        ops_hint.setWordWrap(True)
        ops_lay.addWidget(ops_hint)

        ops = [
            ("Move Pen Above Paper Origin (Safe Z -> Pen-Up Z)", lambda: self._op_manual("paper_origin")),
            ("Move Pen Above Paper Center (Pen-Up Check)", lambda: self._op_manual("paper_center")),
            ("Dry-Run Paper Perimeter (Pen-Up Travel Only)", lambda: self._op_manual("perimeter_corners")),
            ("Check Pen-Up Clearance Over Binding/Clips", lambda: self._op_manual("pen_up_clearance")),
            ("Low-Force Test Pen Contact (Slow Z Check)", lambda: self._op_manual("pen_contact_jog")),
            ("Generate 30x30 mm Safe Test Square", lambda: self._op_manual("safe_small_pattern")),
            ("Test Firmware Pause / Resume Alignment (M25 / M0)", lambda: self._op_manual("pause_resume_test")),
            ("Optional Empty-Bed Home (Blocks if Notebook Installed)", self._op_home),
        ]
        for label, handler in ops:
            btn = QPushButton(label)
            btn.setProperty("secondary", True)
            btn.clicked.connect(handler)
            ops_lay.addWidget(btn)
        mid_col.addWidget(ops_box)

        code_box = QGroupBox("Generated Test-Position G-Code & Operator Instructions")
        code_lay = QVBoxLayout(code_box)
        self.safety_label = QLabel("Select a manual test position above.")
        self.safety_label.setWordWrap(True)
        self.gcode_preview = QPlainTextEdit()
        self.gcode_preview.setReadOnly(True)
        self.gcode_preview.setMinimumHeight(190)
        code_lay.addWidget(self.safety_label)
        code_lay.addWidget(self.gcode_preview, 1)
        mid_col.addWidget(code_box, 1)
        body.addLayout(mid_col, 3)

        # Right column: Live Paper & Nozzle Safety Summary Widget
        right_col = QVBoxLayout()
        self.paper_surface_widget = PaperSurfaceSafetyWidget(container)
        self.paper_surface_widget.calibration_changed.connect(self.on_activated)
        right_col.addWidget(self.paper_surface_widget)
        right_col.addStretch(1)
        body.addLayout(right_col, 2)

        root_col.addLayout(body, 1)
        scroll.setWidget(root_content)
        self.root_layout.addWidget(scroll, 1)

        for spin in (
            self.cal_off_x,
            self.cal_off_y,
            self.cal_off_z,
            self.cal_surface_ref,
            self.cal_nb_thick,
            self.cal_plate_thick,
            self.cal_z_down,
            self.cal_z_up,
            self.cal_safe_z,
        ):
            spin.valueChanged.connect(self._update_live_calculations)
        self.cb_notebook_installed.toggled.connect(self._update_live_calculations)

    def _spin(
        self, lo: float, hi: float, val: float, suffix: str, *, decimals: int = 2, step: float = 0.5
    ) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setSingleStep(step)
        s.setValue(val)
        s.setSuffix(suffix)
        s.setMinimumHeight(28)
        s.setMinimumWidth(145)
        return s

    def _update_live_calculations(self) -> None:
        if self._syncing:
            return
        surf_top = self.cal_surface_ref.value() + self.cal_plate_thick.value() + (
            self.cal_nb_thick.value() if self.cb_notebook_installed.isChecked() else 0.0
        )
        z_down = self.cal_z_down.value()
        nozzle_clr = z_down - surf_top
        ok_clr = nozzle_clr >= 9.95 and self.cal_off_z.value() < 0.0
        self.live_clearance_lbl.setText(
            f"{nozzle_clr:.2f} mm above paper top ({surf_top:.2f} mm) — "
            f"{'SAFE (>=10 mm target)' if ok_clr else 'TOO LOW / CHECK PEN Z OFFSET (<10 mm)'}"
        )
        self.live_clearance_lbl.setStyleSheet(
            "color: #2E7D4F; font-weight: 700;" if ok_clr else "color: #B93838; font-weight: 700;"
        )
        dx = self.cal_off_x.value() - NOMINAL_PEN_OFFSET_X_MM
        dy = self.cal_off_y.value() - NOMINAL_PEN_OFFSET_Y_MM
        dz = self.cal_off_z.value() - NOMINAL_PEN_OFFSET_Z_MM
        self.live_delta_lbl.setText(
            f"ΔX={dx:+.2f} mm, ΔY={dy:+.2f} mm, ΔZ={dz:+.2f} mm vs nominal (+65, 0, -10)"
        )

    def on_activated(self) -> None:
        m = self.container.active_state.active_machine
        if m is None:
            return
        ps = m.paper_surface
        self._syncing = True
        try:
            self.cal_off_x.setValue(m.pen_offset_x_mm)
            self.cal_off_y.setValue(m.pen_offset_y_mm)
            self.cal_off_z.setValue(m.pen_offset_z_mm)
            self.cal_surface_ref.setValue(m.paper_surface_reference_mm)
            self.cal_nb_thick.setValue(ps.notebook_thickness_mm)
            self.cal_plate_thick.setValue(ps.plate_thickness_mm + ps.spacer_thickness_mm)
            self.cal_z_down.setValue(ps.effective_pen_down_z() if ps.is_calibrated else m.z_pen_down_mm)
            self.cal_z_up.setValue(ps.effective_pen_up_z() if ps.is_calibrated else m.z_pen_up_mm)
            self.cal_safe_z.setValue(ps.effective_safe_travel_z() if ps.is_calibrated else m.safe_z_mm)
            self.cal_origin_x.setValue(m.origin_x_mm)
            self.cal_origin_y.setValue(m.origin_y_mm)
            self.cal_test_speed.setValue(m.writing_speed_mm_min)
            self.cb_notebook_installed.setChecked(ps.notebook_installed or ps.is_raised_surface_active())
            self.cb_verified.setChecked(bool(m.is_calibrated and ps.is_calibrated and ps.calibration_confirmed))
        finally:
            self._syncing = False
        self._update_live_calculations()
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
                self.history_label.setText("No manual calibration recorded yet.")

    def _show_op(self, op: CalibrationOperationResult) -> None:
        self._last_op = op
        notes = "\n".join(f"• {n}" for n in op.safety_notes)
        self.safety_label.setText(f"{op.operation_name}: {op.description}\n{notes}")
        self.gcode_preview.setPlainText(op.gcode_text)

    def _op_manual(self, pos: str) -> None:
        m = self.container.active_state.active_machine
        if m is None:
            return
        try:
            draft = self._build_draft_machine_unconfirmed()
            op = self.container.calibration_service.generate_manual_test_position(draft, pos)  # type: ignore[arg-type]
            self._show_op(op)
        except Exception as exc:
            QMessageBox.critical(self, "Unsafe Test Position Blocked", str(exc))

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
        try:
            self._show_op(self.container.calibration_service.generate_home_axes(m, notebook_installed=False))
        except Exception as exc:
            QMessageBox.critical(self, "Calibration Error", str(exc))

    def _export_calibration_gcode(self) -> None:
        if self._last_op is None:
            QMessageBox.warning(self, "Nothing Generated", "Select a manual test position first.")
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
            "Export Manual Test G-Code",
            str(self.container.config.projects_dir / "manual_calibration_test.gcode"),
            "G-Code Files (*.gcode)",
        )
        if not out_str:
            return
        atomic_write_text(Path(out_str), self._last_op.gcode_text)
        self.status_message.emit(f"Exported test G-code to {Path(out_str).name}")

    def _build_draft_machine_unconfirmed(self):
        m = self.container.active_state.active_machine
        if m is None:
            raise ValueError("No active machine profile.")
        ps_new = m.paper_surface.model_copy(
            update={
                "notebook_installed": self.cb_notebook_installed.isChecked(),
                "notebook_thickness_mm": self.cal_nb_thick.value(),
                "plate_thickness_mm": self.cal_plate_thick.value(),
                "paper_surface_reference_mm": self.cal_surface_ref.value(),
                "nozzle_to_pen_z_offset_mm": abs(self.cal_off_z.value()),
                "pen_contact_z_mm": self.cal_z_down.value(),
                "pen_up_z_mm": self.cal_z_up.value(),
                "safe_travel_z_mm": self.cal_safe_z.value(),
            }
        )
        return m.model_copy(
            update={
                "origin_x_mm": self.cal_origin_x.value(),
                "origin_y_mm": self.cal_origin_y.value(),
                "pen_offset_x_mm": self.cal_off_x.value(),
                "pen_offset_y_mm": self.cal_off_y.value(),
                "pen_offset_z_mm": self.cal_off_z.value(),
                "paper_surface_reference_mm": self.cal_surface_ref.value(),
                "z_pen_down_mm": self.cal_z_down.value(),
                "z_pen_up_mm": self.cal_z_up.value(),
                "safe_z_mm": self.cal_safe_z.value(),
                "writing_speed_mm_min": self.cal_test_speed.value(),
                "paper_surface": ps_new,
            }
        )

    def _save_calibration_record(self) -> None:
        m = self.container.active_state.active_machine
        if m is None:
            return
        if not self.cb_verified.isChecked():
            QMessageBox.warning(
                self,
                "Verification Required",
                "Confirm the checkbox 'I physically verified offsets, clearances, and Z heights' before saving.",
            )
            return
        try:
            ps_cal = m.paper_surface.save_manual_calibration(
                paper_surface_reference_mm=self.cal_surface_ref.value(),
                notebook_thickness_mm=self.cal_nb_thick.value(),
                plate_thickness_mm=self.cal_plate_thick.value(),
                spacer_thickness_mm=0.0,
                pen_offset_z_mm=self.cal_off_z.value(),
                pen_contact_z_mm=self.cal_z_down.value(),
                pen_up_z_mm=self.cal_z_up.value(),
                safe_travel_z_mm=self.cal_safe_z.value(),
                notebook_installed=self.cb_notebook_installed.isChecked(),
                notebook_preset_name=self.container.active_state.page_config.preset,
                notes=self.cal_notes.text().strip(),
            )
            updated = m.model_copy(
                update={
                    "origin_x_mm": self.cal_origin_x.value(),
                    "origin_y_mm": self.cal_origin_y.value(),
                    "pen_offset_x_mm": self.cal_off_x.value(),
                    "pen_offset_y_mm": self.cal_off_y.value(),
                    "pen_offset_z_mm": self.cal_off_z.value(),
                    "paper_surface_reference_mm": self.cal_surface_ref.value(),
                    "z_pen_up_mm": self.cal_z_up.value(),
                    "z_pen_down_mm": self.cal_z_down.value(),
                    "safe_z_mm": self.cal_safe_z.value(),
                    "writing_speed_mm_min": self.cal_test_speed.value(),
                    "paper_surface": ps_cal,
                    "is_calibrated": True,
                    "vertical_offset_verified": True,
                    "verified_at": datetime.now(timezone.utc).isoformat(),
                    "verification_notes": self.cal_notes.text().strip(),
                }
            )
            ok, errs = ps_cal.validate_calibration_state(
                max_z_mm=updated.max_z_mm,
                min_z_mm=updated.min_allowed_z_mm,
            )
            if not ok:
                raise ValueError("; ".join(errs))
        except Exception as exc:
            QMessageBox.critical(self, "Invalid Manual Calibration Values", str(exc))
            return

        mid = self.container.save_machine_profile(updated)
        self.container.repo.add_calibration_record(
            machine_id=mid,
            operation_name=self._last_op.operation_name if self._last_op else "Manual Calibration",
            origin_x_mm=updated.origin_x_mm,
            origin_y_mm=updated.origin_y_mm,
            z_pen_up_mm=updated.z_pen_up_mm,
            z_pen_down_mm=updated.z_pen_down_mm,
            paper_thickness_mm=updated.paper_thickness_mm,
            verified_by_user=True,
            notes=self.cal_notes.text().strip(),
        )
        self.state_changed.emit()
        self.on_activated()
        QMessageBox.information(
            self,
            "Manual Calibration Saved",
            "Signed pen XY/Z offsets and manual Z heights validated and saved to your machine profile.",
        )
