"""Interactive Table Editor dialog supporting cell editing, column/row sizing, padding, and geometry lock."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from core.diagram.diagram_models import BBox, DrawingTableBlock, DrawingTableCell


class TableEditorDialog(QDialog):
    """Modal editor for structured handwritten tables (rows, cols, widths, heights, padding, text)."""

    def __init__(self, table: DrawingTableBlock, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Table Editor — {table.title or table.table_id}")
        self.resize(780, 560)
        self._source_table = table
        self._col_widths = list(table.col_widths_mm)
        self._row_heights = list(table.row_heights_mm)

        root = QVBoxLayout(self)
        root.setSpacing(8)

        # Controls Bar 1: Padding, Border Style, Geometry Lock, Row/Column add/remove
        bar1 = QHBoxLayout()
        bar1.addWidget(QLabel("Cell Padding (mm):"))
        self.pad_spin = QDoubleSpinBox()
        self.pad_spin.setRange(0.8, 6.0)
        self.pad_spin.setSingleStep(0.2)
        self.pad_spin.setValue(table.cell_padding_mm)
        bar1.addWidget(self.pad_spin)

        bar1.addWidget(QLabel("Borders:"))
        self.border_combo = QComboBox()
        self.border_combo.addItem("Natural Hand-Drawn Outline", "outline_hand_drawn")
        self.border_combo.addItem("Precise Outline", "outline_precise")
        b_idx = max(0, self.border_combo.findData(table.border_style))
        self.border_combo.setCurrentIndex(b_idx)
        bar1.addWidget(self.border_combo)

        self.cb_lock_geom = QCheckBox("Lock Table Geometry")
        self.cb_lock_geom.setChecked(table.geometry_locked)
        self.cb_lock_geom.toggled.connect(self._on_lock_toggled)
        bar1.addWidget(self.cb_lock_geom)
        bar1.addStretch()
        root.addLayout(bar1)

        # Controls Bar 2: Selected Column Width / Row Height + Add/Remove rows & cols
        bar2 = QHBoxLayout()
        bar2.addWidget(QLabel("Selected Col Width (mm):"))
        self.col_w_spin = QDoubleSpinBox()
        self.col_w_spin.setRange(12.0, 180.0)
        self.col_w_spin.setSingleStep(2.0)
        self.col_w_spin.valueChanged.connect(self._on_col_width_changed)
        bar2.addWidget(self.col_w_spin)

        bar2.addWidget(QLabel("Selected Row Height (mm):"))
        self.row_h_spin = QDoubleSpinBox()
        self.row_h_spin.setRange(6.0, 120.0)
        self.row_h_spin.setSingleStep(1.5)
        self.row_h_spin.valueChanged.connect(self._on_row_height_changed)
        bar2.addWidget(self.row_h_spin)

        bar2.addStretch()
        self.btn_add_row = QPushButton("+ Row")
        self.btn_add_row.setProperty("secondary", True)
        self.btn_add_row.clicked.connect(self._add_row)
        self.btn_del_row = QPushButton("- Row")
        self.btn_del_row.setProperty("secondary", True)
        self.btn_del_row.clicked.connect(self._remove_row)
        self.btn_add_col = QPushButton("+ Col")
        self.btn_add_col.setProperty("secondary", True)
        self.btn_add_col.clicked.connect(self._add_col)
        self.btn_del_col = QPushButton("- Col")
        self.btn_del_col.setProperty("secondary", True)
        self.btn_del_col.clicked.connect(self._remove_col)
        for b in (self.btn_add_row, self.btn_del_row, self.btn_add_col, self.btn_del_col):
            bar2.addWidget(b)
        root.addLayout(bar2)

        # Controls Bar 3: Individual Cell Text Position Offset (for tweaking handwriting alignment)
        bar3 = QHBoxLayout()
        bar3.addWidget(QLabel("Selected Cell Text Offset X / Y (mm):"))
        self.cell_ox_spin = QDoubleSpinBox()
        self.cell_ox_spin.setRange(-15.0, 15.0)
        self.cell_ox_spin.setSingleStep(0.5)
        self.cell_oy_spin = QDoubleSpinBox()
        self.cell_oy_spin.setRange(-15.0, 15.0)
        self.cell_oy_spin.setSingleStep(0.5)
        bar3.addWidget(self.cell_ox_spin)
        bar3.addWidget(self.cell_oy_spin)
        self.cell_align_combo = QComboBox()
        self.cell_align_combo.addItems(["left", "center", "right"])
        bar3.addWidget(QLabel("Align:"))
        bar3.addWidget(self.cell_align_combo)
        bar3.addStretch()
        root.addLayout(bar3)

        # Editable Cell Matrix
        self.grid = QTableWidget(table.rows_count, table.cols_count)
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.grid.currentCellChanged.connect(self._on_current_cell_changed)
        root.addWidget(self.grid, 1)

        self._cell_meta: dict[tuple[int, int], tuple[float, float, str, int, int, bool]] = {}
        for cell in table.cells:
            item = QTableWidgetItem(cell.text)
            self.grid.setItem(cell.row, cell.col, item)
            self._cell_meta[(cell.row, cell.col)] = (
                cell.offset_x_mm,
                cell.offset_y_mm,
                cell.alignment,
                cell.row_span,
                cell.col_span,
                cell.is_header,
            )

        self._syncing_spins = False
        self.cell_ox_spin.valueChanged.connect(self._save_current_cell_meta)
        self.cell_oy_spin.valueChanged.connect(self._save_current_cell_meta)
        self.cell_align_combo.currentTextChanged.connect(self._save_current_cell_meta)

        if table.rows_count > 0 and table.cols_count > 0:
            self.grid.setCurrentCell(0, 0)
            self._on_current_cell_changed(0, 0, -1, -1)
        self._on_lock_toggled(self.cb_lock_geom.isChecked())

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        root.addWidget(btns)

    def _on_lock_toggled(self, locked: bool) -> None:
        for w in (
            self.col_w_spin,
            self.row_h_spin,
            self.btn_add_row,
            self.btn_del_row,
            self.btn_add_col,
            self.btn_del_col,
        ):
            w.setEnabled(not locked)

    def _on_current_cell_changed(self, row: int, col: int, _prev_r: int, _prev_c: int) -> None:
        self._syncing_spins = True
        try:
            if 0 <= col < len(self._col_widths):
                self.col_w_spin.setValue(self._col_widths[col])
            if 0 <= row < len(self._row_heights):
                self.row_h_spin.setValue(self._row_heights[row])
            ox, oy, align, *_ = self._cell_meta.get((row, col), (0.0, 0.0, "left", 1, 1, row == 0))
            self.cell_ox_spin.setValue(ox)
            self.cell_oy_spin.setValue(oy)
            self.cell_align_combo.setCurrentText(align)
        finally:
            self._syncing_spins = False

    def _save_current_cell_meta(self) -> None:
        if self._syncing_spins:
            return
        r = self.grid.currentRow()
        c = self.grid.currentColumn()
        if r < 0 or c < 0:
            return
        _, _, _, rspan, cspan, is_hdr = self._cell_meta.get((r, c), (0.0, 0.0, "left", 1, 1, r == 0))
        self._cell_meta[(r, c)] = (
            self.cell_ox_spin.value(),
            self.cell_oy_spin.value(),
            self.cell_align_combo.currentText(),
            rspan,
            cspan,
            is_hdr,
        )

    def _on_col_width_changed(self, val: float) -> None:
        if self._syncing_spins:
            return
        c = self.grid.currentColumn()
        if 0 <= c < len(self._col_widths):
            self._col_widths[c] = val

    def _on_row_height_changed(self, val: float) -> None:
        if self._syncing_spins:
            return
        r = self.grid.currentRow()
        if 0 <= r < len(self._row_heights):
            self._row_heights[r] = val

    def _add_row(self) -> None:
        r = self.grid.rowCount()
        self.grid.insertRow(r)
        self._row_heights.append(12.0)
        for c in range(self.grid.columnCount()):
            self.grid.setItem(r, c, QTableWidgetItem(""))

    def _remove_row(self) -> None:
        if self.grid.rowCount() <= 1:
            return
        r = self.grid.currentRow()
        if r < 0:
            r = self.grid.rowCount() - 1
        self.grid.removeRow(r)
        if 0 <= r < len(self._row_heights):
            self._row_heights.pop(r)

    def _add_col(self) -> None:
        c = self.grid.columnCount()
        self.grid.insertColumn(c)
        self._col_widths.append(35.0)
        for r in range(self.grid.rowCount()):
            self.grid.setItem(r, c, QTableWidgetItem(""))

    def _remove_col(self) -> None:
        if self.grid.columnCount() <= 1:
            return
        c = self.grid.currentColumn()
        if c < 0:
            c = self.grid.columnCount() - 1
        self.grid.removeColumn(c)
        if 0 <= c < len(self._col_widths):
            self._col_widths.pop(c)

    def build_updated_table(self) -> DrawingTableBlock:
        """Return updated DrawingTableBlock ready for TableSynthesizer rebuild."""
        rows_cnt = self.grid.rowCount()
        cols_cnt = self.grid.columnCount()
        col_ws = (self._col_widths + [35.0] * cols_cnt)[:cols_cnt]
        row_hs = (self._row_heights + [12.0] * rows_cnt)[:rows_cnt]
        ox0, oy0 = self._source_table.bbox_mm.x0, self._source_table.bbox_mm.y0
        pad = self.pad_spin.value()

        cells: list[DrawingTableCell] = []
        for r in range(rows_cnt):
            for c in range(cols_cnt):
                item = self.grid.item(r, c)
                txt = item.text() if item is not None else ""
                ox, oy, align, rspan, cspan, is_hdr = self._cell_meta.get(
                    (r, c), (0.0, 0.0, "left", 1, 1, r == 0)
                )
                rspan = min(rspan, rows_cnt - r)
                cspan = min(cspan, cols_cnt - c)
                cells.append(
                    DrawingTableCell(
                        row=r,
                        col=c,
                        row_span=rspan,
                        col_span=cspan,
                        bbox_mm=BBox(x0=ox0, y0=oy0, x1=ox0 + 20.0, y1=oy0 + 10.0),
                        text=txt,
                        alignment=align,  # type: ignore[arg-type]
                        is_header=is_hdr,
                        padding_mm=pad,
                        offset_x_mm=ox,
                        offset_y_mm=oy,
                    )
                )

        return self._source_table.model_copy(
            update={
                "rows_count": rows_cnt,
                "cols_count": cols_cnt,
                "col_widths_mm": col_ws,
                "row_heights_mm": row_hs,
                "cell_padding_mm": pad,
                "border_style": str(self.border_combo.currentData()),
                "geometry_locked": self.cb_lock_geom.isChecked(),
                "cells": cells,
            }
        )
