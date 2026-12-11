"""Compact destination page picker and overflow-resolution dialogs for page transfers."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.diagram.diagram_models import DrawingDocument
from core.document.editor_session import DocumentEditResult


class MoveToPageDialog(QDialog):
    """Lightweight destination page chooser listing existing pages and 'Create New Page'."""

    def __init__(
        self,
        doc: DrawingDocument,
        *,
        current_page_index: int,
        element_label: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Move to Page")
        self.setMinimumWidth(360)
        self._selected_dest: int | None = None
        self._create_new: bool = False

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        header = QLabel(f"Select destination page for {element_label}:")
        header.setWordWrap(True)
        header.setStyleSheet("font-weight: 600;")
        layout.addWidget(header)

        self.page_list = QListWidget()
        self.page_list.setAlternatingRowColors(True)

        first_selectable_row = -1
        for i, pg in enumerate(doc.pages):
            summary_parts = [f"{len(pg.text_blocks)} text"]
            tbl_cnt = len(getattr(pg, "table_blocks", []))
            if tbl_cnt:
                summary_parts.append(f"{tbl_cnt} table{'s' if tbl_cnt != 1 else ''}")
            if pg.diagram_blocks:
                summary_parts.append(f"{len(pg.diagram_blocks)} diagram{'s' if len(pg.diagram_blocks) != 1 else ''}")
            if pg.reserved_regions:
                summary_parts.append(f"{len(pg.reserved_regions)} reserved")
            label = f"Page {i + 1}  —  {', '.join(summary_parts)}"
            if i == current_page_index:
                label += "  (Current)"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, (i, False))
            if i == current_page_index:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            elif first_selectable_row < 0:
                first_selectable_row = i
            self.page_list.addItem(item)

        new_item = QListWidgetItem(f"+ Create New Page (Page {len(doc.pages) + 1})")
        new_item.setData(Qt.ItemDataRole.UserRole, (len(doc.pages), True))
        self.page_list.addItem(new_item)
        if first_selectable_row < 0:
            first_selectable_row = self.page_list.count() - 1
        self.page_list.setCurrentRow(first_selectable_row)
        self.page_list.itemDoubleClicked.connect(lambda _item: self._accept_selection())
        layout.addWidget(self.page_list)

        btn_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_btn = btn_box.button(QDialogButtonBox.StandardButton.Ok)
        if ok_btn is not None:
            ok_btn.setText("Move Here")
        btn_box.accepted.connect(self._accept_selection)
        btn_box.rejected.connect(self.reject)
        layout.addWidget(btn_box)

    def _accept_selection(self) -> None:
        item = self.page_list.currentItem()
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) == 2:
            self._selected_dest = int(data[0])
            self._create_new = bool(data[1])
            self.accept()

    def selected_destination(self) -> tuple[int, bool] | None:
        """Return (dest_page_index, create_new_page) when accepted, else None."""
        if self._selected_dest is None:
            return None
        return (self._selected_dest, self._create_new)


def prompt_overflow_resolution(
    parent: QWidget,
    res: DocumentEditResult,
    element_label: str,
) -> str:
    """Ask how to handle page overflow without silently shrinking or splitting.

    Returns one of: 'move_another', 'shrink', 'cancel'.
    """
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle("Element Does Not Fit")
    box.setText("The selected element does not fit on this page.")
    box.setInformativeText(
        f"{res.message}\n\n"
        f"Choose how to proceed with {element_label}:"
    )
    btn_other = box.addButton("Move to another page", QMessageBox.ButtonRole.ActionRole)
    btn_shrink = None
    if res.can_shrink:
        btn_shrink = box.addButton("Reduce element size", QMessageBox.ButtonRole.AcceptRole)
    btn_cancel = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(btn_other)
    box.exec()

    clicked = box.clickedButton()
    if clicked is btn_other:
        return "move_another"
    if btn_shrink is not None and clicked is btn_shrink:
        return "shrink"
    _ = btn_cancel
    return "cancel"
