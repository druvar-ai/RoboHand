"""Page 5: Text Editor — text editing, Unicode validation, layout controls, and trajectory synthesis."""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QShortcut, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTextEdit,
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
        self._search_matches: list[tuple[int, int]] = []
        self._search_index: int = -1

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

        # Left: compact integrated Find bar + text editor & validation issues
        left_col = QVBoxLayout()

        self._find_bar = QFrame()
        self._find_bar.setObjectName("Card")
        fb_lay = QHBoxLayout(self._find_bar)
        fb_lay.setContentsMargins(8, 4, 8, 4)
        fb_lay.setSpacing(6)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search document...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_query_changed)
        self.search_input.installEventFilter(self)

        self.search_prev_btn = QPushButton("↑")
        self.search_prev_btn.setProperty("secondary", True)
        self.search_prev_btn.setFixedWidth(30)
        self.search_prev_btn.setToolTip("Previous match (Shift+Enter)")
        self.search_prev_btn.setEnabled(False)
        self.search_prev_btn.clicked.connect(self.find_previous)

        self.search_next_btn = QPushButton("↓")
        self.search_next_btn.setProperty("secondary", True)
        self.search_next_btn.setFixedWidth(30)
        self.search_next_btn.setToolTip("Next match (Enter)")
        self.search_next_btn.setEnabled(False)
        self.search_next_btn.clicked.connect(self.find_next)

        self.search_count_label = QLabel("0 of 0")
        self.search_count_label.setMinimumWidth(52)
        self.search_count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.search_close_btn = QPushButton("×")
        self.search_close_btn.setProperty("secondary", True)
        self.search_close_btn.setFixedWidth(30)
        self.search_close_btn.setToolTip("Close search (Esc)")
        self.search_close_btn.clicked.connect(self.close_search)

        fb_lay.addWidget(self.search_input, 1)
        fb_lay.addWidget(self.search_prev_btn)
        fb_lay.addWidget(self.search_next_btn)
        fb_lay.addWidget(self.search_count_label)
        fb_lay.addWidget(self.search_close_btn)
        self._find_bar.setVisible(False)
        left_col.addWidget(self._find_bar)

        self.text_edit = QPlainTextEdit()
        self.text_edit.setPlaceholderText(
            "Enter text to convert to personalized handwriting...\n"
            "Use blank lines for paragraphs and Ctrl+Enter or Form-Feed (\\f) for manual page breaks."
        )
        self.text_edit.textChanged.connect(self._on_text_changed)
        left_col.addWidget(self.text_edit, 3)

        self._shortcut_find = QShortcut(QKeySequence("Ctrl+Shift+F"), self)
        self._shortcut_find.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._shortcut_find.activated.connect(self.open_search)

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
        if self._find_bar.isVisible() and self.search_input.text():
            self._refresh_search_matches(preserve_position=True)

    # ------------------------------------------------------------------ Full-document Find/Search (Ctrl+Shift+F)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.search_input and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            if key == Qt.Key.Key_Escape:
                self.close_search()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if mods & Qt.KeyboardModifier.ShiftModifier:
                    self.find_previous()
                else:
                    self.find_next()
                return True
        return super().eventFilter(watched, event)

    def open_search(self) -> None:
        """Show and focus the integrated Find bar without modifying document state."""
        if not self._find_bar.isVisible():
            self._find_bar.setVisible(True)
        self.search_input.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search_input.selectAll()
        if self.search_input.text():
            self._refresh_search_matches(preserve_position=True)

    def close_search(self) -> None:
        """Hide the Find bar and clear temporary extra-selection highlights cleanly."""
        self._find_bar.setVisible(False)
        self._search_matches.clear()
        self._search_index = -1
        self.search_count_label.setText("0 of 0")
        self.search_prev_btn.setEnabled(False)
        self.search_next_btn.setEnabled(False)
        self.text_edit.setExtraSelections([])
        self.text_edit.setFocus(Qt.FocusReason.OtherFocusReason)

    @staticmethod
    def _find_literal_matches(text: str, query: str) -> list[tuple[int, int]]:
        """Case-insensitive literal substring search across the entire document text."""
        if not query:
            return []
        hay = text.lower()
        needle = query.lower()
        n_len = len(needle)
        if n_len == 0:
            return []
        matches: list[tuple[int, int]] = []
        pos = 0
        while True:
            idx = hay.find(needle, pos)
            if idx < 0:
                break
            matches.append((idx, idx + n_len))
            pos = idx + n_len
        return matches

    def _on_search_query_changed(self, _text: str) -> None:
        self._refresh_search_matches(preserve_position=False)

    def _refresh_search_matches(self, *, preserve_position: bool = False) -> None:
        query = self.search_input.text()
        prev_start = (
            self._search_matches[self._search_index][0]
            if (preserve_position and 0 <= self._search_index < len(self._search_matches))
            else -1
        )
        matches = self._find_literal_matches(self.text_edit.toPlainText(), query)
        self._search_matches = matches
        total = len(matches)
        if total == 0:
            self._search_index = -1
            self.search_count_label.setText("0 of 0")
            self.search_prev_btn.setEnabled(False)
            self.search_next_btn.setEnabled(False)
            self.text_edit.setExtraSelections([])
            return

        if preserve_position and prev_start >= 0:
            # Pick the first match at or after previous position, else nearest remaining match
            new_idx = next((i for i, (s, _e) in enumerate(matches) if s >= prev_start), total - 1)
            self._search_index = new_idx
        else:
            self._search_index = 0

        self.search_prev_btn.setEnabled(True)
        self.search_next_btn.setEnabled(True)
        self._apply_search_highlights(scroll_to_current=not preserve_position)

    def _apply_search_highlights(self, *, scroll_to_current: bool = True) -> None:
        total = len(self._search_matches)
        if total == 0 or not (0 <= self._search_index < total):
            self.search_count_label.setText("0 of 0")
            self.text_edit.setExtraSelections([])
            return

        self.search_count_label.setText(f"{self._search_index + 1} of {total}")
        doc = self.text_edit.document()
        other_fmt = QTextCharFormat()
        other_fmt.setBackground(QColor(255, 235, 130, 170))
        other_fmt.setForeground(QColor("#111827"))

        cur_fmt = QTextCharFormat()
        cur_fmt.setBackground(QColor(255, 165, 60, 225))
        cur_fmt.setForeground(QColor("#111827"))

        extras: list[QTextEdit.ExtraSelection] = []
        active_cursor: QTextCursor | None = None
        for i, (start, end) in enumerate(self._search_matches):
            sel = QTextEdit.ExtraSelection()
            c = QTextCursor(doc)
            c.setPosition(start)
            c.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            sel.cursor = c
            sel.format = cur_fmt if i == self._search_index else other_fmt
            extras.append(sel)
            if i == self._search_index:
                active_cursor = c

        self.text_edit.setExtraSelections(extras)
        if scroll_to_current and active_cursor is not None:
            # QPlainTextEdit's verticalScrollBar operates in block/line units, NOT pixels.
            # Using setTextCursor + centerCursor avoids the pixel-vs-line unit mismatch that
            # previously slammed the scrollbar to minimum()/maximum().
            self.text_edit.setTextCursor(active_cursor)
            self.text_edit.centerCursor()

    def find_next(self) -> None:
        """Advance to the next match (wrapping to the first after the last)."""
        if not self._search_matches:
            return
        self._search_index = (self._search_index + 1) % len(self._search_matches)
        self._apply_search_highlights(scroll_to_current=True)

    def find_previous(self) -> None:
        """Move to the previous match (wrapping to the last before the first)."""
        if not self._search_matches:
            return
        self._search_index = (self._search_index - 1) % len(self._search_matches)
        self._apply_search_highlights(scroll_to_current=True)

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
