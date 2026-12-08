"""Dialog for inspecting vector strokes of a CharacterTemplate."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout, QWidget

from core.geometry.strokes import CharacterTemplate


class _GlyphCanvas(QWidget):
    def __init__(self, template: CharacterTemplate, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.template = template
        self.setMinimumSize(280, 260)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor("#ffffff"))

        w, h = self.width(), self.height()
        scale = min(w, h) * 0.55
        ox = w * 0.25
        oy = h * 0.72  # baseline

        # Baseline & guides
        painter.setPen(QPen(QColor("#C7DDC8"), 1, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(10, oy), QPointF(w - 10, oy))
        painter.drawLine(QPointF(10, oy - scale), QPointF(w - 10, oy - scale))

        palette = [QColor("#4F8F62"), QColor("#2563eb"), QColor("#7c3aed"), QColor("#b78135")]
        for idx, stroke in enumerate(self.template.strokes):
            color = palette[idx % len(palette)]
            painter.setPen(QPen(color, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            for a, b in zip(stroke.points, stroke.points[1:]):
                painter.drawLine(
                    QPointF(ox + a.x * scale, oy + a.y * scale),
                    QPointF(ox + b.x * scale, oy + b.y * scale),
                )


class GlyphInspectorDialog(QDialog):
    """Displays vector stroke breakdown and confidence metadata for a character template."""

    def __init__(self, template: CharacterTemplate, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Glyph Inspector — '{template.character}' (Variant {template.variant_index})")
        layout = QVBoxLayout(self)
        layout.addWidget(_GlyphCanvas(template))
        info = QLabel(
            f"Character: '{template.character}' | Strokes: {len(template.strokes)} | "
            f"Source: {template.source} | Inferred: {template.is_inferred} | "
            f"Confidence: {template.confidence:.2f}"
        )
        layout.addWidget(info)
