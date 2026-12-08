"""Confirmation dialogs, mandatory Hardware Preflight Checklist, and bare-bed homing safety checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.printer.paper_surface_calibration import build_preflight_checklist

if TYPE_CHECKING:
    from core.gcode.models import ValidationReport
    from core.printer.machine_profile import MachineProfile


def confirm_destructive_action(
    parent: QWidget,
    title: str,
    message: str,
) -> bool:
    """Ask explicit confirmation before deleting profiles, projects, or overwriting data."""
    reply = QMessageBox.warning(
        parent,
        title,
        message,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        QMessageBox.StandardButton.Cancel,
    )
    return reply == QMessageBox.StandardButton.Yes


def confirm_bare_bed_homing_clearance(
    parent: QWidget,
    machine: "MachineProfile | None" = None,
) -> tuple[bool, str]:
    """Enforce mandatory check before any bare-bed Z homing or auto-leveling command.

    Returns (allowed: bool, message: str). Blocks execution if notebook is installed
    or user does not confirm empty bed and clear inductive Z probe area.
    """
    if machine is not None and machine.paper_surface.notebook_installed:
        QMessageBox.critical(
            parent,
            "Blocked — Notebook Installed on Bed",
            "Remove the notebook and writing material before bare-bed Z homing and auto-leveling.\n\n"
            "Your printer uses an inductive probe and bare-bed Z reference. Running G28 Z or G29 "
            "with a notebook installed can crash the pen assembly and gantry into the notebook.\n\n"
            "Remove the notebook, uncheck 'Notebook currently installed', or run the Paper Surface Z Calibration Wizard.",
        )
        return (False, "Blocked bare-bed Z homing/auto-leveling while notebook is marked installed.")

    msg = QMessageBox(parent)
    msg.setIcon(QMessageBox.Icon.Warning)
    msg.setWindowTitle("Hardware Safety Check — Bare-Bed Homing")
    msg.setText("Remove the notebook and writing material before bare-bed Z homing and auto-leveling.")
    msg.setInformativeText(
        "Confirm that the bed, inductive Z probe area, and gantry path are completely clear "
        "of any notebook, plate, or tall obstacles."
    )
    btn_clear = msg.addButton("Notebook Removed — Bed & Probe Clear", QMessageBox.ButtonRole.AcceptRole)
    btn_installed = msg.addButton("Notebook Is Installed (Block Homing)", QMessageBox.ButtonRole.DestructiveRole)
    msg.addButton(QMessageBox.StandardButton.Cancel)
    msg.setDefaultButton(btn_installed)
    msg.exec()

    if msg.clickedButton() == btn_installed:
        QMessageBox.critical(
            parent,
            "Homing & Auto-Leveling Blocked",
            "Bare-bed Z homing (G28 Z) and auto-leveling (G29) are blocked while a notebook is on the bed.\n\n"
            "Remove the notebook and writing material first to avoid hardware collision.",
        )
        return (False, "Blocked because notebook is installed on the printer bed.")
    if msg.clickedButton() != btn_clear:
        return (False, "Cancelled bare-bed homing confirmation.")
    return (True, "Operator confirmed notebook removed and bed clear.")


class HardwarePreflightDialog(QDialog):
    """Mandatory pre-export/pre-run Hardware Preflight Checklist blocking unsafe execution."""

    def __init__(
        self,
        machine: "MachineProfile | None",
        *,
        validation_report: "ValidationReport | None" = None,
        gcode_outdated: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Hardware Preflight Checklist — G-Code Safety Gate")
        self.resize(740, 560)
        self.checks = build_preflight_checklist(
            machine,
            validation_report=validation_report,
            gcode_outdated=gcode_outdated,
        )
        self.all_passed = all(c.passed for c in self.checks if c.mandatory)

        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        banner = QLabel()
        banner.setWordWrap(True)
        if self.all_passed:
            banner.setText("PREFLIGHT PASSED — All mandatory paper-surface, reference, and Z-safety checks passed.")
            banner.setStyleSheet(
                "background-color: #E7F2E5; color: #203328; border: 1.5px solid #398354; "
                "border-radius: 6px; padding: 8px 12px; font-weight: 700;"
            )
        else:
            failed_count = sum(1 for c in self.checks if c.mandatory and not c.passed)
            banner.setText(
                f"HARDWARE EXPORT BLOCKED — {failed_count} mandatory safety check(s) failed. "
                "Resolve all failed items (run Paper Surface Z Calibration and G-Code Validation) before exporting."
            )
            banner.setStyleSheet(
                "background-color: #FEE2E2; color: #991B1B; border: 1.5px solid #DC2626; "
                "border-radius: 6px; padding: 8px 12px; font-weight: 700;"
            )
        lay.addWidget(banner)

        # Checklist table
        self.table = QTableWidget(len(self.checks), 3)
        self.table.setHorizontalHeaderLabels(["Checklist Item", "Status", "Measured / Configured Details"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 230)
        self.table.setColumnWidth(1, 90)
        for row, chk in enumerate(self.checks):
            self.table.setItem(row, 0, QTableWidgetItem(chk.label))
            status_item = QTableWidgetItem("PASS" if chk.passed else "FAIL")
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if not chk.passed:
                status_item.setForeground(Qt.GlobalColor.darkRed)
            self.table.setItem(row, 1, status_item)
            self.table.setItem(row, 2, QTableWidgetItem(chk.detail))
        lay.addWidget(self.table, 1)

        # Calibration summary shown clearly for exported G-code
        if machine is not None:
            ps = machine.paper_surface
            cal_summary = QLabel(
                f"Calibration Metadata: {machine.model_name} (v{machine.profile_version}) | "
                f"Mode={ps.surface_mode} | Notebook={ps.notebook_thickness_mm:.2f} mm | "
                f"Plate+Spacer={ps.plate_thickness_mm + ps.spacer_thickness_mm:.2f} mm | "
                f"Surface Z={ps.measured_paper_surface_z_mm:.2f} mm | "
                f"Z_down={machine.effective_z_pen_down():.3f} mm, Z_up={machine.effective_z_pen_up():.3f} mm, "
                f"Z_safe={machine.effective_safe_z():.3f} mm | "
                f"CalibratedAt={ps.calibrated_at or 'Uncalibrated'}"
            )
            cal_summary.setWordWrap(True)
            lay.addWidget(cal_summary)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_cancel = QPushButton("Close / Cancel")
        self.btn_cancel.setProperty("secondary", True)
        self.btn_cancel.clicked.connect(self.reject)

        self.btn_proceed = QPushButton("Confirm & Export Validated G-Code")
        self.btn_proceed.setEnabled(self.all_passed)
        self.btn_proceed.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_proceed)
        lay.addLayout(btn_row)


def confirm_physical_export(
    parent: QWidget,
    *,
    is_calibrated: bool,
    validation_valid: bool,
    machine: "MachineProfile | None" = None,
    validation_report: "ValidationReport | None" = None,
    gcode_outdated: bool = False,
) -> bool:
    """Enforce mandatory Hardware Preflight Checklist before exporting G-code for physical plotting.

    Never allows bypassing failed safety/calibration checks via a simple warning click.
    """
    if machine is not None:
        dlg = HardwarePreflightDialog(
            machine,
            validation_report=validation_report,
            gcode_outdated=gcode_outdated,
            parent=parent,
        )
        return dlg.exec() == QDialog.DialogCode.Accepted

    if not validation_valid:
        QMessageBox.critical(
            parent,
            "G-Code Validation Failed",
            "G-code failed safety validation. Resolve all validator errors before exporting.",
        )
        return False

    if not is_calibrated:
        QMessageBox.critical(
            parent,
            "Calibration Required",
            "Machine / Paper Surface calibration is required before exporting G-code for physical execution.",
        )
        return False

    reply = QMessageBox.question(
        parent,
        "Confirm G-Code Export",
        "All calibration and Z-safety checks passed.\n\n"
        "Before running this file on your Anycubic Kobra 2 Neo:\n"
        "1. Verify pen mount clearance and paper/notebook clamps.\n"
        "2. Confirm paper-surface Z Pen-Up and Z Pen-Down heights.\n"
        "3. Never leave the printer unattended during plotting.\n\n"
        "Proceed with exporting G-code?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        QMessageBox.StandardButton.Cancel,
    )
    return reply == QMessageBox.StandardButton.Yes
