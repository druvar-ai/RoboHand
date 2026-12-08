"""Reusable collapsible section card matching HandWrite Studio Light Green / Dark themes."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


class CollapsibleSection(QFrame):
    """Expandable/collapsible titled card container with summary badge and full-width body."""

    toggled = Signal(bool)

    def __init__(
        self,
        title: str,
        *,
        expanded: bool = True,
        summary_text: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("CardFrame")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._expanded = expanded
        self._title = title

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 10)
        outer.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(8)

        self.toggle_btn = QToolButton()
        self.toggle_btn.setCheckable(True)
        self.toggle_btn.setChecked(expanded)
        self.toggle_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle_btn.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.toggle_btn.setText(title)
        self.toggle_btn.setStyleSheet(
            "QToolButton { border: none; font-weight: 700; font-size: 13px; background: transparent; padding: 2px 4px; }"
        )
        self.toggle_btn.toggled.connect(self.set_expanded)

        self.summary_lbl = QLabel(summary_text)
        self.summary_lbl.setObjectName("MutedText")
        self.summary_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.summary_lbl.setWordWrap(True)

        hdr.addWidget(self.toggle_btn)
        hdr.addWidget(self.summary_lbl, 1)
        outer.addLayout(hdr)

        self.body_widget = QWidget()
        self.body_layout = QVBoxLayout(self.body_widget)
        self.body_layout.setContentsMargins(2, 4, 2, 2)
        self.body_layout.setSpacing(8)
        self.body_widget.setVisible(expanded)
        outer.addWidget(self.body_widget)

    def set_summary(self, text: str) -> None:
        self.summary_lbl.setText(text)

    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.toggle_btn.blockSignals(True)
        self.toggle_btn.setChecked(self._expanded)
        self.toggle_btn.setArrowType(
            Qt.ArrowType.DownArrow if self._expanded else Qt.ArrowType.RightArrow
        )
        self.toggle_btn.blockSignals(False)
        self.body_widget.setVisible(self._expanded)
        self.updateGeometry()
        self.toggled.emit(self._expanded)
