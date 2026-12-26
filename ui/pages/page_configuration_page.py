"""Dedicated Page Configuration screen before handwriting generation."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.container import ServiceContainer
from core.handwriting.page_config import (
    PAPER_PRESETS,
    RECORD_BOOK_RULE_SPACING_MM,
    RULE_SPACING_PRESETS_MM,
    PageConfig,
)
from ui.dialogs.layout_confirm_dialog import LayoutConfirmationDialog
from ui.generation_helper import (
    check_printer_bed_warning,
    estimate_expected_pages,
    generate_trajectories_sync,
)
from ui.pages.base_page import BasePage
from ui.widgets.page_config_preview_widget import PageConfigPreviewWidget

ALL_PRESET_LABELS: list[str] = [
    "Record Notebook",
    "Assignment Notebook",
    "Compact Notebook (170x300)",
    "A4",
    "A5",
    "A3",
    "Letter",
    "Legal",
    "Custom",
]


class PageConfigurationPage(BasePage):
    """Configures physical notebook/paper dimensions, margins, ruled/unruled settings, and final confirmation."""

    page_key = "page_config"
    page_title = "Page Configuration"
    page_subtitle = (
        "Select Record/Assignment/Custom notebook size, orientation, margins, and ruled or unruled layout "
        "before generating handwriting"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)
        self._syncing = False
        self._active_preset_key = container.active_state.page_config.preset

        # Action bar
        top_bar = QHBoxLayout()
        btn_back_editor = QPushButton("← Edit Text")
        btn_back_editor.setProperty("secondary", True)
        btn_back_editor.clicked.connect(lambda: self.navigate_requested.emit("text_editor"))
        top_bar.addWidget(btn_back_editor)

        btn_diagrams = QPushButton("Review Diagrams")
        btn_diagrams.setProperty("secondary", True)
        btn_diagrams.clicked.connect(lambda: self.navigate_requested.emit("diagram_editor"))
        top_bar.addWidget(btn_diagrams)

        btn_printer = QPushButton("Printer & Plate Setup")
        btn_printer.setProperty("secondary", True)
        btn_printer.clicked.connect(lambda: self.navigate_requested.emit("printer_config"))
        top_bar.addWidget(btn_printer)

        top_bar.addStretch()

        self.generate_btn = QPushButton("Review & Generate Handwriting →")
        self.generate_btn.setObjectName("PrimaryButton")
        self.generate_btn.clicked.connect(self._on_confirm_and_generate)
        top_bar.addWidget(self.generate_btn)
        self.root_layout.addLayout(top_bar)

        # Clean two-column layout: scrollable controls on left, live preview & pass readout on right
        body = QHBoxLayout()
        body.setSpacing(14)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setMinimumWidth(420)
        left_content = QWidget()
        controls_col = QVBoxLayout(left_content)
        controls_col.setContentsMargins(6, 6, 10, 10)
        controls_col.setSpacing(14)

        # 1. Paper / Notebook Dimensions & Orientation
        paper_box = QGroupBox("Notebook / Paper Size & Orientation")
        paper_form = self._styled_form(paper_box)

        self.preset_combo = QComboBox()
        self.preset_combo.addItems(ALL_PRESET_LABELS)
        self.preset_combo.setMinimumWidth(190)
        self.preset_combo.setMinimumHeight(30)
        self.preset_combo.currentTextChanged.connect(self._on_preset_changed)

        self.width_spin = self._styled_double_spin(25.0, 600.0, 148.0, " mm")
        self.height_spin = self._styled_double_spin(25.0, 800.0, 210.0, " mm")
        self.notebook_thickness_spin = self._styled_double_spin(0.0, 150.0, 14.0, " mm")
        self.notebook_thickness_spin.setToolTip(
            "Actual measured book or paper stack thickness (mm) placed on the build plate.\n"
            "Automatically compensates pen-down and travel Z heights without repeating hardware calibration."
        )
        self.page_turn_delta_spin = self._styled_double_spin(-5.0, 5.0, 0.0, " mm/pg")
        self.page_turn_delta_spin.setDecimals(2)
        self.page_turn_delta_spin.setSingleStep(0.1)
        self.page_turn_delta_spin.setToolTip(
            "Optional change in writing-surface height when turning from one page to the next (mm/page).\n"
            "Leave at 0.00 mm/pg for loose sheets or symmetrically flat books; set e.g. -0.15 mm/pg "
            "when turning pages reduces height on the writing side."
        )

        orient_row = QHBoxLayout()
        orient_row.setSpacing(16)
        self.rb_portrait = QRadioButton("Portrait")
        self.rb_landscape = QRadioButton("Landscape")
        self.rb_portrait.setMinimumHeight(24)
        self.rb_landscape.setMinimumHeight(24)
        self.rb_portrait.setChecked(True)
        self.rb_portrait.toggled.connect(self._on_any_control_changed)
        self.rb_landscape.toggled.connect(self._on_any_control_changed)
        orient_row.addWidget(self.rb_portrait)
        orient_row.addWidget(self.rb_landscape)
        orient_row.addStretch()

        paper_form.addRow("Paper / Notebook Preset:", self.preset_combo)
        paper_form.addRow("Physical Width:", self.width_spin)
        paper_form.addRow("Physical Height:", self.height_spin)
        paper_form.addRow("Book / Page Thickness:", self.notebook_thickness_spin)
        paper_form.addRow("Page-Turn Height Delta:", self.page_turn_delta_spin)
        paper_form.addRow("Orientation:", orient_row)
        controls_col.addWidget(paper_box)

        # 2. Page Margins & Usable Writing Area
        margin_box = QGroupBox("Page Margins (Per-Preset)")
        margin_form = self._styled_form(margin_box)

        self.margin_top = self._make_margin_spin(14.0)
        self.margin_bottom = self._make_margin_spin(14.0)
        self.margin_left = self._make_margin_spin(12.0)
        self.margin_right = self._make_margin_spin(12.0)

        margin_form.addRow("Top Margin:", self.margin_top)
        margin_form.addRow("Bottom Margin:", self.margin_bottom)
        margin_form.addRow("Left Margin:", self.margin_left)
        margin_form.addRow("Right Margin:", self.margin_right)
        controls_col.addWidget(margin_box)

        # 3. Paper Type (Ruled vs Unruled) & Scale
        type_box = QGroupBox("Paper Type & Handwriting Sizing")
        type_form = self._styled_form(type_box)

        paper_type_row = QHBoxLayout()
        paper_type_row.setSpacing(16)
        self.rb_unruled = QRadioButton("Unruled Paper")
        self.rb_ruled = QRadioButton("Ruled Paper")
        self.rb_unruled.setMinimumHeight(24)
        self.rb_ruled.setMinimumHeight(24)
        self.rb_unruled.setChecked(True)
        self.rb_unruled.toggled.connect(self._on_paper_type_toggled)
        self.rb_ruled.toggled.connect(self._on_paper_type_toggled)
        paper_type_row.addWidget(self.rb_unruled)
        paper_type_row.addWidget(self.rb_ruled)
        paper_type_row.addStretch()

        self.rule_preset_combo = QComboBox()
        self.rule_preset_combo.addItems(list(RULE_SPACING_PRESETS_MM.keys()) + ["Custom"])
        self.rule_preset_combo.setMinimumWidth(175)
        self.rule_preset_combo.setMinimumHeight(30)
        self.rule_preset_combo.currentTextChanged.connect(self._on_rule_preset_changed)

        self.rule_spacing_spin = self._styled_double_spin(4.0, 40.0, 8.0, " mm")
        self.first_baseline_spin = self._styled_double_spin(5.0, 200.0, 22.0, " mm")
        self.baseline_offset_spin = self._styled_double_spin(-10.0, 10.0, 0.0, " mm")

        self.cb_draw_ruled_lines = QCheckBox("Draw ruled lines on paper (OFF by default)")
        self.cb_draw_ruled_lines.setMinimumHeight(24)
        self.cb_draw_ruled_lines.setChecked(False)
        self.cb_draw_ruled_lines.toggled.connect(self._on_any_control_changed)

        self.cb_allow_ruled_overflow = QCheckBox("Allow handwriting to exceed ruled line height")
        self.cb_allow_ruled_overflow.setMinimumHeight(24)
        self.cb_allow_ruled_overflow.setChecked(False)
        self.cb_allow_ruled_overflow.toggled.connect(self._on_any_control_changed)

        self.unruled_spacing_spin = self._styled_double_spin(4.0, 40.0, 10.0, " mm")

        self.scale_spin = QSpinBox()
        self.scale_spin.setRange(50, 200)
        self.scale_spin.setSingleStep(5)
        self.scale_spin.setValue(100)
        self.scale_spin.setSuffix("%")
        self.scale_spin.setMinimumWidth(155)
        self.scale_spin.setMinimumHeight(28)
        self.scale_spin.valueChanged.connect(self._on_any_control_changed)

        type_form.addRow("Paper Type:", paper_type_row)
        type_form.addRow("Rule Spacing Preset:", self.rule_preset_combo)
        type_form.addRow("Rule Spacing:", self.rule_spacing_spin)
        type_form.addRow("First Baseline:", self.first_baseline_spin)
        type_form.addRow("Baseline Offset:", self.baseline_offset_spin)
        type_form.addRow(self.cb_draw_ruled_lines)
        type_form.addRow(self.cb_allow_ruled_overflow)
        type_form.addRow("Unruled Line Spacing:", self.unruled_spacing_spin)
        type_form.addRow("Handwriting Size Scale:", self.scale_spin)
        controls_col.addWidget(type_box)
        controls_col.addStretch()

        left_scroll.setWidget(left_content)
        body.addWidget(left_scroll, 3)

        # Right column: Live Visual Preview + Plate / Calibrated Travel / Multi-Pass Fit Summary
        right_col = QVBoxLayout()
        right_col.setSpacing(10)

        preview_box = QGroupBox("Live Paper Layout & Pass Boundary Preview")
        preview_layout = QVBoxLayout(preview_box)
        self.preview_widget = PageConfigPreviewWidget()
        self.preview_widget.set_theme_name(container.config.theme)
        preview_layout.addWidget(self.preview_widget, 1)
        right_col.addWidget(preview_box, 3)

        status_box = QGroupBox("Notebook, Plate & Printer Travel Summary")
        status_form = self._styled_form(status_box)
        self.usable_area_lbl = QLabel("—")
        self.usable_area_lbl.setWordWrap(True)
        self.plate_travel_lbl = QLabel("—")
        self.plate_travel_lbl.setWordWrap(True)
        self.passes_status_lbl = QLabel("—")
        self.passes_status_lbl.setWordWrap(True)
        self.z_effect_lbl = QLabel("—")
        self.z_effect_lbl.setWordWrap(True)
        self.bed_status_lbl = QLabel("")
        self.bed_status_lbl.setWordWrap(True)
        self.validation_lbl = QLabel("")
        self.validation_lbl.setWordWrap(True)

        status_form.addRow("Usable Writing Area:", self.usable_area_lbl)
        status_form.addRow("Plate vs. Printer Travel:", self.plate_travel_lbl)
        status_form.addRow("Estimated Passes:", self.passes_status_lbl)
        status_form.addRow("Book Surface Z Effect:", self.z_effect_lbl)
        status_form.addRow("Printer Printable Fit:", self.bed_status_lbl)
        status_form.addRow("Validation:", self.validation_lbl)
        right_col.addWidget(status_box, 1)

        body.addLayout(right_col, 3)
        self.root_layout.addLayout(body, 1)

    def _styled_form(self, box: QGroupBox) -> QFormLayout:
        form = QFormLayout(box)
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(14)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        return form

    def _styled_double_spin(self, lo: float, hi: float, default: float, suffix: str) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(lo, hi)
        spin.setDecimals(1)
        spin.setValue(default)
        spin.setSuffix(suffix)
        spin.setMinimumWidth(155)
        spin.setMinimumHeight(28)
        spin.valueChanged.connect(self._on_any_control_changed)
        return spin

    def _make_margin_spin(self, default: float) -> QDoubleSpinBox:
        return self._styled_double_spin(0.0, 120.0, default, " mm")

    def set_theme_name(self, theme_name: str) -> None:
        self.preview_widget.set_theme_name(theme_name)

    def on_activated(self) -> None:
        self.load_from_state()

    def load_from_state(self) -> None:
        """Populate UI widgets from ActiveProjectState.page_config."""
        cfg = self.container.active_state.page_config
        self._active_preset_key = cfg.preset
        self._syncing = True
        try:
            self.preset_combo.setCurrentText(cfg.preset)
            self.width_spin.setValue(cfg.page_width_mm)
            self.height_spin.setValue(cfg.page_height_mm)
            is_custom = cfg.preset == "Custom"
            self.width_spin.setEnabled(is_custom)
            self.height_spin.setEnabled(is_custom)

            self.rb_landscape.setChecked(cfg.orientation == "landscape")
            self.rb_portrait.setChecked(cfg.orientation != "landscape")

            self.margin_top.setValue(cfg.margin_top_mm)
            self.margin_bottom.setValue(cfg.margin_bottom_mm)
            self.margin_left.setValue(cfg.margin_left_mm)
            self.margin_right.setValue(cfg.margin_right_mm)

            self.rb_ruled.setChecked(cfg.paper_type == "ruled")
            self.rb_unruled.setChecked(cfg.paper_type != "ruled")
            self.rule_spacing_spin.setValue(cfg.rule_spacing_mm)
            matched_preset = next(
                (label for label, val in RULE_SPACING_PRESETS_MM.items() if abs(val - cfg.rule_spacing_mm) < 0.05),
                "Custom",
            )
            self.rule_preset_combo.setCurrentText(matched_preset)
            self.first_baseline_spin.setValue(cfg.first_baseline_mm)
            self.baseline_offset_spin.setValue(cfg.baseline_alignment_offset_mm)
            self.cb_draw_ruled_lines.setChecked(cfg.draw_ruled_lines)
            self.cb_allow_ruled_overflow.setChecked(cfg.allow_ruled_overflow)
            self.unruled_spacing_spin.setValue(cfg.unruled_line_spacing_mm)
            self.scale_spin.setValue(cfg.handwriting_scale_pct)
            self.notebook_thickness_spin.setValue(cfg.notebook_thickness_mm)
            self.page_turn_delta_spin.setValue(cfg.page_turn_thickness_delta_mm)
        finally:
            self._syncing = False
        self._update_ruled_widget_states()
        self._refresh_preview_and_validation(mark_dirty=False)

    def _on_preset_changed(self, preset: str) -> None:
        if self._syncing:
            return
        st = self.container.active_state
        # Save margins from previous preset cleanly before switching
        per_map = dict(st.page_config.per_preset_margins)
        per_map[self._active_preset_key] = {
            "top": self.margin_top.value(),
            "bottom": self.margin_bottom.value(),
            "left": self.margin_left.value(),
            "right": self.margin_right.value(),
        }
        st.page_config.per_preset_margins = per_map
        th_map = dict(st.page_config.per_preset_thickness_mm)
        th_map[self._active_preset_key] = self.notebook_thickness_spin.value()
        st.page_config.per_preset_thickness_mm = th_map
        self._active_preset_key = preset

        self._syncing = True
        try:
            is_custom = preset == "Custom"
            self.width_spin.setEnabled(is_custom)
            self.height_spin.setEnabled(is_custom)
            if preset in PAPER_PRESETS:
                pw, ph = PAPER_PRESETS[preset]
                self.width_spin.setValue(pw)
                self.height_spin.setValue(ph)
            if preset in per_map:
                m = per_map[preset]
                self.margin_top.setValue(m["top"])
                self.margin_bottom.setValue(m["bottom"])
                self.margin_left.setValue(m["left"])
                self.margin_right.setValue(m["right"])
            if preset in th_map:
                self.notebook_thickness_spin.setValue(th_map[preset])
            if preset == "Record Notebook":
                self.rule_spacing_spin.setValue(RECORD_BOOK_RULE_SPACING_MM)
                rec_idx = self.rule_preset_combo.findText("7.5 mm (Record Book)")
                if rec_idx >= 0:
                    self.rule_preset_combo.setCurrentIndex(rec_idx)
        finally:
            self._syncing = False
        self._on_any_control_changed()

    def _on_rule_preset_changed(self, label: str) -> None:
        if self._syncing:
            return
        if label in RULE_SPACING_PRESETS_MM:
            self._syncing = True
            try:
                self.rule_spacing_spin.setValue(RULE_SPACING_PRESETS_MM[label])
            finally:
                self._syncing = False
        self._on_any_control_changed()

    def _on_paper_type_toggled(self) -> None:
        self._update_ruled_widget_states()
        if not self._syncing:
            self._on_any_control_changed()

    def _update_ruled_widget_states(self) -> None:
        ruled = self.rb_ruled.isChecked()
        self.rule_preset_combo.setEnabled(ruled)
        self.rule_spacing_spin.setEnabled(ruled)
        self.first_baseline_spin.setEnabled(ruled)
        self.baseline_offset_spin.setEnabled(ruled)
        self.cb_draw_ruled_lines.setEnabled(ruled)
        self.cb_allow_ruled_overflow.setEnabled(ruled)
        self.unruled_spacing_spin.setEnabled(not ruled)

    def _on_any_control_changed(self) -> None:
        if self._syncing:
            return
        self._refresh_preview_and_validation(mark_dirty=True)

    def build_page_config(self) -> PageConfig:
        """Build and validate a PageConfig from current UI inputs."""
        existing = self.container.active_state.page_config
        per_map = dict(existing.per_preset_margins)
        preset_name = self.preset_combo.currentText()
        per_map[preset_name] = {
            "top": self.margin_top.value(),
            "bottom": self.margin_bottom.value(),
            "left": self.margin_left.value(),
            "right": self.margin_right.value(),
        }
        th_map = dict(existing.per_preset_thickness_mm)
        th_map[preset_name] = self.notebook_thickness_spin.value()
        return PageConfig(
            preset=preset_name,  # type: ignore[arg-type]
            page_width_mm=self.width_spin.value(),
            page_height_mm=self.height_spin.value(),
            orientation="landscape" if self.rb_landscape.isChecked() else "portrait",
            margin_top_mm=self.margin_top.value(),
            margin_bottom_mm=self.margin_bottom.value(),
            margin_left_mm=self.margin_left.value(),
            margin_right_mm=self.margin_right.value(),
            paper_type="ruled" if self.rb_ruled.isChecked() else "unruled",
            rule_spacing_mm=self.rule_spacing_spin.value(),
            first_baseline_mm=self.first_baseline_spin.value(),
            baseline_alignment_offset_mm=self.baseline_offset_spin.value(),
            draw_ruled_lines=self.cb_draw_ruled_lines.isChecked(),
            allow_ruled_overflow=self.cb_allow_ruled_overflow.isChecked(),
            unruled_line_spacing_mm=self.unruled_spacing_spin.value(),
            base_writing_size_mm=existing.base_writing_size_mm,
            handwriting_scale_pct=self.scale_spin.value(),
            notebook_thickness_mm=self.notebook_thickness_spin.value(),
            page_turn_thickness_delta_mm=self.page_turn_delta_spin.value(),
            per_page_thickness_mm=dict(existing.per_page_thickness_mm),
            per_preset_margins=per_map,
            per_preset_thickness_mm=th_map,
            is_confirmed=existing.is_confirmed,
        )

    def _refresh_preview_and_validation(self, *, mark_dirty: bool = False) -> None:
        st = self.container.active_state
        diags = st.detected_diagrams
        inc = sum(1 for d in diags if d.inclusion_choice == "include")
        res = sum(1 for d in diags if d.inclusion_choice == "exclude_reserve_space")
        try:
            cfg = self.build_page_config()
            st.page_config = cfg
            st.gcode_config.orientation = cfg.orientation
            st.gcode_config.book_thickness_mm = cfg.book_thickness_mm
            st.gcode_config.page_turn_thickness_delta_mm = cfg.page_turn_thickness_delta_mm
            st.gcode_config.per_page_thickness_mm = dict(cfg.per_page_thickness_mm)
            if mark_dirty:
                st.dirty = True
                st.mark_gcode_outdated("Book thickness, orientation, or page configuration modified.")

            pw, ph = cfg.effective_dimensions()
            uw, uh = cfg.usable_writing_area()
            self.usable_area_lbl.setText(
                f"{uw:.1f} × {uh:.1f} mm inside sheet ({pw:.1f} × {ph:.1f} mm, {cfg.orientation.title()})"
            )

            machine = st.active_machine
            pass_cnt = 1
            usable_y = ph
            overlap = 6.0
            if machine is not None:
                ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
                span_x, span_y = ux1 - ux0, uy1 - uy0
                usable_y = span_y
                overlap = machine.multipass_overlap_mm
                needs_mp, pass_cnt, mp_msg = machine.requires_multipass(pw, ph, cfg.orientation)
                self.plate_travel_lbl.setText(
                    f"Plate: {machine.plate_x_mm:.0f} × {machine.plate_y_mm:.0f} mm  |  "
                    f"Usable Printer Travel: {span_x:.1f} × {span_y:.1f} mm"
                )
                if needs_mp:
                    self.passes_status_lbl.setText(
                        f"{pass_cnt} Passes — Repositioning Required ({mp_msg})"
                    )
                    self.passes_status_lbl.setStyleSheet("color: #9A6820; font-weight: 600;")
                else:
                    self.passes_status_lbl.setText("1 Pass — Single-pass compatible")
                    self.passes_status_lbl.setStyleSheet("color: #2E7D4F; font-weight: 600;")

                zp = machine.resolve_z_profile(book_thickness_mm=cfg.book_thickness_for_page(0))
                delta_txt = (
                    f" | Page turn: {cfg.page_turn_thickness_delta_mm:+.2f} mm/page"
                    if abs(cfg.page_turn_thickness_delta_mm) > 1e-6
                    else ""
                )
                self.z_effect_lbl.setText(
                    f"Book {zp.book_thickness_mm:.1f} mm -> Surface Z {zp.surface_z_mm:.2f} mm | "
                    f"Pen Down Z{zp.pen_down_z_mm:.2f} / Up Z{zp.pen_up_z_mm:.2f} / Safe Z{zp.safe_travel_z_mm:.2f} mm "
                    f"(Nozzle clearance: {zp.nozzle_clearance_mm:.1f} mm{delta_txt})"
                )
                self.z_effect_lbl.setStyleSheet("color: #2E7D4F; font-weight: 600;")
            else:
                self.plate_travel_lbl.setText("No active machine profile selected.")
                self.passes_status_lbl.setText("1 Pass (unverified machine)")
                self.z_effect_lbl.setText(
                    f"Book thickness: {cfg.book_thickness_mm:.1f} mm (no machine Z profile active)."
                )

            self.preview_widget.set_config(
                cfg,
                included_diagrams=inc,
                reserved_diagrams=res,
                usable_travel_y_mm=usable_y,
                overlap_mm=overlap,
                pass_count=pass_cnt,
            )

            bed_warn = check_printer_bed_warning(self.container, cfg, include_calibration_notice=False)
            if bed_warn:
                self.bed_status_lbl.setText(bed_warn)
                self.bed_status_lbl.setStyleSheet("color: #9A6820; font-weight: 600;")
            else:
                self.bed_status_lbl.setText(
                    "Sheet fits active printable area; Z offset compensated automatically from persistent profile."
                )
                self.bed_status_lbl.setStyleSheet("color: #2E7D4F; font-weight: 600;")

            overflows, ruled_msg = cfg.check_ruled_overflow()
            if overflows:
                self.validation_lbl.setText(f"Notice: {ruled_msg}")
                self.validation_lbl.setStyleSheet("color: #9A6820; font-weight: 600;")
            else:
                self.validation_lbl.setText("Valid configuration ready to generate handwriting preview.")
                self.validation_lbl.setStyleSheet("color: #2E7D4F; font-weight: 600;")
            self.generate_btn.setEnabled(True)
        except Exception as exc:
            self.usable_area_lbl.setText("Invalid margins, dimensions, or book thickness")
            self.z_effect_lbl.setText("")
            self.bed_status_lbl.setText("")
            self.validation_lbl.setText(f"Configuration error: {exc}")
            self.validation_lbl.setStyleSheet("color: #B93838; font-weight: 600;")
            self.generate_btn.setEnabled(False)

    def _on_confirm_and_generate(self) -> None:
        st = self.container.active_state
        if not st.document_text.strip() and not st.detected_diagrams:
            QMessageBox.warning(
                self,
                "Nothing to Generate",
                "Enter or import text (or select a diagram) before generating handwriting.",
            )
            return

        try:
            cfg = self.build_page_config()
        except Exception as exc:
            QMessageBox.warning(self, "Invalid Page Configuration", str(exc))
            return

        profile_name = st.active_profile.name if st.active_profile else "Default Vector Style"
        diags = st.detected_diagrams
        inc = sum(1 for d in diags if d.inclusion_choice == "include")
        res = sum(1 for d in diags if d.inclusion_choice == "exclude_reserve_space")
        expected_pages = estimate_expected_pages(st.document_text, cfg)
        bed_warn = check_printer_bed_warning(self.container, cfg)
        _, ruled_warn = cfg.check_ruled_overflow()

        dlg = LayoutConfirmationDialog(
            page_config=cfg,
            profile_name=profile_name,
            expected_pages=expected_pages,
            included_diagrams=inc,
            reserved_diagrams=res,
            bed_warning=bed_warn,
            ruled_warning=ruled_warn,
            parent=self,
        )
        if dlg.exec() != LayoutConfirmationDialog.DialogCode.Accepted:
            return

        cfg.is_confirmed = True
        st.page_config = cfg
        st.dirty = True

        expected_text = st.document_text
        expected_rev = int(getattr(st, "_text_revision", 0))

        def _work():
            return generate_trajectories_sync(self.container, text_override=expected_text)

        def _done(result) -> None:
            cur_st = self.container.active_state
            cur_rev = int(getattr(cur_st, "_text_revision", 0))
            if cur_rev != expected_rev or cur_st.document_text != expected_text:
                # Discard stale background synthesis result so newer edits are never overwritten
                self.status_message.emit(
                    "Discarded outdated handwriting synthesis result because document text changed."
                )
                return
            drawing_doc, trajectories = result
            cur_st.drawing_document = drawing_doc
            cur_st.trajectories = trajectories
            cur_st.generated_text_revision = expected_rev
            cur_st.dirty = True
            self.state_changed.emit()
            self.status_message.emit(
                f"Generated {trajectories.total_pages} page(s), "
                f"{trajectories.total_writing_length_mm():.1f} mm total writing path."
            )
            self.navigate_requested.emit("handwriting_preview")

        self.run_background(_work, busy_message="Synthesizing configured vector handwriting...", on_success=_done)
