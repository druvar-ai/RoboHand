"""Interactive, non-destructive Empty-Space Detection & Preview Dialog."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.diagram.diagram_models import DrawingDocument, DrawingPage
from core.document.layout_compactor import (
    EmptySpaceRegion,
    compute_compacted_document,
    compute_compacted_page,
    detect_empty_space_regions,
)


class _EmptySpacePreviewCanvas(QWidget):
    """Lightweight read-only schematic preview highlighting detected empty regions on a page."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._page: DrawingPage | None = None
        self._regions: list[EmptySpaceRegion] = []
        self._checked_ids: set[str] = set()
        self.setMinimumSize(260, 320)

    def set_data(
        self,
        page: DrawingPage | None,
        regions: list[EmptySpaceRegion],
        checked_ids: set[str],
    ) -> None:
        self._page = page
        self._regions = regions
        self._checked_ids = checked_ids
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = self.palette().window().color()
        if not bg.isValid():
            bg = QColor("#1a1a1e")
        p.fillRect(self.rect(), bg)
        if self._page is None:
            p.setPen(self.palette().text().color())
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Select a region to preview")
            return

        pg = self._page
        pad = 16.0
        avail_w = max(20.0, self.width() - 2 * pad)
        avail_h = max(20.0, self.height() - 2 * pad)
        scale = min(avail_w / max(1.0, pg.width_mm), avail_h / max(1.0, pg.height_mm))
        ox = (self.width() - pg.width_mm * scale) * 0.5
        oy = (self.height() - pg.height_mm * scale) * 0.5

        paper_rect = QRectF(ox, oy, pg.width_mm * scale, pg.height_mm * scale)
        p.fillRect(paper_rect, QColor("#FFFFFF"))
        p.setPen(QPen(QColor("#99B89C"), 1.2))
        p.drawRect(paper_rect)

        # Draw margin box
        m_rect = QRectF(
            ox + pg.margin_left_mm * scale,
            oy + pg.margin_top_mm * scale,
            (pg.width_mm - pg.margin_left_mm - pg.margin_right_mm) * scale,
            (pg.height_mm - pg.margin_top_mm - pg.margin_bottom_mm) * scale,
        )
        p.setPen(QPen(QColor("#C7DDC8"), 1.0, Qt.PenStyle.DashLine))
        p.drawRect(m_rect)

        # Draw content blocks lightly
        p.setBrush(QBrush(QColor(79, 143, 98, 70)))
        p.setPen(QPen(QColor("#3F7A51"), 1.0))
        for coll in (
            pg.text_blocks,
            pg.diagram_blocks,
            getattr(pg, "table_blocks", []),
            getattr(pg, "image_blocks", []),
        ):
            for obj in coll:
                bb = obj.bbox_mm
                r = QRectF(ox + bb.x0 * scale, oy + bb.y0 * scale, bb.width * scale, bb.height * scale)
                p.drawRect(r)

        # Draw translucent overlay for detected empty regions on this page
        for reg in self._regions:
            if reg.page_index != pg.page_index:
                continue
            bb = reg.bbox_mm
            r = QRectF(ox + bb.x0 * scale, oy + bb.y0 * scale, bb.width * scale, bb.height * scale)
            checked = reg.region_id in self._checked_ids
            if not reg.safe_to_remove:
                fill = QColor(185, 77, 77, 55)
                stroke = QColor("#B94D4D")
            elif checked:
                fill = QColor(245, 158, 11, 75)
                stroke = QColor("#B78135")
            else:
                fill = QColor(148, 163, 184, 35)
                stroke = QColor("#64748b")
            p.fillRect(r, fill)
            p.setPen(QPen(stroke, 1.4, Qt.PenStyle.DashLine))
            p.drawRect(r)
            p.setPen(stroke)
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, f"{reg.height_mm:.0f} mm")


class EmptySpaceRemovalDialog(QDialog):
    """Non-destructive detector, selector, and live preview dialog for Remove Empty Space."""

    def __init__(
        self,
        doc: DrawingDocument,
        parent=None,
        *,
        scope: str = "document",
        target_page_index: int = 0,
    ) -> None:
        super().__init__(parent)
        self._scope = "current_page" if scope == "current_page" else "document"
        self._target_page_index = min(max(0, int(target_page_index)), max(0, len(doc.pages) - 1))
        title_suffix = (
            f"Current Page (Page {self._target_page_index + 1})"
            if self._scope == "current_page"
            else "Entire Document"
        )
        self.setWindowTitle(f"Remove Empty Space – {title_suffix} (Preview)")
        self.resize(760, 500)
        self._doc = doc
        self._is_updating_preview = False
        all_regs = detect_empty_space_regions(doc)
        self._regions = (
            [r for r in all_regs if r.page_index == self._target_page_index]
            if self._scope == "current_page"
            else all_regs
        )

        root = QVBoxLayout(self)
        total_mm = sum(r.height_mm for r in self._regions if r.safe_to_remove)
        scope_label = f"Page {self._target_page_index + 1}" if self._scope == "current_page" else f"{len(doc.pages)} page(s)"
        self.header_lbl = QLabel(
            f"Detected {len(self._regions)} empty region(s) across {scope_label} "
            f"(~{total_mm:.0f} mm removable vertical space). "
            "Check regions to include; preview never modifies your document."
        )
        self.header_lbl.setWordWrap(True)
        root.addWidget(self.header_lbl)

        body = QHBoxLayout()
        left = QVBoxLayout()
        self.region_list = QListWidget()
        for reg in self._regions:
            trailing_only_note = (
                self._scope == "current_page" and reg.kind == "trailing_space"
            )
            selectable = reg.safe_to_remove and not trailing_only_note
            suffix = ""
            if not reg.safe_to_remove:
                suffix = " [unsafe — reserved region]"
            elif trailing_only_note:
                suffix = " [info — use Entire Document to pull content up]"
            item = QListWidgetItem(reg.description + suffix)
            item.setData(Qt.ItemDataRole.UserRole, reg.region_id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if selectable else Qt.CheckState.Unchecked)
            if not selectable:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            self.region_list.addItem(item)
        self.region_list.itemChanged.connect(self._update_preview)
        self.region_list.currentRowChanged.connect(self._update_preview)
        left.addWidget(self.region_list, 1)

        sel_row = QHBoxLayout()
        self.btn_sel_all = QPushButton("Select All")
        self.btn_sel_all.setProperty("secondary", True)
        self.btn_sel_all.clicked.connect(lambda: self._set_all_checks(True))
        self.btn_sel_none = QPushButton("Select None")
        self.btn_sel_none.setProperty("secondary", True)
        self.btn_sel_none.clicked.connect(lambda: self._set_all_checks(False))
        sel_row.addWidget(self.btn_sel_all)
        sel_row.addWidget(self.btn_sel_none)
        sel_row.addStretch(1)
        left.addLayout(sel_row)
        body.addLayout(left, 1)

        self.preview_canvas = _EmptySpacePreviewCanvas(self)
        body.addWidget(self.preview_canvas, 1)
        root.addLayout(body, 1)

        self.summary_lbl = QLabel("")
        self.summary_lbl.setWordWrap(True)
        self.summary_lbl.setStyleSheet("font-weight: 600;")
        root.addWidget(self.summary_lbl)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setProperty("secondary", True)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_apply = QPushButton("Apply Cleanup")
        self.btn_apply.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_apply)
        root.addLayout(btn_row)

        if self._regions:
            self.region_list.setCurrentRow(0)
        self._update_preview()

    def selected_region_ids(self) -> set[str]:
        ids: set[str] = set()
        for i in range(self.region_list.count()):
            it = self.region_list.item(i)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                rid = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(rid, str):
                    ids.add(rid)
        return ids

    def _set_all_checks(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.region_list.blockSignals(True)
        for i in range(self.region_list.count()):
            it = self.region_list.item(i)
            if it is not None and (it.flags() & Qt.ItemFlag.ItemIsEnabled):
                it.setCheckState(state)
        self.region_list.blockSignals(False)
        self._update_preview()

    def _update_preview(self) -> None:
        if self._is_updating_preview:
            return
        self._is_updating_preview = True
        try:
            chosen = self.selected_region_ids()
            row = self.region_list.currentRow()
            pg_idx = self._regions[row].page_index if (0 <= row < len(self._regions)) else self._target_page_index
            pg = self._doc.pages[pg_idx] if (0 <= pg_idx < len(self._doc.pages)) else None
            self.preview_canvas.set_data(pg, self._regions, chosen)

            if self._scope == "current_page":
                ok, changed, msg, _new_pg, moved = compute_compacted_page(
                    self._doc.pages[self._target_page_index],
                    selected_region_ids=chosen,
                    page_regions=self._regions,
                )
                if not self._regions:
                    self.summary_lbl.setText(
                        f"No eligible empty regions detected on Page {self._target_page_index + 1}."
                    )
                    self.btn_apply.setEnabled(False)
                elif not chosen:
                    self.summary_lbl.setText(
                        "No regions selected. Check at least one eligible region or click Select All."
                    )
                    self.btn_apply.setEnabled(False)
                elif not ok:
                    self.summary_lbl.setText(f"Cannot safely apply: {msg}")
                    self.btn_apply.setEnabled(False)
                elif not changed:
                    self.summary_lbl.setText(msg)
                    self.btn_apply.setEnabled(False)
                else:
                    self.summary_lbl.setText(
                        f"Preview result (Page {self._target_page_index + 1} only): {msg} "
                        "Other pages untouched. Single undo step."
                    )
                    self.btn_apply.setEnabled(True)
                return

            if not self._regions:
                self.summary_lbl.setText(
                    f"No eligible empty regions detected across {len(self._doc.pages)} page(s)."
                )
                self.btn_apply.setEnabled(False)
                return

            ok, changed, msg, new_doc, moved, removed = compute_compacted_document(
                self._doc,
                selected_region_ids=chosen,
                all_regions=self._regions,
            )
            if not chosen:
                self.summary_lbl.setText(
                    "No regions selected. Check at least one eligible region or click Select All."
                )
                self.btn_apply.setEnabled(False)
            elif not ok:
                self.summary_lbl.setText(f"Cannot safely apply: {msg}")
                self.btn_apply.setEnabled(False)
            elif not changed or new_doc is None:
                self.summary_lbl.setText(msg)
                self.btn_apply.setEnabled(False)
            else:
                self.summary_lbl.setText(
                    f"Preview result: {len(self._doc.pages)} page(s) → {len(new_doc.pages)} page(s) "
                    f"({removed} blank page(s) removed, {moved} unit(s) repositioned). "
                    "Zero overlaps, zero distortion, single undo step."
                )
                self.btn_apply.setEnabled(True)
        except Exception as exc:
            self.summary_lbl.setText(f"Preview error (document unchanged): {exc}")
            self.btn_apply.setEnabled(False)
        finally:
            self._is_updating_preview = False
