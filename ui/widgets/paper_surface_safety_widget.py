"""Dedicated 'Pen, Nozzle and Notebook Safety' panel with heater, thickness, clearance, and calibration status."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from app.container import ServiceContainer
from ui.dialogs.paper_surface_wizard import PaperSurfaceZCalibrationWizard


class PaperSurfaceSafetyWidget(QGroupBox):
    """Displays heater state (0C), notebook/plate/spacer thickness, nozzle clearance, and Z calibration status."""

    calibration_changed = Signal()

    def __init__(self, container: ServiceContainer, parent: QWidget | None = None) -> None:
        super().__init__("Pen, Nozzle and Notebook Safety", parent)
        self.container = container
        self._syncing = False

        form = QFormLayout(self)
        form.setVerticalSpacing(5)
        form.setHorizontalSpacing(14)

        self.danger_banner = QLabel()
        self.danger_banner.setWordWrap(True)
        self.danger_banner.setStyleSheet(
            "background-color: #FEE2E2; color: #991B1B; border: 1.5px solid #DC2626; "
            "border-radius: 6px; padding: 7px 10px; font-weight: 700;"
        )
        self.danger_banner.setVisible(False)
        form.addRow(self.danger_banner)

        self.cb_notebook_installed = QCheckBox("Notebook / Raised Material Currently Installed on Bed")
        self.cb_notebook_installed.toggled.connect(self._on_notebook_toggled)
        form.addRow(self.cb_notebook_installed)

        self.lbl_status = QLabel("Not calibrated")
        self.lbl_status.setStyleSheet("font-weight: 700;")
        self.lbl_heaters = QLabel("Nozzle: 0°C | Bed: 0°C (Zero heating commands emitted)")
        self.lbl_offsets = QLabel("-")
        self.lbl_notebook_thick = QLabel("-")
        self.lbl_plate_thick = QLabel("-")
        self.lbl_spacer_thick = QLabel("-")
        self.lbl_surface_z = QLabel("-")
        self.lbl_pen_nozzle_sep = QLabel("-")
        self.lbl_nozzle_clearance = QLabel("-")
        self.lbl_pen_down = QLabel("-")
        self.lbl_pen_up = QLabel("-")
        self.lbl_safe_z = QLabel("-")
        self.lbl_last_cal = QLabel("-")

        form.addRow("Calibration State:", self.lbl_status)
        form.addRow("Heater Targets:", self.lbl_heaters)
        form.addRow("Pen Offsets (vs Nozzle):", self.lbl_offsets)
        form.addRow("Notebook Thickness:", self.lbl_notebook_thick)
        form.addRow("Plate Thickness:", self.lbl_plate_thick)
        form.addRow("Spacer / Extra Thickness:", self.lbl_spacer_thick)
        form.addRow("Paper Surface Ref:", self.lbl_surface_z)
        form.addRow("Pen Extension Below Nozzle:", self.lbl_pen_nozzle_sep)
        form.addRow("Nozzle-to-Paper Clearance:", self.lbl_nozzle_clearance)
        form.addRow("Pen-Down Coordinate:", self.lbl_pen_down)
        form.addRow("Pen-Up Coordinate:", self.lbl_pen_up)
        form.addRow("Safe Travel Coordinate:", self.lbl_safe_z)
        form.addRow("Last Calibration Date:", self.lbl_last_cal)

        btn_row = QHBoxLayout()
        self.btn_wizard = QPushButton("Pen & Nozzle Calibration...")
        self.btn_wizard.clicked.connect(self.launch_wizard)

        self.btn_invalidate_ref = QPushButton("Invalidate Coord Reference")
        self.btn_invalidate_ref.setProperty("danger", True)
        self.btn_invalidate_ref.setToolTip(
            "Mark machine bare-bed Z reference as lost (e.g. after power cycle or moved gantry) "
            "and require safe recalibration before printing."
        )
        self.btn_invalidate_ref.clicked.connect(self.invalidate_reference)

        btn_row.addWidget(self.btn_wizard)
        btn_row.addWidget(self.btn_invalidate_ref)
        form.addRow(btn_row)

        self.refresh()

    def refresh(self) -> None:
        st = self.container.active_state
        m = st.active_machine
        if m is None:
            self.lbl_status.setText("Hardware execution blocked")
            self.danger_banner.setVisible(True)
            self.danger_banner.setText("WARNING: No printer profile active.")
            return

        ps = m.paper_surface
        self._syncing = True
        try:
            self.cb_notebook_installed.setChecked(ps.notebook_installed)
        finally:
            self._syncing = False

        gcode_valid = st.generated_gcode.validation_report.is_valid if st.generated_gcode else None
        status_label, status_detail = ps.status_summary(
            gcode_valid=gcode_valid,
            gcode_outdated=st.gcode_outdated,
        )
        self.lbl_status.setText(status_label)
        self.lbl_heaters.setText(
            f"Nozzle: {ps.target_nozzle_temp_c}°C | Bed: {ps.target_bed_temp_c}°C (Heaters uncommanded)"
        )
        self.lbl_offsets.setText(
            f"X={m.pen_offset_x_mm:+.1f} mm, Y={m.pen_offset_y_mm:+.1f} mm, Z={m.pen_offset_z_mm:+.1f} mm"
        )

        est_tag = "" if ps.is_calibrated else " (initial user estimate)"
        self.lbl_notebook_thick.setText(f"{ps.notebook_thickness_mm:.2f} mm ({ps.notebook_preset_name}){est_tag}")
        self.lbl_plate_thick.setText(f"{ps.plate_thickness_mm:.2f} mm")
        self.lbl_spacer_thick.setText(f"{ps.spacer_thickness_mm:.2f} mm + {ps.additional_mounting_height_mm:.2f} mm extra")
        self.lbl_surface_z.setText(f"{ps.measured_paper_surface_z_mm:.2f} mm (Ref: {m.paper_surface_reference_mm:.2f} mm)")
        self.lbl_pen_nozzle_sep.setText(f"{ps.effective_pen_extension_below_nozzle_mm():.2f} mm")

        clr = ps.nozzle_clearance_over_paper_at_pen_down_mm()
        clr_verified = ps.is_calibrated and (not ps.enforce_nozzle_clearance or clr >= ps.min_nozzle_clearance_mm - 0.05)
        clr_text = f"{clr:.2f} mm (Min Required: {ps.min_nozzle_clearance_mm:.1f} mm — {'VERIFIED' if clr_verified else 'UNVERIFIED / TOO LOW'})"
        self.lbl_nozzle_clearance.setText(clr_text)
        self.lbl_nozzle_clearance.setStyleSheet(
            "color: #203328; font-weight: 600;" if clr_verified else "color: #9A6820; font-weight: 700;"
        )

        self.lbl_pen_down.setText(f"{m.effective_z_pen_down():.3f} mm")
        self.lbl_pen_up.setText(f"{m.effective_z_pen_up():.3f} mm")
        self.lbl_safe_z.setText(f"{m.effective_safe_z():.3f} mm")
        self.lbl_last_cal.setText(ps.calibrated_at or "Never")

        ok_state, _ = ps.validate_calibration_state(max_z_mm=m.max_z_mm, min_z_mm=m.min_allowed_z_mm)
        unsafe = ps.coordinate_reference_lost or (ps.is_raised_surface_active() and not ok_state) or (ps.is_calibrated and not ok_state)
        if unsafe:
            self.lbl_status.setStyleSheet("color: #991B1B; font-weight: 700;")
            self.danger_banner.setVisible(True)
            self.danger_banner.setText(f"HARDWARE SAFETY WARNING: {status_detail}")
        elif not ps.is_calibrated:
            self.lbl_status.setStyleSheet("color: #9A6820; font-weight: 700;")
            self.danger_banner.setVisible(False)
        else:
            self.lbl_status.setStyleSheet("color: #203328; font-weight: 700;")
            self.danger_banner.setVisible(False)

    def _on_notebook_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        st = self.container.active_state
        m = st.active_machine
        if m is None:
            return
        ps = m.paper_surface.model_copy(
            update={
                "notebook_installed": checked,
                "surface_mode": "raised_notebook" if (checked or m.paper_surface.estimated_stack_height_mm() > 1.0) else "flat_sheet",
            }
        )
        updated = m.model_copy(update={"paper_surface": ps})
        self.container.save_machine_profile(updated)
        st.mark_gcode_outdated("Notebook installed status changed.")
        self.refresh()
        self.calibration_changed.emit()

    def launch_wizard(self) -> None:
        wiz = PaperSurfaceZCalibrationWizard(self.container, self)
        if wiz.exec() == wiz.DialogCode.Accepted:
            self.refresh()
            self.calibration_changed.emit()

    def invalidate_reference(self) -> None:
        st = self.container.active_state
        m = st.active_machine
        if m is None:
            return
        ps = m.paper_surface.model_copy(deep=True)
        ps.invalidate_coordinate_reference("Operator invalidated coordinate reference (recovery required).")
        updated = m.model_copy(update={"is_calibrated": False, "paper_surface": ps})
        self.container.save_machine_profile(updated)
        st.mark_gcode_outdated("Coordinate reference invalidated.")
        self.refresh()
        self.calibration_changed.emit()
