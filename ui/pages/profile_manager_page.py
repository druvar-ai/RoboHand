"""Page 2: Handwriting Profile Manager — inspect, activate, browse templates, and delete profiles."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.handwriting.profile import HandwritingProfile
from ui.dialogs.confirm_dialog import confirm_destructive_action
from ui.dialogs.glyph_inspector_dialog import GlyphInspectorDialog
from ui.pages.base_page import BasePage


class ProfileManagerPage(BasePage):
    page_key = "profiles"
    page_title = "Handwriting Profile Manager"
    page_subtitle = "Manage learned handwriting profiles, confidence metrics, and vector character templates"

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)

        new_btn = QPushButton("Analyze New Sample")
        new_btn.clicked.connect(lambda: self.navigate_requested.emit("sample_analysis"))
        self.header_actions.addWidget(new_btn)

        split = QHBoxLayout()

        # Left column: profile list
        left_box = QGroupBox("Saved Handwriting Profiles")
        left_lay = QVBoxLayout(left_box)
        self.profile_list = QListWidget()
        self.profile_list.currentItemChanged.connect(self._on_profile_selected)
        left_lay.addWidget(self.profile_list, 1)

        btn_row = QHBoxLayout()
        self.activate_btn = QPushButton("Set Active")
        self.activate_btn.clicked.connect(self._activate_selected)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setProperty("danger", True)
        self.delete_btn.clicked.connect(self._delete_selected)
        btn_row.addWidget(self.activate_btn)
        btn_row.addWidget(self.delete_btn)
        left_lay.addLayout(btn_row)
        split.addWidget(left_box, 2)

        # Right column: features & character templates
        right_box = QGroupBox("Profile Details & Extracted Templates")
        right_lay = QVBoxLayout(right_box)
        self.summary_label = QLabel("Select a profile to inspect extracted features.")
        self.summary_label.setWordWrap(True)
        right_lay.addWidget(self.summary_label)

        self.features_table = QTableWidget(0, 3)
        self.features_table.setHorizontalHeaderLabels(["Feature", "Measured Value", "Confidence"])
        self.features_table.horizontalHeader().setStretchLastSection(True)
        right_lay.addWidget(self.features_table, 2)

        right_lay.addWidget(QLabel("Learned Character Templates (double-click to inspect vector strokes):"))
        self.templates_list = QListWidget()
        self.templates_list.setFlow(QListWidget.Flow.LeftToRight)
        self.templates_list.setWrapping(True)
        self.templates_list.itemDoubleClicked.connect(self._inspect_template)
        right_lay.addWidget(self.templates_list, 1)

        split.addWidget(right_box, 3)
        self.root_layout.addLayout(split, 1)
        self._loaded_profile: HandwritingProfile | None = None
        self._loaded_profile_id: int | None = None

    def on_activated(self) -> None:
        self._reload_list()

    def _reload_list(self) -> None:
        self.profile_list.clear()
        records = self.container.repo.list_handwriting_profiles()
        for rec in records:
            active_tag = " [ACTIVE]" if rec.id == self.container.active_state.active_profile_id else ""
            item = QListWidgetItem(
                f"{rec.name}{active_tag}\nTemplates: {rec.template_count} | Conf: {rec.overall_confidence:.2f}"
            )
            item.setData(Qt.ItemDataRole.UserRole, rec.id)
            self.profile_list.addItem(item)
        if records:
            self.profile_list.setCurrentRow(0)
        else:
            self.summary_label.setText("No saved handwriting profiles yet. Upload and analyze a sample first.")
            self.features_table.setRowCount(0)
            self.templates_list.clear()

    def _on_profile_selected(self, current: QListWidgetItem | None, _prev) -> None:
        if current is None:
            return
        pid = current.data(Qt.ItemDataRole.UserRole)
        rec = self.container.repo.get_handwriting_profile(pid)
        if rec is None or not Path(rec.profile_json_path).exists():
            return
        profile = HandwritingProfile.load_json(Path(rec.profile_json_path))
        self._loaded_profile = profile
        self._loaded_profile_id = pid

        f = profile.features
        sample_cnt = max(len(profile.samples), 1 if profile.sample_image_path else 0)
        cov_pct = profile.coverage_report.get("coverage_pct", 0.0) if profile.coverage_report else 0.0
        obs_lig = len(profile.connection_patterns)
        self.summary_label.setText(
            f"Name: {profile.name} (v{profile.profile_version}) | Samples: {sample_cnt} | "
            f"Chars: {f.sample_char_count} | Words: {f.sample_word_count} | "
            f"Coverage: {cov_pct:.1f}% | Ligatures: {obs_lig} | Confidence: {f.overall_confidence:.2f}"
        )

        rows = [
            ("Char Height (px)", f"{f.char_height_px:.1f}", f"{f.confidence.char_height:.2f}"),
            ("Char Width (px)", f"{f.char_width_px:.1f}", f"{f.confidence.char_width:.2f}"),
            ("Letter Spacing Ratio", f"{f.letter_spacing_ratio:.2f}", f"{f.confidence.letter_spacing:.2f}"),
            ("Word Spacing Ratio", f"{f.word_spacing_ratio:.2f}", f"{f.confidence.word_spacing:.2f}"),
            ("Slant Angle (deg)", f"{f.slant_angle_deg:.1f}°", f"{f.confidence.slant_angle:.2f}"),
            ("Baseline Variation", f"{f.baseline_variation_ratio:.3f}", f"{f.confidence.baseline_variation:.2f}"),
            ("Ascender Height Ratio", f"{f.ascender_height_ratio:.2f}", f"{f.confidence.ascender_height:.2f}"),
            ("Descender Depth Ratio", f"{f.descender_depth_ratio:.2f}", f"{f.confidence.descender_depth:.2f}"),
            ("Stroke Thickness (px)", f"{f.stroke_thickness_px:.1f}", f"{f.confidence.stroke_thickness:.2f}"),
            ("Curvature Index", f"{f.curvature_index:.2f}", f"{f.confidence.curve_characteristics:.2f}"),
            ("Shape Variation", f"{f.shape_variation_index:.2f}", f"{f.confidence.shape_variation:.2f}"),
            ("Loop Roundness", f"{f.loop_roundness:.2f}", f"{f.confidence.loop_roundness:.2f}"),
            ("Connection Frequency", f"{f.connection_frequency:.2f}", f"{f.confidence.connection_frequency:.2f}"),
            ("Word Alignment Slope", f"{f.word_alignment_slope_deg:.1f}°", f"{f.confidence.word_alignment:.2f}"),
        ]
        self.features_table.setRowCount(len(rows))
        for r, (k, val, conf) in enumerate(rows):
            self.features_table.setItem(r, 0, QTableWidgetItem(k))
            self.features_table.setItem(r, 1, QTableWidgetItem(val))
            self.features_table.setItem(r, 2, QTableWidgetItem(conf))

        self.templates_list.clear()
        for ch, variants in sorted(profile.templates.items()):
            for tpl in variants:
                t_item = QListWidgetItem(f"'{ch}' #{tpl.variant_index}")
                t_item.setData(Qt.ItemDataRole.UserRole, tpl)
                self.templates_list.addItem(t_item)

    def _inspect_template(self, item: QListWidgetItem) -> None:
        tpl = item.data(Qt.ItemDataRole.UserRole)
        if tpl is not None:
            GlyphInspectorDialog(tpl, self).exec()

    def _activate_selected(self) -> None:
        if self._loaded_profile is None or self._loaded_profile_id is None:
            return
        self.container.active_state.active_profile = self._loaded_profile
        self.container.active_state.active_profile_id = self._loaded_profile_id
        self.state_changed.emit()
        self._reload_list()
        self.status_message.emit(f"Activated handwriting profile: {self._loaded_profile.name}")

    def _delete_selected(self) -> None:
        if self._loaded_profile_id is None or self._loaded_profile is None:
            return
        if not confirm_destructive_action(
            self,
            "Delete Handwriting Profile",
            f"Permanently delete handwriting profile '{self._loaded_profile.name}'?",
        ):
            return
        self.container.repo.delete_handwriting_profile(self._loaded_profile_id)
        if self.container.active_state.active_profile_id == self._loaded_profile_id:
            self.container.active_state.active_profile_id = None
            self.container.active_state.active_profile = None
        self._loaded_profile = None
        self._loaded_profile_id = None
        self.state_changed.emit()
        self._reload_list()
