"""Page 3: Multi-Image Sample Upload, Processing & Consolidated Profile Analysis."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.handwriting.aggregator import CharacterCoverageReport, aggregate_samples_into_profile
from core.handwriting.preprocessing import PreprocessingConfig, load_image_bgr
from core.handwriting.profile import HandwritingProfile
from core.handwriting.sample_collection import (
    MAX_SAMPLES_PER_PROFILE,
    HandwritingSampleItem,
    ProcessedSampleOutput,
    SampleCollection,
    _apply_user_transform,
    process_sample_item,
)
from core.security import sanitize_filename
from ui.dialogs.image_crop_dialog import ImageCropDialog
from ui.pages.base_page import BasePage
from ui.widgets.canvas_viewer import ZoomPanImageViewer, bgr_to_qimage


class SampleAnalysisPage(BasePage):
    page_key = "sample_analysis"
    page_title = "Sample Upload and Analysis"
    page_subtitle = (
        "Upload up to 7 handwriting images, inspect/rotate/crop samples, "
        "extract centerline strokes & variants, and consolidate into one profile"
    )

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        self.collection = SampleCollection(max_samples=MAX_SAMPLES_PER_PROFILE)
        self._processed_outputs: dict[str, ProcessedSampleOutput] = {}
        self._consolidated_profile: HandwritingProfile | None = None
        self._coverage_report: CharacterCoverageReport | None = None
        self._last_cleaned_path: str | None = None
        self._syncing_transcript = False

        # Header actions
        red_btn = QPushButton("Open in Red Ink Removal")
        red_btn.setProperty("secondary", True)
        red_btn.clicked.connect(lambda: self.navigate_requested.emit("red_ink"))
        add_multi_btn = QPushButton("Add Sample Images (up to 7)...")
        add_multi_btn.clicked.connect(self._browse_multiple_samples)
        self.header_actions.addWidget(red_btn)
        self.header_actions.addWidget(add_multi_btn)

        main_row = QHBoxLayout()

        # Left column: Sample Collection (max 7), per-sample manipulation, preprocessing options
        left_col = QVBoxLayout()

        coll_box = QGroupBox("Uploaded Handwriting Samples")
        coll_lay = QVBoxLayout(coll_box)

        top_info = QHBoxLayout()
        self.counter_lbl = QLabel(self.collection.count_label())
        self.counter_lbl.setStyleSheet("font-weight: 700;")
        top_info.addWidget(self.counter_lbl)
        top_info.addStretch()
        coll_lay.addLayout(top_info)

        self.samples_list = QListWidget()
        self.samples_list.setIconSize(QSize(54, 42))
        self.samples_list.currentItemChanged.connect(self._on_sample_selected)
        coll_lay.addWidget(self.samples_list, 1)

        # Row 1 of sample tools
        tools_1 = QHBoxLayout()
        self.btn_rot_l = QPushButton("↺ -90°")
        self.btn_rot_l.setProperty("secondary", True)
        self.btn_rot_l.clicked.connect(lambda: self._rotate_selected(-90))
        self.btn_rot_r = QPushButton("↻ +90°")
        self.btn_rot_r.setProperty("secondary", True)
        self.btn_rot_r.clicked.connect(lambda: self._rotate_selected(90))
        self.btn_crop = QPushButton("Crop...")
        self.btn_crop.setProperty("secondary", True)
        self.btn_crop.clicked.connect(self._crop_selected)
        self.btn_replace = QPushButton("Replace...")
        self.btn_replace.setProperty("secondary", True)
        self.btn_replace.clicked.connect(self._replace_selected)
        for b in (self.btn_rot_l, self.btn_rot_r, self.btn_crop, self.btn_replace):
            tools_1.addWidget(b)
        coll_lay.addLayout(tools_1)

        # Row 2 of sample tools
        tools_2 = QHBoxLayout()
        self.btn_up = QPushButton("Move Up")
        self.btn_up.setProperty("secondary", True)
        self.btn_up.clicked.connect(lambda: self._move_selected(-1))
        self.btn_down = QPushButton("Move Down")
        self.btn_down.setProperty("secondary", True)
        self.btn_down.clicked.connect(lambda: self._move_selected(1))
        self.btn_toggle_inc = QPushButton("Exclude / Include")
        self.btn_toggle_inc.setProperty("secondary", True)
        self.btn_toggle_inc.clicked.connect(self._toggle_include_selected)
        self.btn_remove = QPushButton("Remove")
        self.btn_remove.setProperty("danger", True)
        self.btn_remove.clicked.connect(self._remove_selected)
        for b in (self.btn_up, self.btn_down, self.btn_toggle_inc, self.btn_remove):
            tools_2.addWidget(b)
        coll_lay.addLayout(tools_2)

        left_col.addWidget(coll_box, 2)

        # Profile & Preprocessing Settings
        cfg_box = QGroupBox("Sample Transcript & Consolidated Profile Settings")
        form = QFormLayout(cfg_box)

        self.profile_name_edit = QLineEdit()
        self.profile_name_edit.setPlaceholderText("e.g., My Natural Cursive Profile")
        self.transcript_edit = QTextEdit()
        self.transcript_edit.setMaximumHeight(74)
        self.transcript_edit.setPlaceholderText(
            "Optional transcript for the selected sample image (enables glyph & ligature mapping)..."
        )
        self.transcript_edit.textChanged.connect(self._on_transcript_edited)

        self.cb_perspective = QCheckBox("Auto Perspective Correction")
        self.cb_perspective.setChecked(True)
        self.cb_deskew = QCheckBox("Auto Orientation / Deskew")
        self.cb_deskew.setChecked(True)
        self.cb_lighting = QCheckBox("Background & Lighting Normalization")
        self.cb_lighting.setChecked(True)
        self.cb_ruled = QCheckBox("Detect & Remove Ruled Lines")
        self.cb_ruled.setChecked(True)

        form.addRow("Profile Name:", self.profile_name_edit)
        form.addRow("Sample Transcript:", self.transcript_edit)
        form.addRow(self.cb_perspective)
        form.addRow(self.cb_deskew)
        form.addRow(self.cb_lighting)
        form.addRow(self.cb_ruled)
        left_col.addWidget(cfg_box)

        action_row = QHBoxLayout()
        self.analyze_btn = QPushButton("Analyze Samples & Consolidate")
        self.analyze_btn.clicked.connect(self._run_analysis)
        self.save_btn = QPushButton("Save Consolidated Profile")
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self._save_profile)
        action_row.addWidget(self.analyze_btn)
        action_row.addWidget(self.save_btn)
        left_col.addLayout(action_row)

        main_row.addLayout(left_col, 2)

        # Right column: Selected sample image preview + consolidated summary & coverage report
        right_col = QVBoxLayout()
        view_box = QGroupBox("Sample Preview & Segmented Stroke Overlay")
        view_lay = QVBoxLayout(view_box)
        view_bar = QHBoxLayout()
        self.cb_show_processed = QCheckBox("Show Processed Segmentation Overlay (when analyzed)")
        self.cb_show_processed.setChecked(True)
        self.cb_show_processed.toggled.connect(lambda: self._refresh_viewer())
        view_bar.addWidget(self.cb_show_processed)
        view_bar.addStretch()
        view_lay.addLayout(view_bar)

        self.viewer = ZoomPanImageViewer()
        view_lay.addWidget(self.viewer, 1)
        right_col.addWidget(view_box, 3)

        res_box = QGroupBox("Consolidated Style Analysis & Character Coverage Report")
        res_lay = QVBoxLayout(res_box)
        self.results_text = QTextEdit()
        self.results_text.setReadOnly(True)
        res_lay.addWidget(self.results_text)
        right_col.addWidget(res_box, 2)

        main_row.addLayout(right_col, 3)
        self.root_layout.addLayout(main_row, 1)
        self._update_sample_buttons()

    def on_activated(self) -> None:
        cleaned = self.container.active_state.cleaned_sample_path
        if cleaned and Path(cleaned).exists() and cleaned != self._last_cleaned_path:
            self._last_cleaned_path = cleaned
            self.add_image_paths([Path(cleaned)], interactive=False)

    def _browse_multiple_samples(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Handwriting Sample Images (Max 7)",
            str(self.container.config.workspace_root),
            "Images (*.jpg *.jpeg *.png *.tiff *.tif *.bmp)",
        )
        if not paths:
            return
        self.add_image_paths([Path(p) for p in paths], interactive=True)

    def add_image_paths(self, paths: list[Path], *, interactive: bool = True) -> tuple[list[HandwritingSampleItem], list[str]]:
        """Programmatically or interactively add sample images while enforcing the 7-sample cap."""
        added, rejected = self.collection.add_samples(
            paths,
            max_bytes=self.container.config.max_upload_bytes,
            max_pixels=self.container.config.max_image_pixels,
        )
        self._refresh_sample_list(select_id=added[-1].sample_id if added else None)
        if added and not self.profile_name_edit.text().strip():
            self.profile_name_edit.setText(Path(added[0].original_path).stem.replace("_cleaned", ""))
        self.save_btn.setEnabled(False)
        if rejected and interactive:
            QMessageBox.warning(
                self,
                "Some Samples Rejected",
                "\n".join(rejected),
            )
        if added:
            self.status_message.emit(f"Added {len(added)} handwriting sample(s). {self.collection.count_label()}")
        return added, rejected

    def _current_sample_item(self) -> HandwritingSampleItem | None:
        cur = self.samples_list.currentItem()
        if cur is None:
            return None
        sid = cur.data(Qt.ItemDataRole.UserRole)
        return self.collection.get(sid)

    def _refresh_sample_list(self, *, select_id: str | None = None) -> None:
        prev_id = select_id or (self._current_sample_item().sample_id if self._current_sample_item() else None)
        self.counter_lbl.setText(self.collection.count_label())
        self.samples_list.blockSignals(True)
        self.samples_list.clear()
        target_row = 0
        for idx, s in enumerate(self.collection.samples):
            fname = Path(s.original_path).name
            rot_tag = f" | Rot {s.rotation_deg}°" if s.rotation_deg else ""
            crop_tag = " | Cropped" if s.crop_rect else ""
            q_tag = f" | Q={s.quality_score:.2f} ({s.char_count}ch)" if s.features else ""
            label = f"{idx + 1}. {fname} [{s.status.upper()}]{rot_tag}{crop_tag}{q_tag}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, s.sample_id)
            try:
                out = self._processed_outputs.get(s.sample_id)
                thumb_bgr = (
                    out.display_bgr
                    if (out is not None and out.display_bgr is not None)
                    else _apply_user_transform(
                        load_image_bgr(
                            s.original_path,
                            max_bytes=self.container.config.max_upload_bytes,
                            max_pixels=self.container.config.max_image_pixels,
                        ),
                        s,
                    )
                )
                qimg = bgr_to_qimage(thumb_bgr)
                item.setIcon(QIcon(QPixmap.fromImage(qimg).scaled(54, 42, Qt.AspectRatioMode.KeepAspectRatio)))
            except Exception:
                pass
            self.samples_list.addItem(item)
            if prev_id and s.sample_id == prev_id:
                target_row = idx

        self.samples_list.blockSignals(False)
        if self.collection.samples:
            self.samples_list.setCurrentRow(target_row)
            self._on_sample_selected(self.samples_list.currentItem(), None)
        else:
            self.viewer.clear_image()
            self._update_sample_buttons()

    def _on_sample_selected(self, current: QListWidgetItem | None, _prev) -> None:
        item = self.collection.get(current.data(Qt.ItemDataRole.UserRole)) if current else None
        self._syncing_transcript = True
        try:
            self.transcript_edit.setPlainText(item.transcript if item else "")
            self.transcript_edit.setEnabled(item is not None)
        finally:
            self._syncing_transcript = False
        self._update_sample_buttons()
        self._refresh_viewer()

    def _update_sample_buttons(self) -> None:
        has_sel = self._current_sample_item() is not None
        for b in (
            self.btn_rot_l,
            self.btn_rot_r,
            self.btn_crop,
            self.btn_replace,
            self.btn_up,
            self.btn_down,
            self.btn_toggle_inc,
            self.btn_remove,
        ):
            b.setEnabled(has_sel)
        self.analyze_btn.setEnabled(len(self.collection.samples) > 0)

    def _refresh_viewer(self) -> None:
        item = self._current_sample_item()
        if item is None:
            self.viewer.clear_image()
            return
        out = self._processed_outputs.get(item.sample_id)
        if self.cb_show_processed.isChecked() and out is not None and out.display_bgr is not None:
            self.viewer.set_bgr_image(out.display_bgr)
            return
        try:
            bgr = load_image_bgr(
                item.original_path,
                max_bytes=self.container.config.max_upload_bytes,
                max_pixels=self.container.config.max_image_pixels,
            )
            self.viewer.set_bgr_image(_apply_user_transform(bgr, item))
        except Exception as exc:
            self.status_message.emit(f"Preview unavailable: {exc}")

    def _on_transcript_edited(self) -> None:
        if self._syncing_transcript:
            return
        item = self._current_sample_item()
        if item is not None:
            item.transcript = self.transcript_edit.toPlainText()

    def _rotate_selected(self, delta: int) -> None:
        item = self._current_sample_item()
        if item is None:
            return
        self.collection.rotate_sample(item.sample_id, delta)
        self._processed_outputs.pop(item.sample_id, None)
        self.save_btn.setEnabled(False)
        self._refresh_sample_list(select_id=item.sample_id)

    def _crop_selected(self) -> None:
        item = self._current_sample_item()
        if item is None:
            return
        try:
            bgr = load_image_bgr(
                item.original_path,
                max_bytes=self.container.config.max_upload_bytes,
                max_pixels=self.container.config.max_image_pixels,
            )
            # Apply rotation first so crop coordinates align cleanly
            rotated = _apply_user_transform(bgr, item.model_copy(update={"crop_rect": None}))
        except Exception as exc:
            QMessageBox.critical(self, "Image Error", str(exc))
            return

        dlg = ImageCropDialog(rotated, item.crop_rect, parent=self)
        if dlg.exec() == ImageCropDialog.DialogCode.Accepted:
            self.collection.set_crop(item.sample_id, dlg.crop_rect())
            self._processed_outputs.pop(item.sample_id, None)
            self.save_btn.setEnabled(False)
            self._refresh_sample_list(select_id=item.sample_id)

    def _replace_selected(self) -> None:
        item = self._current_sample_item()
        if item is None:
            return
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Replace Sample Image",
            str(self.container.config.workspace_root),
            "Images (*.jpg *.jpeg *.png *.tiff *.tif *.bmp)",
        )
        if not path_str:
            return
        replaced, err = self.collection.replace_sample(
            item.sample_id,
            Path(path_str),
            max_bytes=self.container.config.max_upload_bytes,
            max_pixels=self.container.config.max_image_pixels,
        )
        if err:
            QMessageBox.warning(self, "Replace Rejected", err)
            return
        self._processed_outputs.pop(item.sample_id, None)
        self.save_btn.setEnabled(False)
        if replaced:
            self._refresh_sample_list(select_id=replaced.sample_id)

    def _move_selected(self, delta: int) -> None:
        item = self._current_sample_item()
        if item is None:
            return
        if self.collection.move_sample(item.sample_id, delta):
            self._refresh_sample_list(select_id=item.sample_id)

    def _toggle_include_selected(self) -> None:
        item = self._current_sample_item()
        if item is None:
            return
        self.collection.set_included(item.sample_id, not item.include_in_aggregation)
        self.save_btn.setEnabled(False)
        self._refresh_sample_list(select_id=item.sample_id)

    def _remove_selected(self) -> None:
        item = self._current_sample_item()
        if item is None:
            return
        self.collection.remove_sample(item.sample_id)
        self._processed_outputs.pop(item.sample_id, None)
        self.save_btn.setEnabled(False)
        self._refresh_sample_list()

    def _run_analysis(self) -> None:
        if not self.collection.samples:
            QMessageBox.warning(self, "No Samples", "Upload at least 1 handwriting sample image first.")
            return

        prep_cfg = PreprocessingConfig(
            auto_perspective=self.cb_perspective.isChecked(),
            auto_deskew=self.cb_deskew.isChecked(),
            normalize_lighting=self.cb_lighting.isChecked(),
            remove_ruled_lines=self.cb_ruled.isChecked(),
        )
        profile_name = self.profile_name_edit.text().strip() or "Consolidated Handwriting"
        proc_dir = (
            self.container.config.handwriting_profiles_dir
            / f"{sanitize_filename(profile_name)}_samples"
        )
        samples_snapshot = [s.model_copy(deep=True) for s in self.collection.samples]

        def _work():
            outputs: list[ProcessedSampleOutput] = []
            for item in samples_snapshot:
                out = process_sample_item(
                    item,
                    preprocessor=self.container.preprocessor,
                    segmenter=self.container.segmenter,
                    extractor=self.container.feature_extractor,
                    prep_config=prep_cfg,
                    processed_output_dir=proc_dir,
                    max_bytes=self.container.config.max_upload_bytes,
                    max_pixels=self.container.config.max_image_pixels,
                )
                outputs.append(out)
            profile, coverage = aggregate_samples_into_profile(name=profile_name, sample_outputs=outputs)
            return outputs, profile, coverage

        def _done(res) -> None:
            outputs, profile, coverage = res
            self._processed_outputs = {o.item.sample_id: o for o in outputs}
            self.collection.samples = [o.item for o in outputs]
            self._consolidated_profile = profile
            self._coverage_report = coverage
            self._refresh_sample_list()
            self.save_btn.setEnabled(profile.features.sample_char_count > 0 or len(outputs) > 0)

            f = profile.features
            notes = "\n".join(f"- {n}" for n in f.analysis_notes)
            lig_str = ", ".join(coverage.ligatures_observed) if coverage.ligatures_observed else "None directly mapped"
            summary = (
                f"Consolidated Samples: {len([o for o in outputs if o.item.include_in_aggregation and o.item.status in {'processed', 'low_quality'}])} / {len(outputs)}\n"
                f"Total Chars: {f.sample_char_count} | Words: {f.sample_word_count} | Lines: {f.sample_line_count}\n"
                f"Slant: {f.slant_angle_deg:.1f}° | Aspect Ratio: {f.aspect_ratio:.2f} | Loop Roundness: {f.loop_roundness:.2f}\n"
                f"Letter Gap: {f.letter_spacing_ratio:.2f} | Word Gap: {f.word_spacing_ratio:.2f} | Connectivity: {f.connection_frequency:.2f}\n"
                f"Overall Confidence: {f.overall_confidence:.2f}\n\n"
                f"Character Coverage: {coverage.coverage_pct:.1f}% ({coverage.total_observed_chars} chars, {coverage.total_variants} variants)\n"
                f"  a-z covered: {len(coverage.lowercase_covered)}/26 | A-Z: {len(coverage.uppercase_covered)}/26 | 0-9: {len(coverage.digits_covered)}/10\n"
                f"  Observed Ligatures: {lig_str}\n"
                f"  Coverage Notice: {coverage.fallback_notice}\n\n"
                f"Diagnostic Notes:\n{notes}"
            )
            self.results_text.setPlainText(summary)
            self.status_message.emit(
                f"Analyzed {len(outputs)} sample(s): {f.sample_char_count} characters, {coverage.total_variants} variants."
            )

        self.run_background(_work, busy_message="Analyzing handwriting samples & consolidating profile...", on_success=_done)

    def _save_profile(self) -> None:
        if self._consolidated_profile is None:
            return
        name = self.profile_name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Missing Name", "Enter a profile name before saving.")
            return

        profile = self._consolidated_profile.model_copy(update={"name": name})
        json_path = self.container.config.handwriting_profiles_dir / f"{sanitize_filename(name)}.json"
        profile.save_json(json_path)

        rec = self.container.repo.upsert_handwriting_profile(
            name=profile.name,
            profile_json_path=str(json_path),
            features=profile.features.model_dump(mode="json"),
            overall_confidence=profile.features.overall_confidence,
            template_count=profile.total_template_count(),
            sample_image_path=profile.sample_image_path,
            cleaned_image_path=profile.cleaned_image_path,
            profile_version=profile.profile_version,
            samples=profile.samples,
            connection_patterns=[p.model_dump(mode="json") for p in profile.connection_patterns],
            feature_distributions=profile.feature_distributions,
            coverage_report=profile.coverage_report,
        )
        self.container.repo.replace_profile_samples(rec.id, profile.samples)
        self.container.repo.replace_profile_templates(rec.id, profile.flat_template_dicts())
        self.container.active_state.active_profile_id = rec.id
        self.container.active_state.active_profile = profile
        self.container.active_state.dirty = True
        self.state_changed.emit()

        QMessageBox.information(
            self,
            "Consolidated Profile Saved",
            f"Saved profile '{profile.name}' (v{profile.profile_version}) from {len(profile.samples)} sample(s) "
            f"with {profile.total_template_count()} character variant(s) and activated it for synthesis.",
        )
