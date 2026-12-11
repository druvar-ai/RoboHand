"""Component-level Diagram Editor dialog launched directly from FullPagePreviewWindow."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.diagram.diagram_models import DetectedDiagram, DrawingDiagramBlock


class DiagramComponentsDialog(QDialog):
    """Edit shapes, connectors, arrows, labels, stroke thickness, grouping, and rotation inline."""

    add_component_requested = Signal(str, str, str)  # (comp_type, kind, label_text)
    edit_label_requested = Signal(str, str)  # (label_id, new_text)
    nudge_component_requested = Signal(str, str, float, float, object)  # (kind, id, dx_norm, dy_norm, width_mm)
    delete_component_requested = Signal(str, str)  # (comp_kind, comp_id)
    group_components_requested = Signal(list, bool)  # (ids, ungroup)
    rotate_diagram_requested = Signal(float)  # angle_deg

    def __init__(
        self,
        det: DetectedDiagram,
        block: DrawingDiagramBlock,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Edit Diagram Components — {det.id}")
        self.setMinimumSize(520, 480)
        self._det = det
        self._block = block

        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        hdr = QLabel(
            "Select components to edit semantic labels (regenerated as handwriting), add rectangles/circles/arrows, "
            "adjust line thickness, nudge positions, group/ungroup, or rotate the diagram."
        )
        hdr.setWordWrap(True)
        lay.addWidget(hdr)

        self.comp_list = QListWidget()
        self.comp_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.comp_list.currentItemChanged.connect(self._on_selected)
        lay.addWidget(self.comp_list, 1)

        form = QFormLayout()
        self.lbl_edit = QLineEdit()
        self.lbl_edit.setPlaceholderText("Selected label text...")
        btn_apply_lbl = QPushButton("Update Label (Handwritten)")
        btn_apply_lbl.clicked.connect(self._apply_label)
        lbl_row = QHBoxLayout()
        lbl_row.addWidget(self.lbl_edit, 1)
        lbl_row.addWidget(btn_apply_lbl)
        form.addRow("Label Text:", lbl_row)

        self.stroke_spin = QDoubleSpinBox()
        self.stroke_spin.setRange(0.2, 3.0)
        self.stroke_spin.setSingleStep(0.1)
        self.stroke_spin.setValue(0.5)
        self.stroke_spin.setSuffix(" mm")
        btn_stroke = QPushButton("Apply Thickness")
        btn_stroke.setProperty("secondary", True)
        btn_stroke.clicked.connect(self._apply_stroke_width)
        st_row = QHBoxLayout()
        st_row.addWidget(self.stroke_spin)
        st_row.addWidget(btn_stroke)
        form.addRow("Line Thickness:", st_row)

        self.rot_spin = QDoubleSpinBox()
        self.rot_spin.setRange(-180.0, 180.0)
        self.rot_spin.setSingleStep(15.0)
        self.rot_spin.setValue(float(getattr(det, "rotation_deg", 0.0)))
        self.rot_spin.setSuffix("°")
        btn_rot = QPushButton("Rotate Diagram")
        btn_rot.setProperty("secondary", True)
        btn_rot.clicked.connect(lambda: self.rotate_diagram_requested.emit(self.rot_spin.value()))
        rot_row = QHBoxLayout()
        rot_row.addWidget(self.rot_spin)
        rot_row.addWidget(btn_rot)
        form.addRow("Diagram Rotation:", rot_row)
        lay.addLayout(form)

        # Insert component row
        add_row = QHBoxLayout()
        self.new_shape_combo = QComboBox()
        self.new_shape_combo.addItems(["rectangle", "circle", "rounded_rectangle", "ellipse", "diamond"])
        btn_add_shape = QPushButton("+ Shape")
        btn_add_shape.setProperty("secondary", True)
        btn_add_shape.clicked.connect(
            lambda: self.add_component_requested.emit("shape", self.new_shape_combo.currentText(), "")
        )
        btn_add_arrow = QPushButton("+ Arrow")
        btn_add_arrow.setProperty("secondary", True)
        btn_add_arrow.clicked.connect(lambda: self.add_component_requested.emit("connector", "arrow", ""))
        btn_add_line = QPushButton("+ Line")
        btn_add_line.setProperty("secondary", True)
        btn_add_line.clicked.connect(lambda: self.add_component_requested.emit("connector", "line", ""))
        btn_add_lbl = QPushButton("+ Label")
        btn_add_lbl.setProperty("secondary", True)
        btn_add_lbl.clicked.connect(
            lambda: self.add_component_requested.emit("label", "label", self.lbl_edit.text().strip() or "Label")
        )
        for w in (self.new_shape_combo, btn_add_shape, btn_add_arrow, btn_add_line, btn_add_lbl):
            add_row.addWidget(w)
        lay.addLayout(add_row)

        # Nudge, Group & Delete row
        act_row = QHBoxLayout()
        btn_left = QPushButton("← Nudge")
        btn_left.setProperty("secondary", True)
        btn_left.clicked.connect(lambda: self._nudge(-0.04, 0.0))
        btn_right = QPushButton("Nudge →")
        btn_right.setProperty("secondary", True)
        btn_right.clicked.connect(lambda: self._nudge(0.04, 0.0))
        btn_up = QPushButton("↑ Nudge")
        btn_up.setProperty("secondary", True)
        btn_up.clicked.connect(lambda: self._nudge(0.0, -0.04))
        btn_dn = QPushButton("↓ Nudge")
        btn_dn.setProperty("secondary", True)
        btn_dn.clicked.connect(lambda: self._nudge(0.0, 0.04))
        btn_grp = QPushButton("Group")
        btn_grp.setProperty("secondary", True)
        btn_grp.clicked.connect(lambda: self._group(False))
        btn_ungrp = QPushButton("Ungroup")
        btn_ungrp.setProperty("secondary", True)
        btn_ungrp.clicked.connect(lambda: self._group(True))
        btn_del = QPushButton("Delete Component")
        btn_del.setProperty("danger", True)
        btn_del.clicked.connect(self._delete_selected)
        for w in (btn_left, btn_right, btn_up, btn_dn, btn_grp, btn_ungrp, btn_del):
            act_row.addWidget(w)
        lay.addLayout(act_row)

        close_row = QHBoxLayout()
        close_row.addStretch()
        btn_done = QPushButton("Done")
        btn_done.clicked.connect(self.accept)
        close_row.addWidget(btn_done)
        lay.addLayout(close_row)

        self.refresh_components(det, block)

    def refresh_components(self, det: DetectedDiagram, block: DrawingDiagramBlock) -> None:
        self._det = det
        self._block = block
        self.comp_list.clear()
        for s in det.active_shapes():
            grp = f" [{s.group_id}]" if s.group_id else ""
            it = QListWidgetItem(f"[Shape: {s.kind}] {s.id}{grp} ({s.stroke_width_mm:.1f}mm)")
            it.setData(Qt.ItemDataRole.UserRole, ("shape", s.id, ""))
            self.comp_list.addItem(it)
        for c in det.active_connectors():
            grp = f" [{c.group_id}]" if c.group_id else ""
            it = QListWidgetItem(f"[Connector: {c.kind}] {c.id}{grp} ({c.stroke_width_mm:.1f}mm)")
            it.setData(Qt.ItemDataRole.UserRole, ("connector", c.id, ""))
            self.comp_list.addItem(it)
        for l in det.active_labels():
            grp = f" [{l.group_id}]" if l.group_id else ""
            it = QListWidgetItem(f"[Label] {l.id}{grp}: {l.text}")
            it.setData(Qt.ItemDataRole.UserRole, ("label", l.id, l.text))
            self.comp_list.addItem(it)

    def _on_selected(self, cur: QListWidgetItem | None, _prev) -> None:
        if cur is None:
            return
        data = cur.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and data[0] == "label":
            self.lbl_edit.setText(str(data[2]))

    def _selected_meta(self) -> tuple[str, str] | None:
        cur = self.comp_list.currentItem()
        if cur is None:
            return None
        data = cur.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple) and len(data) >= 2:
            return (str(data[0]), str(data[1]))
        return None

    def _apply_label(self) -> None:
        meta = self._selected_meta()
        if meta and meta[0] == "label" and self.lbl_edit.text().strip():
            self.edit_label_requested.emit(meta[1], self.lbl_edit.text().strip())

    def _apply_stroke_width(self) -> None:
        meta = self._selected_meta()
        if meta and meta[0] in {"shape", "connector"}:
            self.nudge_component_requested.emit(meta[0], meta[1], 0.0, 0.0, self.stroke_spin.value())

    def _nudge(self, dx: float, dy: float) -> None:
        meta = self._selected_meta()
        if meta:
            self.nudge_component_requested.emit(meta[0], meta[1], dx, dy, None)

    def _group(self, ungroup: bool) -> None:
        ids = []
        for it in self.comp_list.selectedItems():
            data = it.data(Qt.ItemDataRole.UserRole)
            if isinstance(data, tuple):
                ids.append(str(data[1]))
        if ids:
            self.group_components_requested.emit(ids, ungroup)

    def _delete_selected(self) -> None:
        meta = self._selected_meta()
        if meta:
            self.delete_component_requested.emit(meta[0], meta[1])
