"""Project creation and opening dialogs."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from database.models import ProjectRecord


class NewProjectDialog(QDialog):
    """Modal dialog to create a new HandWrite Studio project."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New Project")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("e.g., Physics Assignment #1")
        self.desc_edit = QTextEdit()
        self.desc_edit.setMaximumHeight(90)
        self.desc_edit.setPlaceholderText("Optional project notes...")
        form.addRow("Project Name:", self.name_edit)
        form.addRow("Description:", self.desc_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def project_name(self) -> str:
        return self.name_edit.text().strip()

    def project_description(self) -> str:
        return self.desc_edit.toPlainText().strip()


class OpenProjectDialog(QDialog):
    """Modal dialog listing saved SQLite projects to reopen."""

    def __init__(self, projects: list[ProjectRecord], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Open Saved Project")
        self.setMinimumSize(500, 360)
        layout = QVBoxLayout(self)

        layout.addWidget(QLabel("Select a saved project to reopen:"))
        self.list_widget = QListWidget()
        for proj in projects:
            item = QListWidgetItem(f"{proj.name}  —  {proj.project_dir}")
            item.setData(Qt.ItemDataRole.UserRole, proj.id)
            self.list_widget.addItem(item)
        if projects:
            self.list_widget.setCurrentRow(0)
        self.list_widget.itemDoubleClicked.connect(lambda _: self.accept())
        layout.addWidget(self.list_widget)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_project_id(self) -> int | None:
        item = self.list_widget.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)
