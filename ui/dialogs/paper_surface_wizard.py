"""8-Step Pen, Nozzle, and Paper-Surface Calibration Wizard for Anycubic Kobra 2 Neo."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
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
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.container import ServiceContainer
from core.printer.calibration import CalibrationOperationResult
from core.printer.machine_profile import MachineProfile
from core.security import atomic_write_text


class PaperSurfaceZCalibrationWizard(QDialog):
    """Guided 8-step Pen and Nozzle Calibration establishing bare-bed ref, surface Z, contact, >=10mm nozzle clearance, and pen-up."""

    def __init__(self, container: ServiceContainer, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.container = container
        self.setWindowTitle("Pen and Nozzle Calibration")
        self.resize(860, 720)

        m = container.active_state.active_machine or MachineProfile(name="Anycubic Kobra 2 Neo")
        self._base_machine = m
        self._working_cal = m.paper_surface.model_copy(deep=True)
        self._last_op: CalibrationOperationResult | None = None
        self.saved_machine: MachineProfile | None = None

        root = QVBoxLayout(self)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        self.step_title_lbl = QLabel("Step 1 of 8 — Remove Notebook & Obstructions")
        self.step_title_lbl.setObjectName("PageTitle")
        self.step_title_lbl.setStyleSheet("font-size: 16px; font-weight: 700;")
        hdr.addWidget(self.step_title_lbl, 1)
        root.addLayout(hdr)

        self.stack = QStackedWidget()
        self._build_step1_clear_bed()
        self._build_step2_bare_bed_home()
        self._build_step3_load_material()
        self._build_step4_measure_surface()
        self._build_step5_pen_tip_and_contact()
        self._build_step6_verify_nozzle_clearance()
        self._build_step7_verify_pen_up()
        self._build_step8_save()
        root.addWidget(self.stack, 1)

        code_box = QGroupBox("Step Calibration G-Code Preview & Export (Heaters 0°C OFF)")
        code_lay = QVBoxLayout(code_box)
        self.gcode_edit = QPlainTextEdit()
        self.gcode_edit.setReadOnly(True)
        self.gcode_edit.setMaximumHeight(120)
        code_lay.addWidget(self.gcode_edit)
        code_btns = QHBoxLayout()
        self.btn_export_step = QPushButton("Export Step G-Code...")
        self.btn_export_step.setProperty("secondary", True)
        self.btn_export_step.setEnabled(False)
        self.btn_export_step.clicked.connect(self._export_step_gcode)
        code_btns.addStretch()
        code_btns.addWidget(self.btn_export_step)
        code_lay.addLayout(code_btns)
        root.addWidget(code_box)

        nav = QHBoxLayout()
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setProperty("secondary", True)
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_back = QPushButton("← Back")
        self.btn_back.setProperty("secondary", True)
        self.btn_back.clicked.connect(self._go_back)

        self.btn_next = QPushButton("Next →")
        self.btn_next.clicked.connect(self._go_next)

        self.btn_save = QPushButton("Save Pen & Nozzle Calibration")
        self.btn_save.clicked.connect(self._save_calibration)

        nav.addWidget(self.btn_cancel)
        nav.addStretch()
        nav.addWidget(self.btn_back)
        nav.addWidget(self.btn_next)
        nav.addWidget(self.btn_save)
        root.addLayout(nav)

        self._update_step_chrome()

    def _build_step1_clear_bed(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        warn = QLabel(
            "STEP 1 — REMOVE NOTEBOOK AND OBSTRUCTIONS (HEATERS OFF 0°C):\n"
            "Remove the notebook and writing material before bare-bed Z homing and auto-leveling.\n\n"
            "• Verify both nozzle and bed heaters remain OFF (0°C).\n"
            "• Ensure the bare bed and inductive Z probe zone are clear of any notebook, plate, or clips."
        )
        warn.setWordWrap(True)
        warn.setStyleSheet(
            "background-color: #FEF3C7; color: #92400E; border: 1.5px solid #F59E0B; "
            "border-radius: 6px; padding: 10px 12px; font-weight: 600;"
        )
        lay.addWidget(warn)
        self.cb_bed_clear = QCheckBox(
            "I confirm the notebook, plate, clips, and Z-probe obstructions are REMOVED and heaters are OFF (0°C)."
        )
        self.cb_bed_clear.toggled.connect(self._update_step_chrome)
        lay.addWidget(self.cb_bed_clear)
        lay.addStretch()
        self.stack.addWidget(w)

    def _build_step2_bare_bed_home(self) -> None:
        w = QWidget()
        lay = QFormLayout(w)
        lay.addRow(
            QLabel(
                "Perform verified bare-bed homing (M104 S0, M140 S0, G28 X Y Z) and optional G29 auto-leveling "
                "with the pen raised above the probe so the bare-bed Z reference is established."
            )
        )
        self.cb_include_g29 = QCheckBox("Include bare-bed inductive auto-leveling (G29)")
        self.bare_bed_z_spin = self._spin(-5.0, 50.0, self._working_cal.bare_bed_z_reference_mm)
        btn_gen_home = QPushButton("Generate Bare-Bed Homing G-Code")
        btn_gen_home.setProperty("secondary", True)
        btn_gen_home.clicked.connect(self._gen_step2_gcode)

        self.cb_bare_ref_done = QCheckBox(
            "Bare-bed Z reference established cleanly and carriage raised high for loading material."
        )
        self.cb_bare_ref_done.setChecked(self._working_cal.bare_bed_reference_valid and not self._working_cal.coordinate_reference_lost)
        self.cb_bare_ref_done.toggled.connect(self._update_step_chrome)

        lay.addRow(self.cb_include_g29)
        lay.addRow("Bare-Bed Z Reference:", self.bare_bed_z_spin)
        lay.addRow(btn_gen_home)
        lay.addRow(self.cb_bare_ref_done)
        self.stack.addWidget(w)

    def _build_step3_load_material(self) -> None:
        w = QWidget()
        lay = QFormLayout(w)
        note = QLabel(
            "Install your physical writing plate, any spacers/mounting layers, and the notebook.\n"
            "Do NOT assume 14 mm is universal — enter actual measured component thicknesses for this project."
        )
        note.setWordWrap(True)
        lay.addRow(note)

        pc = self.container.active_state.page_config
        self.cb_nb_installed = QCheckBox("Raised notebook / writing stack is installed on bed")
        self.cb_nb_installed.setChecked(True)
        self.plate_thick_spin = self._spin(0.0, 40.0, self._working_cal.plate_thickness_mm)
        self.spacer_thick_spin = self._spin(0.0, 40.0, self._working_cal.spacer_thickness_mm)
        self.extra_height_spin = self._spin(0.0, 40.0, self._working_cal.additional_mounting_height_mm)
        self.nb_thick_spin = self._spin(0.0, 80.0, pc.notebook_thickness_mm or self._working_cal.notebook_thickness_mm or 14.0)
        self.est_stack_lbl = QLabel()

        for sp in (self.plate_thick_spin, self.spacer_thick_spin, self.extra_height_spin, self.nb_thick_spin):
            sp.valueChanged.connect(self._refresh_stack_estimate)
        self.cb_nb_installed.toggled.connect(self._refresh_stack_estimate)

        lay.addRow(self.cb_nb_installed)
        lay.addRow("Physical Plate Thickness:", self.plate_thick_spin)
        lay.addRow("Spacer Thickness:", self.spacer_thick_spin)
        lay.addRow("Additional Surface / Mounting Height:", self.extra_height_spin)
        lay.addRow(f"Notebook Thickness ({pc.preset}):", self.nb_thick_spin)
        lay.addRow("Estimated Stack Sum (Unverified):", self.est_stack_lbl)
        self._refresh_stack_estimate()
        self.stack.addWidget(w)

    def _build_step4_measure_surface(self) -> None:
        w = QWidget()
        lay = QFormLayout(w)
        note = QLabel(
            "Measure the actual paper writing surface height relative to your bare-bed Z reference (NO G28 Z).\n"
            "Do not assume the inductive probe can detect the top of paper."
        )
        note.setWordWrap(True)
        lay.addRow(note)

        btn_approach = QPushButton("Generate Surface Approach Move (NO G28 Z)")
        btn_approach.setProperty("secondary", True)
        btn_approach.clicked.connect(self._gen_step3_gcode)

        default_surf = self._working_cal.measured_paper_surface_z_mm
        if default_surf <= 0.1:
            default_surf = round(
                self.plate_thick_spin.value()
                + self.spacer_thick_spin.value()
                + self.extra_height_spin.value()
                + self.nb_thick_spin.value(),
                2,
            )
        self.measured_surface_spin = self._spin(0.0, 150.0, default_surf)
        self.measured_surface_spin.valueChanged.connect(self._sync_contact_suggestion)

        lay.addRow(btn_approach)
        lay.addRow("Measured Paper Surface Height (rel. Bed Ref):", self.measured_surface_spin)
        self.stack.addWidget(w)

    def _build_step5_pen_tip_and_contact(self) -> None:
        w = QWidget()
        lay = QFormLayout(w)
        note = QLabel(
            "Calibrate pen tip separation below the nozzle (default ~10.0 mm target), pen XY offsets relative to nozzle, "
            "and exact shared-carriage pen contact Z using slow low-force jogs."
        )
        note.setWordWrap(True)
        lay.addRow(note)

        self.mount_combo = QComboBox()
        self.mount_combo.addItems(["spring_loaded", "rigid"])
        self.mount_combo.setCurrentText(self._working_cal.pen_mount_type)
        self.mount_combo.currentTextChanged.connect(self._on_mount_type_changed)

        self.nozzle_pen_sep_spin = self._spin(0.0, 60.0, self._working_cal.nozzle_to_pen_z_offset_mm)
        self.nozzle_pen_sep_spin.valueChanged.connect(self._sync_contact_suggestion)

        self.tip_offset_spin = self._spin(-50.0, 50.0, self._working_cal.pen_tip_offset_mm)
        self.tip_offset_spin.valueChanged.connect(self._sync_contact_suggestion)

        self.pen_off_x_spin = self._spin(-150.0, 150.0, self._base_machine.pen_offset_x_mm)
        self.pen_off_y_spin = self._spin(-150.0, 150.0, self._base_machine.pen_offset_y_mm)

        default_contact = (
            self._working_cal.pen_contact_z_mm
            if self._working_cal.is_calibrated
            else self.measured_surface_spin.value() + self.nozzle_pen_sep_spin.value() + self.tip_offset_spin.value()
        )
        self.contact_z_spin = self._spin(0.0, 200.0, default_contact)
        self.contact_offset_spin = self._spin(-2.0, 5.0, self._working_cal.pen_down_contact_offset_mm)

        jog_row = QHBoxLayout()
        for delta in (-0.5, -0.1, +0.1, +1.0):
            jb = QPushButton(f"{delta:+.1f} mm")
            jb.setProperty("secondary", True)
            jb.clicked.connect(lambda _=False, d=delta: self._jog_contact(d))
            jog_row.addWidget(jb)

        btn_contact_test = QPushButton("Generate Low-Force Pen Contact Test G-Code (<=240 mm/min)")
        btn_contact_test.setProperty("secondary", True)
        btn_contact_test.clicked.connect(self._gen_step4_gcode)

        lay.addRow("Pen Mount Mechanism:", self.mount_combo)
        lay.addRow("Pen-to-Nozzle Vertical Separation:", self.nozzle_pen_sep_spin)
        lay.addRow("Fine Pen Tip Offset:", self.tip_offset_spin)
        lay.addRow("Pen Mount X Offset (rel. Nozzle):", self.pen_off_x_spin)
        lay.addRow("Pen Mount Y Offset (rel. Nozzle):", self.pen_off_y_spin)
        lay.addRow("Calibrated Carriage Pen Contact Z:", self.contact_z_spin)
        lay.addRow("Careful Contact Jog:", jog_row)
        lay.addRow("Pen-Down Contact / Spring Offset:", self.contact_offset_spin)
        lay.addRow(btn_contact_test)
        self.stack.addWidget(w)

    def _build_step6_verify_nozzle_clearance(self) -> None:
        w = QWidget()
        lay = QFormLayout(w)
        note = QLabel(
            "MANDATORY NOZZLE CLEARANCE VERIFICATION:\n"
            "Because pen and nozzle share the Z carriage, the nozzle MUST stay >= 10.0 mm above the paper "
            "and clear any clips/bindings while the pen touches the paper."
        )
        note.setWordWrap(True)
        lay.addRow(note)

        self.min_nozzle_clr_spin = self._spin(5.0, 40.0, self._working_cal.min_nozzle_clearance_mm)
        self.nozzle_clr_status_lbl = QLabel()
        self.nozzle_clr_status_lbl.setWordWrap(True)
        self.cb_nozzle_verified = QCheckBox(
            "I physically verified the nozzle tip remains >= 10.0 mm above the notebook at Pen-Down contact."
        )
        self.cb_nozzle_verified.toggled.connect(self._update_step_chrome)
        self.min_nozzle_clr_spin.valueChanged.connect(self._refresh_nozzle_clearance_label)

        lay.addRow("Required Min Nozzle-to-Paper Clearance:", self.min_nozzle_clr_spin)
        lay.addRow("Calculated Nozzle Clearance Check:", self.nozzle_clr_status_lbl)
        lay.addRow(self.cb_nozzle_verified)
        self._refresh_nozzle_clearance_label()
        self.stack.addWidget(w)

    def _build_step7_verify_pen_up(self) -> None:
        w = QWidget()
        lay = QFormLayout(w)
        lay.addRow(
            QLabel("Determine Pen-Up travel Z and high Safe Travel Z clearing notebook edges, spine, and clips.")
        )
        self.pen_up_z_spin = self._spin(0.5, 220.0, max(self._working_cal.pen_up_z_mm, self.contact_z_spin.value() + 5.0))
        self.safe_travel_z_spin = self._spin(2.0, 240.0, max(self._working_cal.safe_travel_z_mm, self.pen_up_z_spin.value() + 7.0))
        self.clearance_lbl = QLabel()
        self.pen_up_z_spin.valueChanged.connect(self._refresh_clearance_label)
        self.safe_travel_z_spin.valueChanged.connect(self._refresh_clearance_label)

        self.cb_allow_xy_home = QCheckBox(
            "Verified X/Y homing path clears pen mount & notebook (G28 X Y only; G28 Z stays BLOCKED)"
        )
        self.cb_allow_xy_home.setChecked(self._working_cal.allow_xy_homing_with_notebook)

        btn_dry_run = QPushButton("Generate Non-Writing Pen-Up Perimeter Clearance Check")
        btn_dry_run.setProperty("secondary", True)
        btn_dry_run.clicked.connect(self._gen_step5_gcode)

        self.cb_clearance_verified = QCheckBox(
            "I physically verified Pen-Up and Safe Travel heights clear the notebook, clips, and obstacles."
        )
        self.cb_clearance_verified.toggled.connect(self._update_step_chrome)

        lay.addRow("Pen-Up Clearance Z:", self.pen_up_z_spin)
        lay.addRow("Safe Travel Z:", self.safe_travel_z_spin)
        lay.addRow("Derived Clearances:", self.clearance_lbl)
        lay.addRow(self.cb_allow_xy_home)
        lay.addRow(btn_dry_run)
        lay.addRow(self.cb_clearance_verified)
        self._refresh_clearance_label()
        self.stack.addWidget(w)

    def _build_step8_save(self) -> None:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.summary_lbl = QLabel()
        self.summary_lbl.setWordWrap(True)
        lay.addWidget(self.summary_lbl)

        self.notes_edit = QLineEdit()
        self.notes_edit.setPlaceholderText("e.g., 14mm notebook + 2mm plate, nozzle 10.5mm above paper")
        lay.addWidget(QLabel("Calibration Notes:"))
        lay.addWidget(self.notes_edit)

        self.cb_final_confirm = QCheckBox(
            "I explicitly confirm these Pen, Nozzle & Paper Surface calibration values for my printer."
        )
        self.cb_final_confirm.toggled.connect(self._update_step_chrome)
        lay.addWidget(self.cb_final_confirm)
        lay.addStretch()
        self.stack.addWidget(w)

    # --- Helpers ---
    def _spin(self, lo: float, hi: float, val: float) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(2)
        s.setSingleStep(0.5)
        s.setValue(val)
        s.setSuffix(" mm")
        return s

    def _refresh_stack_estimate(self) -> None:
        nb = self.nb_thick_spin.value() if self.cb_nb_installed.isChecked() else 0.0
        est = (
            self.plate_thick_spin.value()
            + self.spacer_thick_spin.value()
            + self.extra_height_spin.value()
            + nb
        )
        self.est_stack_lbl.setText(f"{est:.2f} mm above bare bed (initial estimate — verify in Step 4)")

    def _sync_contact_suggestion(self) -> None:
        if hasattr(self, "contact_z_spin"):
            sugg = max(
                0.0,
                self.measured_surface_spin.value()
                + self.nozzle_pen_sep_spin.value()
                + self.tip_offset_spin.value(),
            )
            if self.contact_z_spin.value() < sugg - 1.0:
                self.contact_z_spin.setValue(sugg)

    def _on_mount_type_changed(self, mount: str) -> None:
        if mount == "rigid":
            self.contact_offset_spin.setRange(-0.25, 5.0)
            if self.contact_offset_spin.value() < -0.25:
                self.contact_offset_spin.setValue(0.0)
        else:
            self.contact_offset_spin.setRange(-self._working_cal.max_pen_compression_mm, 5.0)

    def _jog_contact(self, delta: float) -> None:
        mount = self.mount_combo.currentText()
        allowance = 0.25 if mount == "rigid" else self._working_cal.max_pen_compression_mm
        min_nozzle = self.measured_surface_spin.value() + self.min_nozzle_clr_spin.value()
        safe_floor = max(
            0.0,
            min_nozzle,
            self.measured_surface_spin.value() + self.nozzle_pen_sep_spin.value() + self.tip_offset_spin.value() - allowance,
        )
        cand = self.contact_z_spin.value() + delta
        if cand < safe_floor:
            QMessageBox.warning(
                self,
                "Safe Contact / Nozzle Floor Reached",
                f"Cannot jog below {safe_floor:.2f} mm (enforces {mount} limit and >= {self.min_nozzle_clr_spin.value():.1f} mm nozzle clearance).",
            )
            return
        self.contact_z_spin.setValue(cand)

    def _refresh_nozzle_clearance_label(self) -> None:
        eff_down = self.contact_z_spin.value() + self.contact_offset_spin.value()
        nozzle_z = eff_down - self.bare_bed_z_spin.value()
        clr = nozzle_z - self.measured_surface_spin.value()
        req = self.min_nozzle_clr_spin.value()
        if clr >= req - 0.05:
            self.nozzle_clr_status_lbl.setStyleSheet("color: #203328; font-weight: 700;")
            self.nozzle_clr_status_lbl.setText(
                f"PASS — Nozzle Z={nozzle_z:.2f} mm sits {clr:.2f} mm above paper surface (required >= {req:.1f} mm)."
            )
        else:
            self.nozzle_clr_status_lbl.setStyleSheet("color: #991B1B; font-weight: 700;")
            self.nozzle_clr_status_lbl.setText(
                f"FAIL — Nozzle clearance ({clr:.2f} mm) is below required {req:.1f} mm! Increase pen protrusion or Contact Z."
            )

    def _refresh_clearance_label(self) -> None:
        eff_down = self.contact_z_spin.value() + self.contact_offset_spin.value()
        up_clr = self.pen_up_z_spin.value() - eff_down
        safe_clr = self.safe_travel_z_spin.value() - eff_down
        self.clearance_lbl.setText(
            f"Pen-Up Clearance = {up_clr:.2f} mm above contact | Safe Travel = {safe_clr:.2f} mm above contact"
        )

    def _show_op(self, op: CalibrationOperationResult) -> None:
        self._last_op = op
        self.gcode_edit.setPlainText(op.gcode_text)
        self.btn_export_step.setEnabled(True)

    def _gen_step2_gcode(self) -> None:
        try:
            op = self.container.calibration_service.generate_bare_bed_home_and_level(
                self._base_machine,
                notebook_removed_confirmed=self.cb_bed_clear.isChecked(),
                include_auto_level=self.cb_include_g29.isChecked(),
            )
            self._show_op(op)
        except Exception as exc:
            QMessageBox.critical(self, "Blocked Homing Operation", str(exc))

    def _gen_step3_gcode(self) -> None:
        est = (
            self.plate_thick_spin.value()
            + self.spacer_thick_spin.value()
            + self.extra_height_spin.value()
            + (self.nb_thick_spin.value() if self.cb_nb_installed.isChecked() else 0.0)
        )
        op = self.container.calibration_service.generate_surface_measurement_move(
            self._base_machine,
            estimated_stack_mm=est,
        )
        self._show_op(op)

    def _gen_step4_gcode(self) -> None:
        try:
            op = self.container.calibration_service.generate_pen_contact_jog_move(
                self._base_machine,
                target_z_mm=self.contact_z_spin.value() + self.contact_offset_spin.value(),
                measured_surface_z_mm=self.measured_surface_spin.value(),
                pen_tip_offset_mm=self.nozzle_pen_sep_spin.value() + self.tip_offset_spin.value(),
                pen_mount_type=self.mount_combo.currentText(),  # type: ignore[arg-type]
                max_compression_mm=self._working_cal.max_pen_compression_mm,
            )
            self._show_op(op)
        except Exception as exc:
            QMessageBox.critical(self, "Unsafe Pen Contact Jog", str(exc))

    def _gen_step5_gcode(self) -> None:
        try:
            op = self.container.calibration_service.generate_pen_up_clearance_check(
                self._base_machine,
                pen_contact_z_mm=self.contact_z_spin.value() + self.contact_offset_spin.value(),
                pen_up_z_mm=self.pen_up_z_spin.value(),
                safe_travel_z_mm=self.safe_travel_z_spin.value(),
            )
            self._show_op(op)
        except Exception as exc:
            QMessageBox.critical(self, "Insufficient Clearance", str(exc))

    def _export_step_gcode(self) -> None:
        if self._last_op is None:
            return
        out_str, _ = QFileDialog.getSaveFileName(
            self,
            "Export Calibration Step G-Code",
            str(self.container.config.projects_dir / "pen_nozzle_calibration_step.gcode"),
            "G-Code Files (*.gcode)",
        )
        if not out_str:
            return
        atomic_write_text(Path(out_str), self._last_op.gcode_text)

    def _update_step_chrome(self) -> None:
        idx = self.stack.currentIndex()
        titles = [
            "Step 1 of 8 — Remove Notebook & Obstructions (Heaters 0°C)",
            "Step 2 of 8 — Bare-Bed Homing & Auto-Leveling",
            "Step 3 of 8 — Install Physical Plate, Spacers & Notebook",
            "Step 4 of 8 — Measure Paper Surface Height",
            "Step 5 of 8 — Calibrate Pen Tip, Offsets & Contact Z",
            "Step 6 of 8 — Verify 10 mm Nozzle-to-Paper Clearance",
            "Step 7 of 8 — Verify Pen-Up & Safe Travel Clearance",
            "Step 8 of 8 — Confirm & Save Pen & Nozzle Calibration",
        ]
        self.step_title_lbl.setText(titles[idx])
        self.btn_back.setEnabled(idx > 0)
        self.btn_next.setVisible(idx < 7)
        self.btn_save.setVisible(idx == 7)

        if idx == 0:
            self.btn_next.setEnabled(self.cb_bed_clear.isChecked())
        elif idx == 1:
            self.btn_next.setEnabled(self.cb_bare_ref_done.isChecked())
        elif idx == 5:
            self._refresh_nozzle_clearance_label()
            eff_down = self.contact_z_spin.value() + self.contact_offset_spin.value()
            clr = (eff_down - self.bare_bed_z_spin.value()) - self.measured_surface_spin.value()
            self.btn_next.setEnabled(self.cb_nozzle_verified.isChecked() and clr >= self.min_nozzle_clr_spin.value() - 0.05)
        elif idx == 6:
            self.btn_next.setEnabled(self.cb_clearance_verified.isChecked())
        else:
            self.btn_next.setEnabled(True)

        if idx == 7:
            self.btn_save.setEnabled(self.cb_final_confirm.isChecked())
            self._populate_summary()

    def _go_back(self) -> None:
        idx = self.stack.currentIndex()
        if idx > 0:
            self.stack.setCurrentIndex(idx - 1)
            self._update_step_chrome()

    def _go_next(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 1:
            self._working_cal.bare_bed_z_reference_mm = self.bare_bed_z_spin.value()
            self._working_cal.bare_bed_reference_valid = self.cb_bare_ref_done.isChecked()
            self._working_cal.coordinate_reference_lost = False
        elif idx == 2:
            est = (
                self.plate_thick_spin.value()
                + self.spacer_thick_spin.value()
                + self.extra_height_spin.value()
                + (self.nb_thick_spin.value() if self.cb_nb_installed.isChecked() else 0.0)
            )
            if self.measured_surface_spin.value() <= 0.1 and est > 0.1:
                self.measured_surface_spin.setValue(est)
        elif idx == 3:
            self._sync_contact_suggestion()
        elif idx == 4:
            self._refresh_nozzle_clearance_label()
        elif idx == 5:
            if self.pen_up_z_spin.value() < self.contact_z_spin.value() + 2.0:
                self.pen_up_z_spin.setValue(self.contact_z_spin.value() + 5.0)
            if self.safe_travel_z_spin.value() < self.pen_up_z_spin.value():
                self.safe_travel_z_spin.setValue(self.pen_up_z_spin.value() + 7.0)
            self._refresh_clearance_label()

        if idx < 7:
            self.stack.setCurrentIndex(idx + 1)
            self._update_step_chrome()

    def _populate_summary(self) -> None:
        eff_down = self.contact_z_spin.value() + self.contact_offset_spin.value()
        nozzle_z = eff_down - self.bare_bed_z_spin.value()
        clr = nozzle_z - self.measured_surface_spin.value()
        self.summary_lbl.setText(
            f"<b>Printer:</b> {self._base_machine.model_name} (v{self._base_machine.profile_version}) | "
            f"<b>Heaters:</b> Nozzle 0°C, Bed 0°C<br>"
            f"<b>Bare-Bed Z Ref:</b> {self.bare_bed_z_spin.value():.2f} mm | "
            f"<b>Notebook:</b> {self.nb_thick_spin.value():.2f} mm ({'Installed' if self.cb_nb_installed.isChecked() else 'Flat'})<br>"
            f"<b>Plate / Spacer / Extra:</b> {self.plate_thick_spin.value():.2f} / "
            f"{self.spacer_thick_spin.value():.2f} / {self.extra_height_spin.value():.2f} mm | "
            f"<b>Measured Surface Z:</b> {self.measured_surface_spin.value():.2f} mm<br>"
            f"<b>Pen XY Offsets:</b> ({self.pen_off_x_spin.value():.1f}, {self.pen_off_y_spin.value():.1f}) mm | "
            f"<b>Pen Contact Z / Eff. Pen-Down:</b> {self.contact_z_spin.value():.2f} / <b>{eff_down:.2f} mm</b><br>"
            f"<b>Nozzle Tip Z at Contact:</b> {nozzle_z:.2f} mm | "
            f"<b>Nozzle-to-Paper Clearance:</b> <b>{clr:.2f} mm</b> (min {self.min_nozzle_clr_spin.value():.1f} mm)<br>"
            f"<b>Pen-Up Z:</b> <b>{self.pen_up_z_spin.value():.2f} mm</b> | "
            f"<b>Safe Travel Z:</b> <b>{self.safe_travel_z_spin.value():.2f} mm</b>"
        )

    def _save_calibration(self) -> None:
        try:
            self._working_cal.bare_bed_z_reference_mm = self.bare_bed_z_spin.value()
            self._working_cal.bare_bed_reference_valid = self.cb_bare_ref_done.isChecked()
            self._working_cal.coordinate_reference_lost = False
            pc = self.container.active_state.page_config
            saved_cal = self._working_cal.save_verified_calibration(
                bare_bed_z_reference_mm=self.bare_bed_z_spin.value(),
                plate_thickness_mm=self.plate_thick_spin.value(),
                spacer_thickness_mm=self.spacer_thick_spin.value(),
                additional_mounting_height_mm=self.extra_height_spin.value(),
                notebook_thickness_mm=self.nb_thick_spin.value(),
                notebook_installed=self.cb_nb_installed.isChecked(),
                measured_paper_surface_z_mm=self.measured_surface_spin.value(),
                nozzle_to_pen_z_offset_mm=self.nozzle_pen_sep_spin.value(),
                pen_tip_offset_mm=self.tip_offset_spin.value(),
                pen_contact_z_mm=self.contact_z_spin.value(),
                pen_down_contact_offset_mm=self.contact_offset_spin.value(),
                pen_up_z_mm=self.pen_up_z_spin.value(),
                safe_travel_z_mm=self.safe_travel_z_spin.value(),
                min_nozzle_clearance_mm=self.min_nozzle_clr_spin.value(),
                enforce_nozzle_clearance=True,
                pen_mount_type=self.mount_combo.currentText(),  # type: ignore[arg-type]
                allow_xy_homing_with_notebook=self.cb_allow_xy_home.isChecked(),
                notebook_preset_name=pc.preset,
                notes=self.notes_edit.text().strip(),
            )
            eff_down = saved_cal.effective_pen_down_z()
            eff_up = saved_cal.effective_pen_up_z()
            eff_safe = saved_cal.effective_safe_travel_z()
            updated_machine = self._base_machine.model_copy(
                update={
                    "is_calibrated": True,
                    "pen_offset_x_mm": self.pen_off_x_spin.value(),
                    "pen_offset_y_mm": self.pen_off_y_spin.value(),
                    "pen_offset_z_mm": -abs(self.nozzle_pen_sep_spin.value()),
                    "paper_surface_reference_mm": self.bare_bed_z_spin.value(),
                    "paper_surface": saved_cal,
                    "z_pen_down_mm": eff_down,
                    "z_pen_up_mm": eff_up,
                    "safe_z_mm": eff_safe,
                    "paper_thickness_mm": 0.1,
                    "z_offset_adjustment_mm": 0.0,
                }
            )
            mid = self.container.save_machine_profile(updated_machine)
            # Sync project PageConfig notebook thickness cleanly
            new_thm = dict(pc.per_preset_thickness_mm)
            new_thm[pc.preset] = self.nb_thick_spin.value()
            self.container.active_state.page_config = pc.model_copy(
                update={
                    "notebook_thickness_mm": self.nb_thick_spin.value(),
                    "per_preset_thickness_mm": new_thm,
                }
            )
            self.container.repo.add_calibration_record(
                machine_id=mid,
                operation_name="Pen & Nozzle Calibration",
                origin_x_mm=updated_machine.origin_x_mm,
                origin_y_mm=updated_machine.origin_y_mm,
                z_pen_up_mm=eff_up,
                z_pen_down_mm=eff_down,
                paper_thickness_mm=saved_cal.measured_paper_surface_z_mm,
                verified_by_user=True,
                notes=saved_cal.notes or f"Notebook {saved_cal.notebook_thickness_mm:.1f}mm | NozzleClr {saved_cal.nozzle_clearance_over_paper_at_pen_down_mm():.1f}mm",
            )
            self.container.active_state.mark_gcode_outdated("Pen & Nozzle Calibration updated.")
            self.saved_machine = updated_machine
            self.accept()
        except Exception as exc:
            QMessageBox.critical(self, "Cannot Save Calibration", str(exc))
