"""Side-by-side comparison dialog: uploaded handwriting sample(s) vs baseline vs adjusted output."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.geometry.strokes import PageTrajectories
from core.handwriting.preprocessing import load_image_bgr
from core.handwriting.profile import HandwritingProfile
from core.handwriting.quality_report import HandwritingQualityReport
from ui.widgets.canvas_viewer import ZoomPanImageViewer
from ui.widgets.stroke_preview_widget import StrokePreviewWidget


class SampleComparisonDialog(QDialog):
    """Side-by-side visual and quantitative comparison between user samples and synthesized output."""

    def __init__(
        self,
        *,
        profile: HandwritingProfile | None,
        original_page: PageTrajectories | None,
        adjusted_page: PageTrajectories | None,
        quality_report: HandwritingQualityReport | None,
        stroke_thickness_pct: int = 100,
        theme_name: str = "light_green",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Compare Handwriting: User Sample vs Original vs Adjusted")
        self.resize(1180, 740)
        self._profile = profile

        root = QVBoxLayout(self)

        top_bar = QHBoxLayout()
        prof_title = profile.name if profile else "Default Parametric Style"
        top_bar.addWidget(QLabel(f"<b>Active Profile:</b> {prof_title}"))
        top_bar.addStretch()

        self.sample_combo = QComboBox()
        self._sample_entries: list[tuple[str, str, str | None]] = []
        if profile is not None:
            for idx, s in enumerate(profile.samples):
                orig = s.get("original_path")
                proc = s.get("processed_path")
                if orig:
                    self._sample_entries.append((f"Sample {idx + 1}: {Path(orig).name}", orig, proc))
            if not self._sample_entries and profile.sample_image_path:
                self._sample_entries.append(
                    (f"Sample 1: {Path(profile.sample_image_path).name}", profile.sample_image_path, profile.cleaned_image_path)
                )
        for label, _, _ in self._sample_entries:
            self.sample_combo.addItem(label)
        self.sample_combo.currentIndexChanged.connect(self._load_selected_sample)

        self.cb_processed = QCheckBox("Show Processed Sample")
        self.cb_processed.setChecked(True)
        self.cb_processed.toggled.connect(lambda: self._load_selected_sample(self.sample_combo.currentIndex()))

        top_bar.addWidget(QLabel("Uploaded Sample:"))
        top_bar.addWidget(self.sample_combo)
        top_bar.addWidget(self.cb_processed)
        root.addLayout(top_bar)

        # 3-pane visual comparison: Sample | Initial Generated | Adjusted Generated
        panes = QHBoxLayout()

        sample_box = QGroupBox("Uploaded User Sample(s)")
        s_lay = QVBoxLayout(sample_box)
        self.sample_viewer = ZoomPanImageViewer()
        s_lay.addWidget(self.sample_viewer, 1)
        panes.addWidget(sample_box, 1)

        orig_box = QGroupBox("Initial Generated Baseline")
        o_lay = QVBoxLayout(orig_box)
        self.orig_preview = StrokePreviewWidget()
        self.orig_preview.set_theme_name(theme_name)
        self.orig_preview.set_page(original_page)
        o_lay.addWidget(self.orig_preview, 1)
        panes.addWidget(orig_box, 1)

        adj_box = QGroupBox("Current Humanized Output")
        a_lay = QVBoxLayout(adj_box)
        self.adj_preview = StrokePreviewWidget()
        self.adj_preview.set_theme_name(theme_name)
        self.adj_preview.set_stroke_thickness_pct(stroke_thickness_pct)
        self.adj_preview.set_page(adjusted_page)
        a_lay.addWidget(self.adj_preview, 1)
        panes.addWidget(adj_box, 1)

        root.addLayout(panes, 3)

        # Quantitative metrics table
        metrics_box = QGroupBox("Measurable Quality & Consistency Comparison")
        m_lay = QVBoxLayout(metrics_box)
        table = QTableWidget(0, 2)
        table.setHorizontalHeaderLabels(["Metric", "Measured Value / Coverage"])
        table.horizontalHeader().setStretchLastSection(True)
        if quality_report is not None:
            rows = [
                ("Character Shape Consistency (Feature Space)", f"{quality_report.character_shape_similarity * 100:.1f}%"),
                ("Slant Consistency", f"{quality_report.slant_consistency * 100:.1f}%"),
                ("Character Width Consistency", f"{quality_report.character_width_consistency * 100:.1f}%"),
                ("Letter Connection Rate", f"{quality_report.letter_connection_pct:.1f}%"),
                ("Word Spacing Consistency", f"{quality_report.word_spacing_consistency * 100:.1f}%"),
                ("Baseline Consistency", f"{quality_report.baseline_consistency * 100:.1f}%"),
                ("Curve Smoothness", f"{quality_report.curve_smoothness * 100:.1f}%"),
                ("Extracted vs Fallback Glyphs", f"{quality_report.extracted_glyph_count} extracted / {quality_report.inferred_glyph_count} parametric fallback"),
                ("Methodology", quality_report.measurement_methodology),
            ]
            table.setRowCount(len(rows))
            for r, (k, v) in enumerate(rows):
                table.setItem(r, 0, QTableWidgetItem(k))
                table.setItem(r, 1, QTableWidgetItem(v))
        m_lay.addWidget(table)
        root.addWidget(metrics_box, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        close_btn = QPushButton("Close Comparison")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)

        if self._sample_entries:
            self._load_selected_sample(0)

    def _load_selected_sample(self, idx: int) -> None:
        if not (0 <= idx < len(self._sample_entries)):
            self.sample_viewer.clear_image()
            return
        _, orig_path, proc_path = self._sample_entries[idx]
        target = proc_path if (self.cb_processed.isChecked() and proc_path and Path(proc_path).exists()) else orig_path
        if target and Path(target).exists():
            try:
                bgr = load_image_bgr(target)
                self.sample_viewer.set_bgr_image(bgr)
            except Exception:
                self.sample_viewer.clear_image()
        else:
            self.sample_viewer.clear_image()
