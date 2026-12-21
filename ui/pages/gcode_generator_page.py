"""Page 10: G-Code Generator — produce, validate, inspect, and export plotting G-code."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.container import ServiceContainer
from core.document.editor_session import ensure_drawing_document
from core.gcode.compatibility import (
    build_inspection_preview_gcode,
    compare_gcode_files,
    evaluate_gcode_compatibility,
)
from core.gcode.models import GCodeGenerationConfig, GeneratedGCode
from core.printer.multipass import MultiPassDocumentPlan
from core.security import atomic_write_text
from ui.dialogs.confirm_dialog import confirm_destructive_action
from ui.dialogs.reposition_checkpoint_dialog import RepositionCheckpointDialog
from ui.pages.base_page import BasePage


class GCodeGeneratorPage(BasePage):
    page_key = "gcode_generator"
    page_title = "G-Code Generator"
    page_subtitle = (
        "Convert synthesized trajectories into metric absolute G-code (single or multi-pass), "
        "run safety validation, and export validated files"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        self.gen_btn = QPushButton("Generate & Validate")
        self.gen_btn.setToolTip(
            "Generate & Validate G-code\n"
            "Generates G-code from the current handwriting and diagram trajectories,\n"
            "then runs safety and machine-boundary validation.\n"
            "• Generates new in-memory G-code: Yes\n"
            "• Validates generated G-code: Yes\n"
            "• Exports or overwrites disk files: No"
        )
        self.gen_btn.clicked.connect(self._generate)

        self.validate_btn = QPushButton("Validate G-code")
        self.validate_btn.setProperty("secondary", True)
        self.validate_btn.setToolTip(
            "Validate Existing G-code\n"
            "Checks the currently generated G-code for malformed commands, unsafe\n"
            "movements, out-of-bounds coordinates, and invalid pen-lift operations\n"
            "without regenerating trajectories.\n"
            "• Generates new G-code: No\n"
            "• Validates existing G-code: Yes\n"
            "• Overwrites anything: No"
        )
        self.validate_btn.clicked.connect(self._validate_existing)

        self.sim_btn = QPushButton("Preview G-code")
        self.sim_btn.setProperty("secondary", True)
        self.sim_btn.setToolTip(
            "Preview G-code in Simulator\n"
            "Opens the G-Code Simulator using the currently generated machine\n"
            "trajectories to inspect bounds, pen-up travel, and Y-axis passes.\n"
            "• Generates new G-code: No\n"
            "• Validates / modifies files: No"
        )
        self.sim_btn.clicked.connect(lambda: self.navigate_requested.emit("gcode_simulator"))

        self.checkpoint_btn = QPushButton("Checkpoints...")
        self.checkpoint_btn.setProperty("secondary", True)
        self.checkpoint_btn.setToolTip(
            "Inspect Multi-Pass Repositioning Checkpoints\n"
            "Opens the manual notebook repositioning guide and settling timer\n"
            "details between Y-axis passes.\n"
            "• Generates / validates / overwrites: No (inspection only)"
        )
        self.checkpoint_btn.setEnabled(False)
        self.checkpoint_btn.clicked.connect(self._inspect_checkpoint)

        self.export_pass_btn = QPushButton("Export Passes")
        self.export_pass_btn.setProperty("secondary", True)
        self.export_pass_btn.setVisible(False)
        self.export_pass_btn.setEnabled(False)

        self.compat_btn = QPushButton("Compat Report")
        self.compat_btn.setProperty("secondary", True)
        self.compat_btn.setToolTip(
            "Show Slicer, Viewer & Firmware Compatibility Report\n"
            "Displays Anycubic Slicer Next vs Generic Viewer vs Kobra 2 Neo\n"
            "firmware readiness, heater state (0C), and Spider vs plotter analysis.\n"
            "• Generates / validates / overwrites: No (inspection report only)"
        )
        self.compat_btn.clicked.connect(self._show_compatibility_report)

        self.export_btn = QPushButton("Export G-code")
        self.export_btn.setToolTip(
            "Export Combined Validated G-code\n"
            "Exports the entire multi-page document as ONE combined validated\n"
            ".gcode file with safe XY homing and 3s transition waits.\n"
            "• Generates new G-code: No (requires up-to-date validated G-code)\n"
            "• Validates before export: Requires passing validation\n"
            "• Overwrites existing files: Never silently (asks before replacing)"
        )
        self.export_btn.clicked.connect(self._export_gcode)

        self.header_actions.setSpacing(6)
        for btn in (
            self.gen_btn,
            self.validate_btn,
            self.sim_btn,
            self.compat_btn,
            self.checkpoint_btn,
            self.export_btn,
        ):
            btn.setFixedHeight(32)
            btn.setToolTipDuration(15000)
            btn.setStyleSheet("padding: 4px 10px;")
            self.header_actions.addWidget(btn)

        self.outdated_banner = QLabel(
            "⚠ Document geometry or settings changed since this G-code was generated. "
            "Click 'Generate & Validate' to update before exporting."
        )
        self.outdated_banner.setWordWrap(True)
        self.outdated_banner.setStyleSheet(
            "background-color: #FEF3C7; color: #92400E; border: 1px solid #F59E0B; "
            "border-radius: 6px; padding: 6px 10px; font-weight: 600;"
        )
        self.outdated_banner.setVisible(False)
        self.root_layout.addWidget(self.outdated_banner)

        self.approval_bar = QWidget()
        app_lay = QHBoxLayout(self.approval_bar)
        app_lay.setContentsMargins(8, 6, 8, 6)
        self.approval_lbl = QLabel(
            "Preview approval required before exporting G-code: inspect layout, bounds, and book thickness first."
        )
        self.approval_lbl.setWordWrap(True)
        self.approval_lbl.setStyleSheet(
            "background-color: #FEF3C7; color: #92400E; border: 1px solid #F59E0B; "
            "border-radius: 6px; padding: 6px 10px; font-weight: 600;"
        )
        self.review_preview_btn = QPushButton("Review & Approve in Preview →")
        self.review_preview_btn.setProperty("secondary", True)
        self.review_preview_btn.clicked.connect(lambda: self.navigate_requested.emit("handwriting_preview"))
        app_lay.addWidget(self.approval_lbl, 1)
        app_lay.addWidget(self.review_preview_btn)
        self.approval_bar.setVisible(False)
        self.root_layout.addWidget(self.approval_bar)

        opts_row = QHBoxLayout()
        self.cb_pause = QCheckBox("Auto Home + 3s Transition Wait Between Sections/Pages")
        self.cb_pause.setChecked(True)
        self.cb_pause.setToolTip(
            "Lifts pen, safely homes XY (G28 X Y), waits 3 seconds (G4 P3000),\n"
            "performs tiny positioning indication dot, and combines all sections/pages in ONE file."
        )
        self.cb_accel = QCheckBox("Emit M204 Acceleration Limit")
        self.cb_accel.setChecked(True)

        self._user_edited_speeds = False
        self.write_speed_spin = QDoubleSpinBox()
        self.write_speed_spin.setRange(60.0, 12000.0)
        self.write_speed_spin.setSingleStep(100.0)
        self.write_speed_spin.setDecimals(0)
        self.write_speed_spin.setSuffix(" mm/min")
        self.write_speed_spin.setValue(3000.0)
        self.write_speed_spin.setToolTip("Configured handwriting speed (F feedrate during pen-down moves).")
        self.write_speed_spin.valueChanged.connect(lambda _v: setattr(self, "_user_edited_speeds", True))

        self.travel_speed_spin = QDoubleSpinBox()
        self.travel_speed_spin.setRange(60.0, 18000.0)
        self.travel_speed_spin.setSingleStep(200.0)
        self.travel_speed_spin.setDecimals(0)
        self.travel_speed_spin.setSuffix(" mm/min")
        self.travel_speed_spin.setValue(7200.0)
        self.travel_speed_spin.setToolTip("Configured non-writing rapid travel speed (F feedrate during G0 moves).")
        self.travel_speed_spin.valueChanged.connect(lambda _v: setattr(self, "_user_edited_speeds", True))

        self.z_speed_spin = QDoubleSpinBox()
        self.z_speed_spin.setRange(30.0, 3000.0)
        self.z_speed_spin.setSingleStep(50.0)
        self.z_speed_spin.setDecimals(0)
        self.z_speed_spin.setSuffix(" mm/min")
        self.z_speed_spin.setValue(1200.0)
        self.z_speed_spin.setToolTip("Configured Z-axis pen lift and lower feedrate.")
        self.z_speed_spin.valueChanged.connect(lambda _v: setattr(self, "_user_edited_speeds", True))

        self.export_target_combo = QComboBox()
        self.export_target_combo.addItem("Target: Native Pen Plotter G-code", "native_plotter")
        self.export_target_combo.addItem("Target: Inspection & Preview Export (Annotated)", "inspection_preview")
        self.summary_label = QLabel("Click 'Generate & Validate' to compile current trajectories.")
        self.summary_label.setWordWrap(True)
        opts_row.addWidget(self.cb_pause)
        opts_row.addWidget(self.cb_accel)
        opts_row.addWidget(self.export_target_combo)
        opts_row.addWidget(self.summary_label, 1)
        self.root_layout.addLayout(opts_row)

        speed_row = QHBoxLayout()
        speed_row.addWidget(QLabel("Write Speed:"))
        speed_row.addWidget(self.write_speed_spin)
        speed_row.addWidget(QLabel("Travel Speed:"))
        speed_row.addWidget(self.travel_speed_spin)
        speed_row.addWidget(QLabel("Z Speed:"))
        speed_row.addWidget(self.z_speed_spin)
        speed_row.addStretch(1)
        self.root_layout.addLayout(speed_row)

        split = QHBoxLayout()

        # Left: validation issues
        val_box = QGroupBox("Safety Validation Report")
        val_lay = QVBoxLayout(val_box)
        self.val_table = QTableWidget(0, 4)
        self.val_table.setHorizontalHeaderLabels(["Severity", "Line", "Code", "Message"])
        self.val_table.horizontalHeader().setStretchLastSection(True)
        val_lay.addWidget(self.val_table)
        split.addWidget(val_box, 2)

        # Right: G-code text preview
        code_box = QGroupBox("Generated G-Code Output")
        code_lay = QVBoxLayout(code_box)
        self.gcode_view = QPlainTextEdit()
        self.gcode_view.setReadOnly(True)
        code_lay.addWidget(self.gcode_view)
        split.addWidget(code_box, 3)

        self.root_layout.addLayout(split, 1)
        container.editor_bridge.document_changed.connect(self._on_external_doc_changed)

    def _sync_speed_controls_from_machine(self) -> None:
        machine = self.container.active_state.active_machine
        if machine is None:
            return
        self.write_speed_spin.setMaximum(machine.max_xy_speed_mm_min)
        self.travel_speed_spin.setMaximum(machine.max_xy_speed_mm_min)
        self.z_speed_spin.setMaximum(machine.max_z_speed_mm_min)
        if not self._user_edited_speeds:
            for spin, val in (
                (self.write_speed_spin, machine.writing_speed_mm_min),
                (self.travel_speed_spin, machine.travel_speed_mm_min),
                (self.z_speed_spin, machine.z_speed_mm_min),
            ):
                spin.blockSignals(True)
                spin.setValue(val)
                spin.blockSignals(False)

    def on_activated(self) -> None:
        st = self.container.active_state
        ensure_drawing_document(st)
        self._sync_speed_controls_from_machine()
        gen = st.generated_gcode
        if gen is not None:
            self._populate(gen)
        else:
            self.summary_label.setText("Click 'Generate & Validate' to compile current trajectories.")
            self.val_table.setRowCount(0)
            self.gcode_view.clear()
        self._refresh_action_states()

    def _on_external_doc_changed(self) -> None:
        self._refresh_action_states()

    def _refresh_action_states(self) -> None:
        st = self.container.active_state
        gen = st.generated_gcode
        has_traj = bool(st.trajectories and st.trajectories.pages)
        has_machine = st.active_machine is not None
        has_gen = gen is not None
        is_outdated = bool(has_gen and st.gcode_outdated)
        is_valid = bool(has_gen and gen.validation_report.is_valid)
        is_approved = bool(st.preview_approved)

        self.outdated_banner.setVisible(is_outdated)
        self.approval_bar.setVisible(has_traj and not is_approved)
        self.gen_btn.setEnabled(has_traj and has_machine)
        self.validate_btn.setEnabled(has_gen and has_machine)
        self.sim_btn.setEnabled(has_gen and has_machine)
        self.checkpoint_btn.setEnabled(bool(has_gen and gen.pause_count > 0))
        self.export_btn.setEnabled(has_gen and is_valid and not is_outdated and is_approved)
        self.export_pass_btn.setEnabled(False)

    def _generate(self) -> None:
        st = self.container.active_state
        doc = ensure_drawing_document(st)
        if doc is not None:
            st.trajectories = doc.to_document_trajectories()
        if st.trajectories is None or not st.trajectories.pages:
            QMessageBox.warning(self, "No Trajectories", "Configure Page & generate handwriting first.")
            return
        if st.active_machine is None:
            QMessageBox.warning(self, "No Machine Profile", "Configure a machine profile first.")
            return

        self._sync_speed_controls_from_machine()
        cfg = GCodeGenerationConfig(
            orientation=st.page_config.orientation,
            book_thickness_mm=st.page_config.book_thickness_mm,
            page_turn_thickness_delta_mm=st.page_config.page_turn_thickness_delta_mm,
            per_page_thickness_mm=dict(st.page_config.per_page_thickness_mm),
            writing_speed_mm_min=self.write_speed_spin.value(),
            travel_speed_mm_min=self.travel_speed_spin.value(),
            z_speed_mm_min=self.z_speed_spin.value(),
            include_page_pause=self.cb_pause.isChecked(),
            emit_accel_limits=self.cb_accel.isChecked(),
        )
        st.gcode_config = cfg
        traj = st.trajectories
        machine = st.active_machine

        def _work():
            return self.container.gcode_generator.generate(traj, machine, cfg)

        def _done(gen: GeneratedGCode) -> None:
            st.generated_gcode = gen
            st.gcode_outdated = False
            st.gcode_outdated_reason = ""
            self._populate(gen)
            self._refresh_action_states()
            self.state_changed.emit()
            self.status_message.emit(
                f"G-code generated: Valid={gen.validation_report.is_valid}, "
                f"Pages={gen.page_count}, Lifts={gen.pen_lifts}"
            )

        self.run_background(_work, busy_message="Generating and validating G-code...", on_success=_done)

    def _validate_existing(self) -> None:
        """Validate the currently generated G-code without regenerating it."""
        st = self.container.active_state
        gen = st.generated_gcode
        machine = st.active_machine
        if gen is None:
            QMessageBox.warning(self, "No G-Code", "Generate G-code first before validating.")
            return
        if machine is None:
            QMessageBox.warning(self, "No Machine Profile", "Configure a machine profile first.")
            return

        report = self.container.gcode_validator.validate(
            gen.combined_gcode,
            machine,
        )
        gen.validation_report = report
        self._populate(gen)
        self._refresh_action_states()
        status = "PASSED" if report.is_valid else f"FAILED ({report.error_count} error(s))"
        self.status_message.emit(f"Validated existing G-code: {status}, {report.warning_count} warning(s).")

    def _populate(self, gen: GeneratedGCode) -> None:
        rep = gen.validation_report
        status = "PASSED" if rep.is_valid else f"FAILED ({rep.error_count} errors)"
        mp_tag = f" | Passes: {gen.pass_count}, Pauses: {gen.pause_count}" if gen.pass_count > gen.page_count else ""
        stale_tag = " [OUTDATED]" if self.container.active_state.gcode_outdated else ""
        thick_mm = self.container.active_state.page_config.book_thickness_mm
        pause_mode = gen.pause_command_used or "SEPARATE_FILES"
        self.summary_label.setText(
            f"Validation: {status}{stale_tag} | Pages: {gen.page_count}{mp_tag} | "
            f"Book: {thick_mm:.1f} mm | Pause: {pause_mode} | "
            f"Write: {gen.total_writing_length_mm:.1f} mm | "
            f"Lifts: {gen.pen_lifts} | Est. Time: {gen.estimated_duration_s:.1f} s [ESTIMATE]"
        )

        issues = rep.errors + rep.warnings
        self.val_table.setRowCount(len(issues))
        for r, issue in enumerate(issues):
            self.val_table.setItem(r, 0, QTableWidgetItem(issue.severity))
            self.val_table.setItem(r, 1, QTableWidgetItem(str(issue.line_number)))
            self.val_table.setItem(r, 2, QTableWidgetItem(issue.code))
            self.val_table.setItem(r, 3, QTableWidgetItem(issue.message))

        lines = gen.combined_gcode.splitlines()
        if len(lines) > 5000:
            preview = "\n".join(lines[:5000]) + f"\n... ({len(lines) - 5000} more lines truncated in viewer)"
        else:
            preview = gen.combined_gcode
        self.gcode_view.setPlainText(preview)

    def _inspect_checkpoint(self) -> None:
        gen = self.container.active_state.generated_gcode
        if gen is None or not gen.multipass_plan:
            return
        plan = MultiPassDocumentPlan.model_validate(gen.multipass_plan)
        if not plan.checkpoints:
            QMessageBox.information(self, "Single Pass", "No repositioning checkpoints required.")
            return
        dlg = RepositionCheckpointDialog(
            plan.checkpoints[0],
            preview_next_callback=lambda _p_idx: self.navigate_requested.emit("gcode_simulator"),
            parent=self,
        )
        dlg.exec()

    def _confirm_overwrite_if_needed(self, paths: list[Path]) -> bool:
        existing = [p for p in paths if p.exists()]
        if not existing:
            return True
        names = "\n".join(f"- {p.name}" for p in existing[:6])
        return confirm_destructive_action(
            self,
            "Confirm Overwrite",
            f"The following G-code file(s) already exist:\n{names}\n\nReplace existing file(s)?",
        )

    def _export_per_pass_files(self) -> None:
        st = self.container.active_state
        gen = st.generated_gcode
        machine = st.active_machine
        if gen is None or len(gen.per_pass_gcode) <= 1:
            return
        if st.gcode_outdated:
            QMessageBox.warning(
                self,
                "Outdated G-Code",
                "Document geometry changed since G-code was generated. Click 'Generate & Validate' first.",
            )
            return
        if not st.preview_approved:
            QMessageBox.warning(
                self,
                "Preview Approval Required",
                "Please review and approve the handwriting preview before exporting G-code.",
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
                    "Export Blocked — Safety Validation Failed",
                    "Cannot export per-pass G-code until all safety checks pass:\n\n• " + "\n• ".join(reasons),
                )
                return
        out_dir = QFileDialog.getExistingDirectory(
            self,
            "Select Folder for Per-Pass G-Code Files",
            str(self.container.config.projects_dir),
        )
        if not out_dir:
            return
        out_path = Path(out_dir)
        targets = [out_path / f"handwrite_pass_{idx + 1}.gcode" for idx in range(len(gen.per_pass_gcode))]
        if not self._confirm_overwrite_if_needed(targets):
            return
        for target, pass_gcode in zip(targets, gen.per_pass_gcode):
            atomic_write_text(target, pass_gcode)
        self.status_message.emit(f"Exported {len(targets)} separate per-pass G-code files to {out_path.name}")
        QMessageBox.information(
            self,
            "Per-Pass G-Code Exported",
            "Exported separate safe per-pass G-code files:\n"
            + "\n".join(f"- {t.name}" for t in targets)
            + "\n\nReposition the notebook manually before running each subsequent pass file.",
        )

    def _show_compatibility_report(self) -> None:
        st = self.container.active_state
        gen = st.generated_gcode
        machine = st.active_machine
        target = self.export_target_combo.currentData() or "native_plotter"
        gcode_txt = gen.combined_gcode if gen is not None else ""
        if target == "inspection_preview" and gen is not None and machine is not None:
            gcode_txt = build_inspection_preview_gcode(gcode_txt, machine, generated=gen)

        rep = evaluate_gcode_compatibility(
            gcode_txt,
            machine,
            export_target=target,  # type: ignore[arg-type]
            validation_report=(gen.validation_report if gen else None),
            gcode_outdated=st.gcode_outdated,
        )
        sections = [rep.format_text()]

        # If workspace has Spider-0.2-19m-PLA.gcode and handwrite_job.gcode, show empirical comparison
        root_dir = Path(__file__).resolve().parent.parent.parent
        hw_sample = root_dir / "handwrite_job.gcode"
        sp_sample = root_dir / "Spider-0.2-19m-PLA.gcode"
        if hw_sample.exists() and sp_sample.exists():
            cmp_rep = compare_gcode_files(hw_sample, sp_sample)
            sections.append(
                "\n=== Empirical Comparison: handwrite_job.gcode vs Spider-0.2-19m-PLA.gcode ===\n"
                + cmp_rep.summary_text
                + "\n"
                + "\n".join(f"• {d}" for d in cmp_rep.slicer_import_differences)
            )

        dlg = QDialog(self)
        dlg.setWindowTitle("G-Code & Anycubic Slicer Next Compatibility Report")
        dlg.resize(760, 560)
        lay = QVBoxLayout(dlg)
        txt = QPlainTextEdit()
        txt.setReadOnly(True)
        txt.setPlainText("\n".join(sections))
        lay.addWidget(txt, 1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dlg.accept)
        lay.addWidget(close_btn)
        dlg.exec()

    def _export_gcode(self) -> None:
        st = self.container.active_state
        gen = st.generated_gcode
        machine = st.active_machine
        if gen is None:
            QMessageBox.warning(self, "Nothing Generated", "Generate & validate G-code first.")
            return
        if st.gcode_outdated:
            QMessageBox.warning(
                self,
                "Outdated G-Code",
                "Document geometry changed since G-code was generated. Click 'Generate & Validate' first.",
            )
            return
        if not st.preview_approved:
            QMessageBox.warning(
                self,
                "Preview Approval Required",
                "Inspect and approve the handwriting preview before exporting G-code.",
            )
            return

        target = self.export_target_combo.currentData() or "native_plotter"
        if target == "inspection_preview":
            if machine is None:
                QMessageBox.warning(self, "No Machine Profile", "Select a machine profile first.")
                return
            out_str, _ = QFileDialog.getSaveFileName(
                self,
                "Export Inspection & Preview G-Code (Viewing Only)",
                str(self.container.config.projects_dir / "handwrite_inspection_preview.gcode"),
                "G-Code Files (*.gcode)",
            )
            if not out_str:
                return
            dest = Path(out_str)
            if not self._confirm_overwrite_if_needed([dest]):
                return
            preview_txt = build_inspection_preview_gcode(gen.combined_gcode, machine, generated=gen)
            atomic_write_text(dest, preview_txt)
            self.status_message.emit(f"Exported annotated Inspection & Preview G-code to {dest.name}")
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
                    "Export Blocked — Safety Validation Failed",
                    "Cannot export G-code until all safety checks pass:\n\n• " + "\n• ".join(reasons),
                )
                return

        out_str, _ = QFileDialog.getSaveFileName(
            self,
            "Export Validated G-Code",
            str(self.container.config.projects_dir / "handwrite_job.gcode"),
            "G-Code Files (*.gcode)",
        )
        if not out_str:
            return
        dest = Path(out_str)
        if not self._confirm_overwrite_if_needed([dest]):
            return
        atomic_write_text(dest, gen.combined_gcode)
        self.status_message.emit(
            f"Exported combined {gen.page_count}-page validated G-code to {dest.name}"
        )
