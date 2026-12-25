"""Page 10: Printer Configuration — Anycubic Kobra 2 Neo bed, 230x230 physical plate, travel, and multi-pass settings."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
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
from core.printer.machine_profile import MachineProfile
from core.printer.paper_surface_calibration import PaperSurfaceCalibration
from ui.pages.base_page import BasePage
from ui.widgets.paper_surface_safety_widget import PaperSurfaceSafetyWidget
from ui.widgets.plate_diagram_widget import PlateRelationshipWidget


class PrinterConfigPage(BasePage):
    page_key = "printer_config"
    page_title = "Printer Configuration"
    page_subtitle = (
        "Configure Anycubic Kobra 2 Neo bed limits, 230×230 mm physical plate, "
        "calibrated XY travel, pen offsets, Z heights, and multi-pass repositioning"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)
        self._syncing = False

        save_btn = QPushButton("Save Machine Profile")
        save_btn.clicked.connect(self._save_profile)
        cal_btn = QPushButton("Open Calibration →")
        cal_btn.setProperty("secondary", True)
        cal_btn.clicked.connect(lambda: self.navigate_requested.emit("calibration"))
        self.header_actions.addWidget(cal_btn)
        self.header_actions.addWidget(save_btn)

        self.fit_banner = QLabel()
        self.fit_banner.setWordWrap(True)
        self.root_layout.addWidget(self.fit_banner)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container_widget = QWidget()
        grid = QHBoxLayout(container_widget)
        grid.setSpacing(14)

        # Left column: Bed, Physical Plate & Writing Area, Paper Surface & Z Safety
        left_col = QVBoxLayout()
        left_col.setSpacing(12)

        self.paper_surface_widget = PaperSurfaceSafetyWidget(container)
        self.paper_surface_widget.calibration_changed.connect(self.on_activated)
        left_col.addWidget(self.paper_surface_widget)

        bed_box = QGroupBox("Printer Model, Travel Limits & Side-Mounted Pen Offsets")
        f1 = self._form_layout(bed_box)
        self.name_edit = QLineEdit()
        self.model_edit = QLineEdit()
        self.model_edit.setToolTip("Target printer hardware model (Anycubic Kobra 2 Neo).")
        self.orient_edit = QLineEdit()
        self.orient_edit.setToolTip("Physical location of external pen clamp relative to nozzle tip.")
        self.bed_w = self._spin(20, 1000, 220, " mm")
        self.bed_d = self._spin(20, 1000, 220, " mm")
        self.max_z = self._spin(10, 1000, 250, " mm")
        self.umin_x = self._spin(0, 900, 10, " mm")
        self.umin_y = self._spin(0, 900, 10, " mm")
        self.umax_x = self._spin(10, 1000, 210, " mm")
        self.umax_y = self._spin(10, 1000, 210, " mm")

        f1.addRow("Profile Name:", self.name_edit)
        f1.addRow("Printer Model:", self.model_edit)
        f1.addRow("Pen Mounting Orientation:", self.orient_edit)
        f1.addRow("Bed Width (X):", self.bed_w)
        f1.addRow("Bed Depth (Y):", self.bed_d)
        f1.addRow("Max Z Height:", self.max_z)
        f1.addRow("Usable Min X:", self.umin_x)
        f1.addRow("Usable Min Y:", self.umin_y)
        f1.addRow("Usable Max X:", self.umax_x)
        f1.addRow("Usable Max Y:", self.umax_y)
        left_col.addWidget(bed_box)

        plate_box = QGroupBox("Physical Plate and Writing Area")
        f_plate = self._form_layout(plate_box)
        self.plate_x = self._spin(20, 1000, 230.0, " mm")
        self.plate_y = self._spin(20, 1000, 230.0, " mm")
        self.cal_travel_x = self._spin(20, 1000, 200.0, " mm")
        self.cal_travel_y = self._spin(20, 1000, 200.0, " mm")
        self.plate_origin_x = self._spin(-100, 500, 0.0, " mm")
        self.plate_origin_y = self._spin(-100, 500, 0.0, " mm")
        self.paper_start_x = self._spin(-100, 500, 0.0, " mm")
        self.paper_start_y = self._spin(-100, 500, 0.0, " mm")
        self.origin_x = self._spin(0, 900, 75.0, " mm")
        self.origin_y = self._spin(0, 900, 10.0, " mm")
        self.pen_off_x = self._spin(-150, 150, 65.0, " mm")
        self.pen_off_x.setToolTip(
            "Pen-tip X offset relative to nozzle tip (+65.0 mm nominal = 65 mm right of nozzle). "
            "Nozzle X = Pen_Target_X - Offset_X."
        )
        self.pen_off_y = self._spin(-150, 150, 0.0, " mm")
        self.pen_off_y.setToolTip(
            "Pen-tip Y offset relative to nozzle tip (0.0 mm nominal). "
            "Nozzle Y = Pen_Target_Y - Offset_Y."
        )
        self.pen_off_z = self._spin(-60, 60, -10.0, " mm")
        self.pen_off_z.setToolTip(
            "Pen-tip Z offset relative to nozzle tip (-10.0 mm nominal = pen tip extends 10 mm BELOW nozzle). "
            "Nozzle Z = Pen_Target_Z - Offset_Z."
        )
        self.paper_surface_ref = self._spin(-5, 150, 0.0, " mm", decimals=2, step=0.5)
        self.paper_surface_ref.setToolTip("Manual paper surface baseline Z reference before notebook thickness.")
        self.safety_margin = self._spin(0, 50, 0.0, " mm")

        self.paper_preset = QComboBox()
        self.paper_preset.addItems(
            [
                "Custom",
                "Record Notebook (173 x 210 mm)",
                "Assignment Notebook (185 x 310 mm)",
                "Compact Notebook (170 x 300 mm)",
                "A5 (148 x 210 mm)",
                "A4 (210 x 297 mm)",
            ]
        )
        self.paper_preset.currentTextChanged.connect(self._apply_paper_preset)
        self.paper_w = self._spin(10, 600, 148, " mm")
        self.paper_h = self._spin(10, 800, 210, " mm")
        self.paper_thick = self._spin(0, 5, 0.1, " mm", decimals=2, step=0.05)

        f_plate.addRow("Plate X Dimension:", self.plate_x)
        f_plate.addRow("Plate Y Dimension:", self.plate_y)
        f_plate.addRow("Calibrated Usable X Travel:", self.cal_travel_x)
        f_plate.addRow("Calibrated Usable Y Travel:", self.cal_travel_y)
        f_plate.addRow("Plate Origin X:", self.plate_origin_x)
        f_plate.addRow("Plate Origin Y:", self.plate_origin_y)
        f_plate.addRow("Paper Start X on Plate:", self.paper_start_x)
        f_plate.addRow("Paper Start Y on Plate:", self.paper_start_y)
        f_plate.addRow("Paper Origin X (Bed):", self.origin_x)
        f_plate.addRow("Paper Origin Y (Bed):", self.origin_y)
        f_plate.addRow("Nozzle-to-Pen Offset X:", self.pen_off_x)
        f_plate.addRow("Nozzle-to-Pen Offset Y:", self.pen_off_y)
        f_plate.addRow("Nozzle-to-Pen Offset Z:", self.pen_off_z)
        f_plate.addRow("Paper Surface Reference Z:", self.paper_surface_ref)
        f_plate.addRow("Safety Margin:", self.safety_margin)
        f_plate.addRow("Reference Sheet Preset:", self.paper_preset)
        f_plate.addRow("Paper Width:", self.paper_w)
        f_plate.addRow("Paper Height:", self.paper_h)
        f_plate.addRow("Paper Sheet Thickness:", self.paper_thick)
        left_col.addWidget(plate_box)

        pn_box = QGroupBox("Pen/Nozzle Clearance & Nominal vs Calibrated Comparison")
        f_pn = self._form_layout(pn_box)
        self.nozzle_pen_sep = self._spin(0.0, 60.0, 10.0, " mm")
        self.min_nozzle_clr = self._spin(0.0, 50.0, 10.0, " mm")
        self.pen_mount_z_off = self._spin(-50.0, 50.0, 0.0, " mm")
        self.pen_tip_off = self._spin(-50.0, 50.0, 0.0, " mm")
        self.nozzle_env_rad = self._spin(2.0, 60.0, 12.0, " mm")
        self.pen_env_rad = self._spin(2.0, 60.0, 14.0, " mm")
        self.pn_contact_lbl = QLabel("-")
        self.pn_up_lbl = QLabel("-")
        self.delta_summary_lbl = QLabel("-")
        self.delta_summary_lbl.setWordWrap(True)
        f_pn.addRow("Nozzle-to-Pen Vertical Sep:", self.nozzle_pen_sep)
        f_pn.addRow("Required Nozzle Clearance:", self.min_nozzle_clr)
        f_pn.addRow("Pen Mount Z Offset:", self.pen_mount_z_off)
        f_pn.addRow("Pen Tip Offset:", self.pen_tip_off)
        f_pn.addRow("Nozzle Collision Envelope R:", self.nozzle_env_rad)
        f_pn.addRow("Pen Mount Envelope R:", self.pen_env_rad)
        f_pn.addRow("Calibrated Pen Contact Z:", self.pn_contact_lbl)
        f_pn.addRow("Calibrated Pen-Up Z:", self.pn_up_lbl)
        f_pn.addRow("Nominal vs Calibrated Delta:", self.delta_summary_lbl)
        left_col.addWidget(pn_box)

        grid.addLayout(left_col, 1)

        # Right column: Visual Plate Diagram, Multi-Pass Repositioning, Z & Speeds, Start/End G-code
        right_col = QVBoxLayout()
        right_col.setSpacing(12)

        diag_box = QGroupBox("Bed, Physical Plate, Usable Travel & Sheet Relationship")
        diag_lay = QVBoxLayout(diag_box)
        self.plate_diagram = PlateRelationshipWidget()
        self.plate_diagram.set_theme_name(container.config.theme)
        diag_lay.addWidget(self.plate_diagram)
        right_col.addWidget(diag_box)

        mp_box = QGroupBox("Multi-Pass Notebook Repositioning & Pause Alignment")
        f_mp = self._form_layout(mp_box)
        self.cb_pause_verified = QCheckBox("Firmware pause command (M0/M25) verified on physical printer")
        self.cb_pause_verified.setChecked(False)
        self.pause_cmd_combo = QComboBox()
        self.pause_cmd_combo.addItem("SINGLE_FILE (Auto Home XY + 3s Dwell)", "SINGLE_FILE")
        self.pause_cmd_combo.addItem("M0 (Verified Firmware Pause + Single File)", "M0")
        self.pause_cmd_combo.addItem("M25 (Verified SD Pause + Single File)", "M25")
        self.pause_delay = self._spin(0.0, 30.0, 3.0, " s")
        self.mp_overlap = self._spin(0.0, 40.0, 6.0, " mm")
        self.top_edge_align = self._spin(-50.0, 50.0, 0.0, " mm")
        self.bot_edge_align = self._spin(-50.0, 50.0, 0.0, " mm")
        self.repo_offset_y = self._spin(-100.0, 100.0, 0.0, " mm")

        f_mp.addRow(self.cb_pause_verified)
        f_mp.addRow("Repositioning Pause Mode:", self.pause_cmd_combo)
        f_mp.addRow("Initial Settling Delay:", self.pause_delay)
        f_mp.addRow("Pass Overlap Tolerance:", self.mp_overlap)
        f_mp.addRow("Top-Edge Alignment:", self.top_edge_align)
        f_mp.addRow("Bottom-Edge Alignment:", self.bot_edge_align)
        f_mp.addRow("Repositioning Y Offset:", self.repo_offset_y)
        right_col.addWidget(mp_box)

        pen_box = QGroupBox("Z Control, Pen Lift, Pressure Offset & Speeds")
        f2 = self._form_layout(pen_box)
        self.safe_z = self._spin(2, 200, 15.0, " mm")
        self.z_up = self._spin(0.5, 100, 6.0, " mm")
        self.z_down = self._spin(0.0, 100, 1.5, " mm")
        self.z_adj = self._spin(-10, 10, 0.0, " mm", decimals=2, step=0.05)
        self.pen_lift_height = self._spin(1.5, 50.0, 5.0, " mm")
        self.safe_travel_lift = self._spin(2.0, 80.0, 12.0, " mm")
        self.writing_pressure_offset = self._spin(-3.0, 3.0, 0.0, " mm", decimals=2, step=0.05)
        self.cb_vertical_offset_verified = QCheckBox("One-time 10 mm pen-to-nozzle Z offset physically verified")
        self.write_speed = self._spin(60, 12000, 3600, " mm/min", decimals=0, step=100)
        self.travel_speed = self._spin(60, 18000, 9000, " mm/min", decimals=0, step=100)
        self.z_speed = self._spin(30, 3000, 1200, " mm/min", decimals=0, step=50)
        self.max_accel_xy = self._spin(50, 10000, 1800, " mm/s²", decimals=0, step=100)

        f2.addRow("Pen Lift Height (Travel):", self.pen_lift_height)
        f2.addRow("Safe Travel Z Lift:", self.safe_travel_lift)
        f2.addRow("Writing Height/Pressure Offset:", self.writing_pressure_offset)
        f2.addRow(self.cb_vertical_offset_verified)
        f2.addRow("Safe Z Height:", self.safe_z)
        f2.addRow("Z Pen-Up Position:", self.z_up)
        f2.addRow("Z Pen-Down Position:", self.z_down)
        f2.addRow("Z Offset Adjustment:", self.z_adj)
        f2.addRow("Writing Speed:", self.write_speed)
        f2.addRow("Travel Speed:", self.travel_speed)
        f2.addRow("Z Lift/Lower Speed:", self.z_speed)
        f2.addRow("Max XY Accel:", self.max_accel_xy)
        right_col.addWidget(pen_box)

        seq_box = QGroupBox("Safe Start / End G-Code (XYZ Only — No Heating, No Extrusion, No G29)")
        seq_lay = QVBoxLayout(seq_box)
        seq_lay.addWidget(QLabel("Start G-Code:"))
        self.start_gcode = QPlainTextEdit()
        self.start_gcode.setMinimumHeight(80)
        self.start_gcode.setMaximumHeight(110)
        seq_lay.addWidget(self.start_gcode)
        seq_lay.addWidget(QLabel("End G-Code:"))
        self.end_gcode = QPlainTextEdit()
        self.end_gcode.setMinimumHeight(75)
        self.end_gcode.setMaximumHeight(100)
        seq_lay.addWidget(self.end_gcode)
        right_col.addWidget(seq_box)

        grid.addLayout(right_col, 1)
        scroll.setWidget(container_widget)
        self.root_layout.addWidget(scroll, 1)

    def set_theme_name(self, theme_name: str) -> None:
        self.plate_diagram.set_theme_name(theme_name)

    def _form_layout(self, parent_box: QGroupBox) -> QFormLayout:
        form = QFormLayout(parent_box)
        form.setVerticalSpacing(9)
        form.setHorizontalSpacing(14)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        return form

    def _spin(
        self, lo: float, hi: float, val: float, suffix: str, decimals: int = 1, step: float = 1.0
    ) -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setSingleStep(step)
        s.setValue(val)
        s.setSuffix(suffix)
        s.setMinimumHeight(28)
        s.setMinimumWidth(140)
        s.valueChanged.connect(self._on_live_preview_update)
        return s

    def _apply_paper_preset(self, text: str) -> None:
        if text.startswith("Record"):
            self.paper_w.setValue(173.0)
            self.paper_h.setValue(210.0)
        elif text.startswith("Assignment"):
            self.paper_w.setValue(185.0)
            self.paper_h.setValue(310.0)
        elif text.startswith("Compact"):
            self.paper_w.setValue(170.0)
            self.paper_h.setValue(300.0)
        elif text.startswith("A5"):
            self.paper_w.setValue(148.0)
            self.paper_h.setValue(210.0)
        elif text.startswith("A4"):
            self.paper_w.setValue(210.0)
            self.paper_h.setValue(297.0)

    def on_activated(self) -> None:
        m = self.container.active_state.active_machine
        if m is None:
            return
        self._syncing = True
        try:
            self.name_edit.setText(m.name)
            self.model_edit.setText(m.model_name)
            self.orient_edit.setText(m.pen_mounting_orientation)
            self.bed_w.setValue(m.bed_width_mm)
            self.bed_d.setValue(m.bed_depth_mm)
            self.max_z.setValue(m.max_z_mm)
            self.umin_x.setValue(m.usable_min_x_mm)
            self.umin_y.setValue(m.usable_min_y_mm)
            self.umax_x.setValue(m.usable_max_x_mm)
            self.umax_y.setValue(m.usable_max_y_mm)

            self.plate_x.setValue(m.plate_x_mm)
            self.plate_y.setValue(m.plate_y_mm)
            self.cal_travel_x.setValue(
                m.calibrated_travel_x_mm
                if m.calibrated_travel_x_mm is not None
                else max(10.0, m.usable_max_x_mm - m.usable_min_x_mm)
            )
            self.cal_travel_y.setValue(
                m.calibrated_travel_y_mm
                if m.calibrated_travel_y_mm is not None
                else max(10.0, m.usable_max_y_mm - m.usable_min_y_mm)
            )
            self.plate_origin_x.setValue(m.plate_origin_x_mm)
            self.plate_origin_y.setValue(m.plate_origin_y_mm)
            self.paper_start_x.setValue(m.paper_start_x_mm)
            self.paper_start_y.setValue(m.paper_start_y_mm)
            self.origin_x.setValue(m.origin_x_mm)
            self.origin_y.setValue(m.origin_y_mm)
            self.pen_off_x.setValue(m.pen_offset_x_mm)
            self.pen_off_y.setValue(m.pen_offset_y_mm)
            self.pen_off_z.setValue(m.pen_offset_z_mm)
            self.paper_surface_ref.setValue(m.paper_surface_reference_mm)
            self.safety_margin.setValue(m.safety_margin_mm)

            self.paper_w.setValue(m.paper_width_mm)
            self.paper_h.setValue(m.paper_height_mm)
            self.paper_thick.setValue(m.paper_thickness_mm)

            self.cb_pause_verified.setChecked(m.pause_firmware_verified)
            normalized_pause = "SINGLE_FILE" if m.pause_command == "SEPARATE_FILES" else m.pause_command
            p_idx = self.pause_cmd_combo.findData(normalized_pause)
            self.pause_cmd_combo.setCurrentIndex(p_idx if p_idx >= 0 else 0)
            self.pause_delay.setValue(m.pause_settling_delay_s)
            self.mp_overlap.setValue(m.multipass_overlap_mm)
            self.top_edge_align.setValue(m.top_edge_alignment_y_mm)
            self.bot_edge_align.setValue(m.bottom_edge_alignment_y_mm)
            self.repo_offset_y.setValue(m.repositioning_offset_y_mm)

            self.safe_z.setValue(m.safe_z_mm)
            self.z_up.setValue(m.z_pen_up_mm)
            self.z_down.setValue(m.z_pen_down_mm)
            self.z_adj.setValue(m.z_offset_adjustment_mm)
            self.pen_lift_height.setValue(m.pen_lift_height_mm)
            self.safe_travel_lift.setValue(m.safe_travel_lift_mm)
            self.writing_pressure_offset.setValue(m.writing_pressure_offset_mm)
            self.cb_vertical_offset_verified.setChecked(m.vertical_offset_verified)

            ps = m.paper_surface
            self.nozzle_pen_sep.setValue(ps.nozzle_to_pen_z_offset_mm)
            self.min_nozzle_clr.setValue(ps.min_nozzle_clearance_mm)
            self.pen_mount_z_off.setValue(ps.pen_mount_z_offset_mm)
            self.pen_tip_off.setValue(ps.pen_tip_offset_mm)
            self.nozzle_env_rad.setValue(ps.nozzle_envelope_radius_mm)
            self.pen_env_rad.setValue(ps.pen_mount_envelope_radius_mm)
            self.pn_contact_lbl.setText(f"{m.effective_z_pen_down():.3f} mm (Manual Calibration)")
            self.pn_up_lbl.setText(f"{m.effective_z_pen_up():.3f} mm (Safe Z: {m.effective_safe_z():.3f} mm)")
            deltas = m.nominal_vs_calibrated_deltas()
            self.delta_summary_lbl.setText(
                f"X: Nom {deltas['offset_x_mm'][0]:+.1f} | Cur {deltas['offset_x_mm'][1]:+.1f} (Δ {deltas['offset_x_mm'][2]:+.1f})  |  "
                f"Y: Nom {deltas['offset_y_mm'][0]:+.1f} | Cur {deltas['offset_y_mm'][1]:+.1f} (Δ {deltas['offset_y_mm'][2]:+.1f})  |  "
                f"Z: Nom {deltas['offset_z_mm'][0]:+.1f} | Cur {deltas['offset_z_mm'][1]:+.1f} (Δ {deltas['offset_z_mm'][2]:+.1f})  |  "
                f"Notebook Thick Δ {deltas['notebook_thickness_mm'][2]:+.1f} mm"
            )
            self.write_speed.setValue(m.writing_speed_mm_min)
            self.travel_speed.setValue(m.travel_speed_mm_min)
            self.z_speed.setValue(m.z_speed_mm_min)
            self.max_accel_xy.setValue(m.max_accel_xy_mm_s2)
            self.start_gcode.setPlainText("\n".join(m.start_gcode_lines))
            self.end_gcode.setPlainText("\n".join(m.end_gcode_lines))
        finally:
            self._syncing = False
        self._update_fit_banner(m)
        self.paper_surface_widget.refresh()
        self.plate_diagram.set_geometry_state(m, paper_width_mm=m.paper_width_mm, paper_height_mm=m.paper_height_mm)

    def _on_live_preview_update(self) -> None:
        if self._syncing:
            return
        try:
            draft = self._build_profile_from_ui(preserve_cal=True)
            self._update_fit_banner(draft)
            self.plate_diagram.set_geometry_state(
                draft,
                paper_width_mm=self.paper_w.value(),
                paper_height_mm=self.paper_h.value(),
            )
        except Exception:
            pass

    def _build_profile_from_ui(self, *, preserve_cal: bool = True) -> MachineProfile:
        cur = self.container.active_state.active_machine
        updated_ps = (
            cur.paper_surface.model_copy(
                update={
                    "nozzle_to_pen_z_offset_mm": self.nozzle_pen_sep.value(),
                    "min_nozzle_clearance_mm": self.min_nozzle_clr.value(),
                    "pen_mount_z_offset_mm": self.pen_mount_z_off.value(),
                    "pen_tip_offset_mm": self.pen_tip_off.value(),
                    "nozzle_envelope_radius_mm": self.nozzle_env_rad.value(),
                    "pen_mount_envelope_radius_mm": self.pen_env_rad.value(),
                }
            )
            if cur
            else PaperSurfaceCalibration(
                nozzle_to_pen_z_offset_mm=self.nozzle_pen_sep.value(),
                min_nozzle_clearance_mm=self.min_nozzle_clr.value(),
                pen_mount_z_offset_mm=self.pen_mount_z_off.value(),
                pen_tip_offset_mm=self.pen_tip_off.value(),
                nozzle_envelope_radius_mm=self.nozzle_env_rad.value(),
                pen_mount_envelope_radius_mm=self.pen_env_rad.value(),
            )
        )
        return MachineProfile(
            name=self.name_edit.text().strip() or "Anycubic Kobra 2 Neo",
            model_name=self.model_edit.text().strip() or (cur.model_name if cur else "Anycubic Kobra 2 Neo"),
            pen_mounting_orientation=self.orient_edit.text().strip() or "Right of Nozzle (+X Side Clamp)",
            is_calibrated=(cur.is_calibrated if (cur and preserve_cal) else False),
            bed_width_mm=self.bed_w.value(),
            bed_depth_mm=self.bed_d.value(),
            max_z_mm=self.max_z.value(),
            usable_min_x_mm=self.umin_x.value(),
            usable_min_y_mm=self.umin_y.value(),
            usable_max_x_mm=self.umax_x.value(),
            usable_max_y_mm=self.umax_y.value(),
            plate_x_mm=self.plate_x.value(),
            plate_y_mm=self.plate_y.value(),
            plate_origin_x_mm=self.plate_origin_x.value(),
            plate_origin_y_mm=self.plate_origin_y.value(),
            paper_start_x_mm=self.paper_start_x.value(),
            paper_start_y_mm=self.paper_start_y.value(),
            calibrated_travel_x_mm=self.cal_travel_x.value(),
            calibrated_travel_y_mm=self.cal_travel_y.value(),
            safety_margin_mm=self.safety_margin.value(),
            origin_x_mm=self.origin_x.value(),
            origin_y_mm=self.origin_y.value(),
            paper_width_mm=self.paper_w.value(),
            paper_height_mm=self.paper_h.value(),
            paper_thickness_mm=self.paper_thick.value(),
            pen_offset_x_mm=self.pen_off_x.value(),
            pen_offset_y_mm=self.pen_off_y.value(),
            pen_offset_z_mm=self.pen_off_z.value(),
            pen_lift_height_mm=self.pen_lift_height.value(),
            safe_travel_lift_mm=self.safe_travel_lift.value(),
            writing_pressure_offset_mm=self.writing_pressure_offset.value(),
            vertical_offset_verified=self.cb_vertical_offset_verified.isChecked(),
            paper_surface_reference_mm=self.paper_surface_ref.value(),
            pause_firmware_verified=self.cb_pause_verified.isChecked(),
            pause_command=self.pause_cmd_combo.currentData() or "SINGLE_FILE",  # type: ignore[arg-type]
            pause_settling_delay_s=self.pause_delay.value(),
            multipass_overlap_mm=self.mp_overlap.value(),
            top_edge_alignment_y_mm=self.top_edge_align.value(),
            bottom_edge_alignment_y_mm=self.bot_edge_align.value(),
            repositioning_offset_y_mm=self.repo_offset_y.value(),
            safe_z_mm=self.safe_z.value(),
            z_pen_up_mm=self.z_up.value(),
            z_pen_down_mm=self.z_down.value(),
            z_offset_adjustment_mm=self.z_adj.value(),
            paper_surface=updated_ps,
            writing_speed_mm_min=self.write_speed.value(),
            travel_speed_mm_min=self.travel_speed.value(),
            z_speed_mm_min=self.z_speed.value(),
            max_accel_xy_mm_s2=self.max_accel_xy.value(),
            start_gcode_lines=[l for l in self.start_gcode.toPlainText().splitlines() if l.strip()],
            end_gcode_lines=[l for l in self.end_gcode.toPlainText().splitlines() if l.strip()],
        )

    def _update_fit_banner(self, m: MachineProfile) -> None:
        _, msg = m.paper_fits_usable_area()
        _, pass_cnt, mp_msg = m.requires_multipass(m.paper_width_mm, m.paper_height_mm)
        cal_text = (
            f"ONE-TIME SETUP VERIFIED ({m.paper_surface.calibration_method})"
            if (m.vertical_offset_verified or (m.is_calibrated and m.paper_surface.is_calibrated))
            else "ONE-TIME VERIFICATION PENDING (Initial -10.0 mm estimate active; verify once before physical print)"
        )
        pause_lbl = (
            "Combined Single File"
            if m.pause_command in {"SINGLE_FILE", "SEPARATE_FILES"}
            else m.pause_command
        )
        self.fit_banner.setText(f"Status: {cal_text} | Pause: {pause_lbl} | {msg} | Passes: {pass_cnt} ({mp_msg})")

    def _save_profile(self) -> None:
        try:
            updated = self._build_profile_from_ui(preserve_cal=True)
            updated.effective_z_pen_down()
        except Exception as exc:
            QMessageBox.critical(self, "Invalid Machine Configuration", str(exc))
            return

        self.container.save_machine_profile(updated)
        self._update_fit_banner(updated)
        self.plate_diagram.set_geometry_state(updated)
        self.state_changed.emit()
        self.status_message.emit(f"Saved machine profile '{updated.name}'.")
