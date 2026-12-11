"""Modeless Find & Replace dialog across paragraphs, headings, lists, table cells, and diagram labels."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class FindReplaceDialog(QDialog):
    """Document-wide Find and Find/Replace dialog connected to semantic_editor."""

    find_next_requested = Signal(str, bool)
    find_prev_requested = Signal(str, bool)
    replace_current_requested = Signal(str, str, bool)
    replace_all_requested = Signal(str, str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Find & Replace in Document")
        self.setMinimumWidth(420)

        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        form = QFormLayout()
        self.find_edit = QLineEdit()
        self.find_edit.setPlaceholderText("Search text across paragraphs, tables, and diagram labels...")
        self.replace_edit = QLineEdit()
        self.replace_edit.setPlaceholderText("Replacement text (preserves handwriting style)...")
        self.cb_case = QCheckBox("Match case")

        form.addRow("Find:", self.find_edit)
        form.addRow("Replace with:", self.replace_edit)
        form.addRow("", self.cb_case)
        lay.addLayout(form)

        self.status_lbl = QLabel("Enter search term to find matches.")
        self.status_lbl.setWordWrap(True)
        lay.addWidget(self.status_lbl)

        row1 = QHBoxLayout()
        self.btn_prev = QPushButton("Previous Match")
        self.btn_prev.setProperty("secondary", True)
        self.btn_prev.clicked.connect(
            lambda: self.find_prev_requested.emit(self.find_edit.text(), self.cb_case.isChecked())
        )
        self.btn_next = QPushButton("Find Next")
        self.btn_next.clicked.connect(
            lambda: self.find_next_requested.emit(self.find_edit.text(), self.cb_case.isChecked())
        )
        row1.addWidget(self.btn_prev)
        row1.addWidget(self.btn_next)
        lay.addLayout(row1)

        row2 = QHBoxLayout()
        self.btn_replace = QPushButton("Replace")
        self.btn_replace.setProperty("secondary", True)
        self.btn_replace.clicked.connect(
            lambda: self.replace_current_requested.emit(
                self.find_edit.text(), self.replace_edit.text(), self.cb_case.isChecked()
            )
        )
        self.btn_replace_all = QPushButton("Replace All")
        self.btn_replace_all.clicked.connect(
            lambda: self.replace_all_requested.emit(
                self.find_edit.text(), self.replace_edit.text(), self.cb_case.isChecked()
            )
        )
        self.btn_close = QPushButton("Close")
        self.btn_close.setProperty("secondary", True)
        self.btn_close.clicked.connect(self.close)
        row2.addWidget(self.btn_replace)
        row2.addWidget(self.btn_replace_all)
        row2.addWidget(self.btn_close)
        lay.addLayout(row2)

    def set_status(self, message: str) -> None:
        self.status_lbl.setText(message)
