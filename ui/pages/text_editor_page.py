"""Page 5: Text Editor — text editing, Unicode validation, layout controls, and trajectory synthesis."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from app.container import ServiceContainer
from core.document.text_sync import (
    reconcile_extracted_document_text,
    sync_document_text_to_drawing,
)
from core.document.text_validator import (
    TYPOGRAPHIC_SUGGESTIONS,
    normalize_unicode_preserve_text,
    validate_text_characters,
)
from core.handwriting.synthesizer import SynthesisConfig
from ui.pages.base_page import BasePage


class TextEditorPage(BasePage):
    page_key = "text_editor"
    page_title = "Text Editor"
    page_subtitle = "Enter or review text, validate characters, tune layout parameters, and generate vector trajectories"

    def __init__(self, container: ServiceContainer, parent=None) -> None:
        super().__init__(container, parent)
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(220)
        self._sync_timer.timeout.connect(self.flush_text_sync)
        self._pending_sync = False

        import_btn = QPushButton("Import Document...")
        import_btn.setProperty("secondary", True)
        import_btn.clicked.connect(lambda: self.navigate_requested.emit("document_import"))
        self.validate_btn = QPushButton("Validate Unicode")
        self.validate_btn.setProperty("secondary", True)
        self.validate_btn.clicked.connect(self._validate_text)
        self.generate_btn = QPushButton("Configure Page & Layout →")
        self.generate_btn.setObjectName("PrimaryButton")
        self.generate_btn.clicked.connect(self._proceed_to_page_config)
        self.header_actions.addWidget(import_btn)
        self.header_actions.addWidget(self.validate_btn)
        self.header_actions.addWidget(self.generate_btn)

        body = QHBoxLayout()

        # Left: text editor & validation issues
        left_col = QVBoxLayout()
        self.text_edit = QPlainTextEdit()
        self.text_edit.setPlaceholderText(
            "Enter text to convert to personalized handwriting...\n"
            "Use blank lines for paragraphs and Ctrl+Enter or Form-Feed (\\f) for manual page breaks."
        )
        self.text_edit.textChanged.connect(self._on_text_changed)
        left_col.addWidget(self.text_edit, 3)

        self.diagram_summary_lbl = QLabel("Diagrams attached: 0 (Text-only layout)")
        self.diagram_summary_lbl.setWordWrap(True)
        left_col.addWidget(self.diagram_summary_lbl)

        val_box = QGroupBox("Character & Unicode Validation")
        val_lay = QVBoxLayout(val_box)
        self.val_status = QLabel("Ready. Never silently discards characters.")
        self.val_status.setWordWrap(True)
        val_row = QHBoxLayout()
        self.replace_typo_btn = QPushButton("Normalize Smart Quotes/Dashes")
        self.replace_typo_btn.setProperty("secondary", True)
        self.replace_typo_btn.clicked.connect(self._apply_typographic_suggestions)
        val_row.addWidget(self.val_status, 1)
        val_row.addWidget(self.replace_typo_btn)
        val_lay.addLayout(val_row)
        left_col.addWidget(val_box)

        body.addLayout(left_col, 3)

        # Right: Module G layout & synthesis controls
        ctrl_box = QGroupBox("Layout, Page & Style Parameters")
        form = QFormLayout(ctrl_box)

        self.writing_size = QDoubleSpinBox()
        self.writing_size.setRange(2.0, 25.0)
        self.writing_size.setValue(6.0)
        self.writing_size.setSuffix(" mm")

        self.char_spacing = QDoubleSpinBox()
        self.char_spacing.setRange(0.5, 2.5)
        self.char_spacing.setSingleStep(0.05)
        self.char_spacing.setValue(1.0)

        self.word_spacing = QDoubleSpinBox()
        self.word_spacing.setRange(0.5, 3.0)
        self.word_spacing.setSingleStep(0.05)
        self.word_spacing.setValue(1.0)

        self.line_spacing = QDoubleSpinBox()
        self.line_spacing.setRange(4.0, 35.0)
        self.line_spacing.setValue(10.0)
        self.line_spacing.setSuffix(" mm")

        self.para_spacing = QDoubleSpinBox()
        self.para_spacing.setRange(0.0, 35.0)
        self.para_spacing.setValue(5.0)
        self.para_spacing.setSuffix(" mm")

        self.margin_left = QDoubleSpinBox()
        self.margin_left.setRange(0.0, 80.0)
        self.margin_left.setValue(12.0)
        self.margin_left.setSuffix(" mm")

        self.margin_top = QDoubleSpinBox()
        self.margin_top.setRange(0.0, 80.0)
        self.margin_top.setValue(14.0)
        self.margin_top.setSuffix(" mm")

        self.max_width = QDoubleSpinBox()
        self.max_width.setRange(0.0, 400.0)
        self.max_width.setValue(0.0)
        self.max_width.setSpecialValueText("Auto (Page Width)")
        self.max_width.setSuffix(" mm")

        self.max_height = QDoubleSpinBox()
        self.max_height.setRange(0.0, 400.0)
        self.max_height.setValue(0.0)
        self.max_height.setSpecialValueText("Auto (Page Height)")
        self.max_height.setSuffix(" mm")

        self.writing_speed = QDoubleSpinBox()
        self.writing_speed.setRange(120.0, 12000.0)
        self.writing_speed.setSingleStep(100.0)
        self.writing_speed.setValue(3600.0)
        self.writing_speed.setSuffix(" mm/min")

        self.variation = QDoubleSpinBox()
        self.variation.setRange(0.0, 1.0)
        self.variation.setSingleStep(0.05)
        self.variation.setValue(0.35)

        self.orientation = QComboBox()
        self.orientation.addItems(["portrait", "landscape"])

        self.seed_spin = QSpinBox()
        self.seed_spin.setRange(0, 99999999)
        self.seed_spin.setValue(self.container.config.random_seed)

        self.cb_use_profile = QCheckBox("Apply Active Handwriting Profile Style")
        self.cb_use_profile.setChecked(True)
        self.cb_use_ml = QCheckBox("Use Optional PyTorch Refinement (if checkpoint present)")
        self.cb_use_ml.setChecked(self.container.config.enable_ml_refinement)

        form.addRow("Writing Size:", self.writing_size)
        form.addRow("Char Spacing Scale:", self.char_spacing)
        form.addRow("Word Spacing Scale:", self.word_spacing)
        form.addRow("Line Spacing:", self.line_spacing)
        form.addRow("Paragraph Spacing:", self.para_spacing)
        form.addRow("Left Margin:", self.margin_left)
        form.addRow("Top Margin:", self.margin_top)
        form.addRow("Max Writing Width:", self.max_width)
        form.addRow("Max Writing Height:", self.max_height)
        form.addRow("Writing Speed:", self.writing_speed)
        form.addRow("Natural Variation:", self.variation)
        form.addRow("Page Orientation:", self.orientation)
        form.addRow("Random Seed:", self.seed_spin)
        form.addRow(self.cb_use_profile)
        form.addRow(self.cb_use_ml)

        body.addWidget(ctrl_box, 2)
        self.root_layout.addLayout(body, 1)

    def on_activated(self) -> None:
        st = self.container.active_state
        if self.text_edit.toPlainText() != st.document_text:
            self.text_edit.blockSignals(True)
            self.text_edit.setPlainText(st.document_text)
            self.text_edit.blockSignals(False)
            self._validate_text()

        diags = st.detected_diagrams
        if diags:
            inc = sum(1 for d in diags if d.inclusion_choice == "include")
            res = sum(1 for d in diags if d.inclusion_choice == "exclude_reserve_space")
            ref = sum(1 for d in diags if d.inclusion_choice == "exclude_reflow")
            self.diagram_summary_lbl.setText(
                f"Diagrams attached ({len(diags)}): Include={inc}, Reserve Space={res}, Reflow={ref}. "
                "Unified DrawingDocument layout will place text and diagrams together."
            )
        else:
            self.diagram_summary_lbl.setText("Diagrams attached: 0 (Text-only layout)")

    def _on_text_changed(self) -> None:
        st = self.container.active_state
        st._text_revision = int(getattr(st, "_text_revision", 0)) + 1  # type: ignore[attr-defined]
        st.document_text = self.text_edit.toPlainText()
        st.dirty = True
        if st.drawing_document is not None and st.drawing_document.pages:
            self._pending_sync = True
            self._sync_timer.start()

    def flush_text_sync(self, *, force: bool = False) -> bool:
        """Commit pending text edits into DrawingDocument & trajectories atomically.

        Returns ``True`` if synchronization succeeded (or was not needed), ``False`` on failure.
        """
        if not self._pending_sync and not force:
            return True
        self._sync_timer.stop()
        self._pending_sync = False
        st = self.container.active_state
        latest_text = self.text_edit.toPlainText()
        st.document_text = latest_text
        if st.extracted_document is not None:
            st.extracted_document = reconcile_extracted_document_text(st.extracted_document, latest_text)
        if st.drawing_document is None or not st.drawing_document.pages:
            return True
        res = sync_document_text_to_drawing(
            st,
            latest_text,
            synthesizer=self.container.synthesizer,
            record_undo=True,
        )
        if res.ok and res.changed:
            self.container.editor_bridge.notify_document_changed()
            self.state_changed.emit()
            self.status_message.emit(res.message)
        elif not res.ok:
            self.status_message.emit(res.message)
        return res.ok

    def hideEvent(self, event) -> None:
        if self._pending_sync:
            self.flush_text_sync()
        super().hideEvent(event)

    def _validate_text(self) -> None:
        txt = normalize_unicode_preserve_text(self.text_edit.toPlainText())
        issues = validate_text_characters(txt)
        if not issues:
            self.val_status.setText(f"Valid: {len(txt)} characters, all directly supported.")
        else:
            sample = ", ".join(f"{i.character}({i.codepoint})" for i in issues[:8])
            self.val_status.setText(
                f"{len(issues)} special/unsupported char occurrence(s): {sample}. "
                "Review or normalize smart punctuation before generation."
            )

    def _apply_typographic_suggestions(self) -> None:
        txt = self.text_edit.toPlainText()
        for src, dst in TYPOGRAPHIC_SUGGESTIONS.items():
            txt = txt.replace(src, dst)
        self.text_edit.setPlainText(txt)
        self._validate_text()

    def _proceed_to_page_config(self) -> None:
        text = self.text_edit.toPlainText()
        st = self.container.active_state
        if not text.strip() and not st.detected_diagrams:
            QMessageBox.warning(self, "Empty Text", "Enter or import text before configuring page layout.")
            return

        hum = st.synthesis_config.humanization.model_copy(
            update={"natural_variation_pct": int(round(self.variation.value() * 100))}
        )
        cfg = SynthesisConfig(
            page_width_mm=st.page_config.page_width_mm,
            page_height_mm=st.page_config.page_height_mm,
            page_orientation=self.orientation.currentText(),
            margin_left_mm=self.margin_left.value(),
            margin_top_mm=self.margin_top.value(),
            margin_right_mm=self.margin_left.value(),
            margin_bottom_mm=self.margin_top.value(),
            max_writing_width_mm=self.max_width.value() if self.max_width.value() > 0 else None,
            max_writing_height_mm=self.max_height.value() if self.max_height.value() > 0 else None,
            writing_size_mm=self.writing_size.value(),
            character_spacing_scale=self.char_spacing.value(),
            word_spacing_scale=self.word_spacing.value(),
            line_spacing_mm=self.line_spacing.value(),
            paragraph_spacing_mm=self.para_spacing.value(),
            writing_speed_mm_min=self.writing_speed.value(),
            natural_variation=self.variation.value(),
            humanization=hum,
            apply_profile_style=self.cb_use_profile.isChecked(),
            use_ml_refinement=self.cb_use_ml.isChecked(),
            seed=self.seed_spin.value(),
        )
        st.synthesis_config = cfg
        st.document_text = text
        st._text_revision = int(getattr(st, "_text_revision", 0)) + 1  # type: ignore[attr-defined]
        if st.extracted_document is not None:
            st.extracted_document = reconcile_extracted_document_text(st.extracted_document, text)
        # Always flush & validate text -> DrawingDocument synchronization BEFORE navigating Next
        if st.drawing_document is not None and st.drawing_document.pages:
            ok = self.flush_text_sync(force=True)
            if not ok:
                QMessageBox.warning(
                    self,
                    "Synchronization Failed",
                    "Could not synchronize your latest text edits into the handwritten document. "
                    "Please review the text and try again.",
                )
                return
        pc = st.page_config.model_copy()
        pc.base_writing_size_mm = self.writing_size.value()
        if not pc.is_confirmed:
            pc.orientation = self.orientation.currentText()  # type: ignore[assignment]
            pc.margin_left_mm = self.margin_left.value()
            pc.margin_right_mm = self.margin_left.value()
            pc.margin_top_mm = self.margin_top.value()
            pc.margin_bottom_mm = self.margin_top.value()
            pc.unruled_line_spacing_mm = self.line_spacing.value()
        st.page_config = pc
        self.navigate_requested.emit("page_config")

    def _generate_trajectories(self) -> None:
        self._proceed_to_page_config()
