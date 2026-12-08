"""Final page layout confirmation dialog before handwriting synthesis."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.handwriting.page_config import PageConfig


class LayoutConfirmationDialog(QDialog):
    """Displays a complete layout confirmation summary before generating handwriting."""

    def __init__(
        self,
        *,
        page_config: PageConfig,
        profile_name: str,
        expected_pages: int,
        included_diagrams: int,
        reserved_diagrams: int,
        bed_warning: str = "",
        ruled_warning: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Confirm Page Layout Before Handwriting Generation")
        self.setMinimumWidth(480)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        heading = QLabel("Final Page Layout Confirmation")
        heading.setObjectName("PageHeader")
        layout.addWidget(heading)

        subtitle = QLabel("Review your paper, margin, ruled/unruled, and scaling settings before generating trajectories.")
        subtitle.setObjectName("MutedText")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        pw, ph = page_config.effective_dimensions()
        uw, uh = page_config.usable_writing_area()

        form = QFormLayout()
        form.addRow("Paper Preset & Size:", QLabel(f"{page_config.preset} — {pw:.1f} × {ph:.1f} mm"))
        form.addRow("Orientation:", QLabel(page_config.orientation.title()))
        form.addRow(
            "Margins (T / B / L / R):",
            QLabel(
                f"{page_config.margin_top_mm:.1f} / {page_config.margin_bottom_mm:.1f} / "
                f"{page_config.margin_left_mm:.1f} / {page_config.margin_right_mm:.1f} mm"
            ),
        )
        form.addRow("Usable Writing Area:", QLabel(f"{uw:.1f} × {uh:.1f} mm"))

        if page_config.paper_type == "ruled":
            rule_info = (
                f"Ruled Paper — {page_config.rule_spacing_mm:.1f} mm spacing, "
                f"first baseline {page_config.first_baseline_mm:.1f} mm, "
                f"draw lines={'ON (G-code emitted)' if page_config.draw_ruled_lines else 'OFF (guide only)'}"
            )
        else:
            rule_info = f"Unruled Paper — {page_config.unruled_line_spacing_mm:.1f} mm line spacing"
        form.addRow("Paper Type:", QLabel(rule_info))
        form.addRow("Handwriting Profile:", QLabel(profile_name))
        form.addRow(
            "Handwriting Size:",
            QLabel(f"{page_config.handwriting_scale_pct}% ({page_config.scaled_writing_size_mm():.1f} mm cap height)"),
        )
        form.addRow("Estimated Pages:", QLabel(f"{max(1, expected_pages)} page(s)"))
        form.addRow(
            "Diagrams:",
            QLabel(f"{included_diagrams} included for plotting, {reserved_diagrams} blank-space reservations"),
        )
        layout.addLayout(form)

        if ruled_warning:
            warn_lbl = QLabel(f"Ruled Fitting Notice: {ruled_warning}")
            warn_lbl.setWordWrap(True)
            warn_lbl.setStyleSheet("color: #9A6820; font-weight: 600; padding: 6px;")
            layout.addWidget(warn_lbl)

        if bed_warning:
            bed_lbl = QLabel(f"Printer Bed Notice: {bed_warning}")
            bed_lbl.setWordWrap(True)
            bed_lbl.setStyleSheet("color: #9A6820; font-weight: 600; padding: 6px;")
            layout.addWidget(bed_lbl)

        btn_row = QHBoxLayout()
        btn_back = QPushButton("← Back to Edit")
        btn_back.setProperty("secondary", True)
        btn_back.clicked.connect(self.reject)
        btn_confirm = QPushButton("Confirm and Generate Handwriting →")
        btn_confirm.setObjectName("PrimaryButton")
        btn_confirm.setDefault(True)
        btn_confirm.clicked.connect(self.accept)
        btn_row.addWidget(btn_back)
        btn_row.addStretch()
        btn_row.addWidget(btn_confirm)
        layout.addLayout(btn_row)
