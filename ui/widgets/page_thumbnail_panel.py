"""Compact floating right-side page preview thumbnail and interactive Page Thumbnail Navigator with QPixmap caching."""

from __future__ import annotations

import json

from PySide6.QtCore import QMimeData, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QDragEnterEvent, QDropEvent, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.diagram.diagram_models import DrawingDocument, DrawingPage
from core.geometry.strokes import DocumentTrajectories, PageTrajectories
from ui.theme import get_palette
from ui.widgets.stroke_preview_widget import (
    DIAGRAM_MIME_TYPE,
    build_strokes_painter_path,
    render_page_onto_painter,
)


def _compile_page_paths(page: PageTrajectories | None) -> tuple[QPainterPath, QPainterPath]:
    if page is None:
        return QPainterPath(), QPainterPath()
    hw = [s for s in page.strokes if not getattr(s, "is_diagram", False)]
    dg = [s for s in page.strokes if getattr(s, "is_diagram", False)]
    return build_strokes_painter_path(hw), build_strokes_painter_path(dg)


class CompactPageThumbnailWidget(QWidget):
    """Aspect-ratio-preserving compact thumbnail of the currently selected page; click opens full preview."""

    open_full_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._page_traj: PageTrajectories | None = None
        self._drawing_page: DrawingPage | None = None
        self._page_count: int = 1
        self._page_index: int = 0
        self._theme_name: str = "light_green"
        self._selected_kind: str = ""
        self._selected_id: str = ""
        self._rev: int = 0
        self._hw_path = QPainterPath()
        self._dg_path = QPainterPath()
        self._pixmap_cache: QPixmap | None = None
        self._pixmap_key: tuple | None = None
        self._cached_geom_sig: tuple | None = None
        self.setMinimumSize(190, 220)
        self.setMaximumHeight(280)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Click to open the resizable Full-Page Preview Window.")

    def set_theme_name(self, theme_name: str) -> None:
        if theme_name != self._theme_name:
            self._theme_name = theme_name
            self._pixmap_cache = None
            self.update()

    def set_page_data(
        self,
        *,
        drawing_page: DrawingPage | None,
        page_traj: PageTrajectories | None,
        page_index: int,
        page_count: int,
        selected_kind: str = "",
        selected_id: str = "",
    ) -> None:
        hw_first_y = (
            round(drawing_page.handwriting_strokes[0].points[0].y, 2)
            if drawing_page is not None and drawing_page.handwriting_strokes and drawing_page.handwriting_strokes[0].points
            else 0.0
        )
        hw_last_y = (
            round(drawing_page.handwriting_strokes[-1].points[-1].y, 2)
            if drawing_page is not None and drawing_page.handwriting_strokes and drawing_page.handwriting_strokes[-1].points
            else 0.0
        )
        geom_sig = (
            (
                id(drawing_page.handwriting_strokes),
                id(drawing_page.diagram_strokes),
                len(drawing_page.handwriting_strokes),
                len(drawing_page.diagram_strokes),
                hw_first_y,
                hw_last_y,
            )
            if drawing_page is not None
            else (
                id(page_traj.strokes) if page_traj is not None else 0,
                len(page_traj.strokes) if page_traj is not None else 0,
                0,
                0,
                0.0,
                0.0,
            )
        )
        geom_changed = geom_sig != self._cached_geom_sig
        visual_changed = (
            geom_changed
            or page_index != self._page_index
            or page_count != self._page_count
            or selected_kind != self._selected_kind
            or selected_id != self._selected_id
        )
        self._drawing_page = drawing_page
        self._page_traj = page_traj
        self._page_index = max(0, page_index)
        self._page_count = max(1, page_count)
        self._selected_kind = selected_kind
        self._selected_id = selected_id
        if geom_changed:
            self._cached_geom_sig = geom_sig
            self._hw_path, self._dg_path = _compile_page_paths(page_traj)
        if visual_changed:
            self._rev += 1
            self._pixmap_cache = None
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_full_requested.emit()

    def paintEvent(self, event) -> None:
        pal = get_palette(self._theme_name)
        painter = QPainter(self)
        if self._page_traj is None:
            painter.fillRect(self.rect(), QColor(pal.canvas_viewport_bg))
            painter.setPen(QColor(pal.secondary_text))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No page preview")
            return

        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        key = (
            self._rev,
            self.width(),
            self.height(),
            round(dpr, 2),
            self._theme_name,
            self._selected_kind,
            self._selected_id,
        )
        if self._pixmap_cache is None or self._pixmap_key != key:
            pix = QPixmap(max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr)))
            pix.setDevicePixelRatio(dpr)
            pix.fill(QColor(pal.canvas_viewport_bg))
            cp = QPainter(pix)
            cp.setRenderHint(QPainter.RenderHint.Antialiasing)
            render_page_onto_painter(
                cp,
                QRectF(0.0, 0.0, float(self.width()), float(self.height()) - 18.0),
                page=self._page_traj,
                drawing_page=self._drawing_page,
                theme_name=self._theme_name,
                selected_kind=self._selected_kind,
                selected_id=self._selected_id,
                show_selection_handles=True,
                compact_mode=True,
                compiled_hw_path=self._hw_path,
                compiled_diag_path=self._dg_path,
            )
            badge_rect = QRectF(4.0, float(self.height()) - 20.0, float(self.width()) - 8.0, 18.0)
            cp.setPen(QColor(pal.primary_text))
            cp.drawText(
                badge_rect,
                Qt.AlignmentFlag.AlignCenter,
                f"Page {self._page_index + 1} of {self._page_count}",
            )
            cp.end()
            self._pixmap_cache = pix
            self._pixmap_key = key

        painter.drawPixmap(QPointF(0.0, 0.0), self._pixmap_cache)


class PageThumbnailTile(QFrame):
    """Single clickable & drag-drop target page thumbnail card with cached QPixmap rendering."""

    clicked = Signal(int)
    diagram_dropped = Signal(int, int, str)  # (src_page_index, dest_page_index, diagram_id)

    def __init__(self, page_index: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.page_index = page_index
        self._page_traj: PageTrajectories | None = None
        self._drawing_page: DrawingPage | None = None
        self._is_selected = False
        self._drop_hover = False
        self._theme_name = "light_green"
        self._drag_start_pos: QPointF | None = None
        self._selected_element_id: str = ""
        self._rev: int = 0
        self._hw_path = QPainterPath()
        self._dg_path = QPainterPath()
        self._pixmap_cache: QPixmap | None = None
        self._pixmap_key: tuple | None = None
        self._cached_geom_sig: tuple | None = None
        self._cached_geom_sig: tuple | None = None

        self.setAcceptDrops(True)
        self.setMinimumSize(170, 108)
        self.setMaximumHeight(118)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_data(
        self,
        *,
        drawing_page: DrawingPage | None,
        page_traj: PageTrajectories | None,
        selected: bool,
        theme_name: str,
        selected_element_id: str = "",
    ) -> None:
        geom_sig = (
            (id(drawing_page.handwriting_strokes), id(drawing_page.diagram_strokes), len(drawing_page.handwriting_strokes), len(drawing_page.diagram_strokes))
            if drawing_page is not None
            else (id(page_traj.strokes) if page_traj is not None else 0, len(page_traj.strokes) if page_traj is not None else 0, 0, 0)
        )
        geom_changed = geom_sig != self._cached_geom_sig
        visual_changed = (
            geom_changed
            or selected != self._is_selected
            or theme_name != self._theme_name
            or (
                selected_element_id != self._selected_element_id
                and drawing_page is not None
                and bool(drawing_page.diagram_blocks)
            )
        )
        self._drawing_page = drawing_page
        self._page_traj = page_traj
        self._is_selected = selected
        self._theme_name = theme_name
        self._selected_element_id = selected_element_id
        if geom_changed:
            self._cached_geom_sig = geom_sig
            self._hw_path, self._dg_path = _compile_page_paths(page_traj)
        if visual_changed:
            self._rev += 1
            self._pixmap_cache = None
            self.update()

    def _first_diagram_id(self) -> str | None:
        if self._drawing_page is None or not self._drawing_page.diagram_blocks:
            return None
        for db in self._drawing_page.diagram_blocks:
            if db.diagram_id == self._selected_element_id:
                return db.diagram_id
        return self._drawing_page.diagram_blocks[0].diagram_id

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = event.position()
            self.clicked.emit(self.page_index)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._drag_start_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and (event.position() - self._drag_start_pos).manhattanLength() >= 10
        ):
            diag_id = self._first_diagram_id()
            if diag_id is None:
                return
            self._drag_start_pos = None
            drag = QDrag(self)
            mime = QMimeData()
            payload = json.dumps(
                {"src_page_index": self.page_index, "diagram_id": diag_id}
            ).encode("utf-8")
            mime.setData(DIAGRAM_MIME_TYPE, payload)
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.MoveAction)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_start_pos = None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasFormat(DIAGRAM_MIME_TYPE):
            self._drop_hover = True
            self._pixmap_cache = None
            self.update()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._drop_hover = False
        self._pixmap_cache = None
        self.update()

    def dropEvent(self, event: QDropEvent) -> None:
        self._drop_hover = False
        self._pixmap_cache = None
        self.update()
        if not event.mimeData().hasFormat(DIAGRAM_MIME_TYPE):
            event.ignore()
            return
        try:
            payload = json.loads(bytes(event.mimeData().data(DIAGRAM_MIME_TYPE)).decode("utf-8"))
            src_idx = int(payload["src_page_index"])
            diag_id = str(payload["diagram_id"])
        except Exception:
            event.ignore()
            return
        event.acceptProposedAction()
        if src_idx != self.page_index and diag_id:
            self.diagram_dropped.emit(src_idx, self.page_index, diag_id)

    def paintEvent(self, event) -> None:
        pal = get_palette(self._theme_name)
        painter = QPainter(self)
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        key = (
            self._rev,
            self.width(),
            self.height(),
            round(dpr, 2),
            self._is_selected,
            self._drop_hover,
            self._theme_name,
        )
        if self._pixmap_cache is None or self._pixmap_key != key:
            pix = QPixmap(max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr)))
            pix.setDevicePixelRatio(dpr)
            cp = QPainter(pix)
            cp.setRenderHint(QPainter.RenderHint.Antialiasing)

            bg = QColor(pal.secondary_bg if self._is_selected else pal.card_bg)
            border_col = (
                QColor(pal.warning)
                if self._drop_hover
                else QColor(pal.primary_accent if self._is_selected else pal.border)
            )
            border_w = 2.4 if (self._is_selected or self._drop_hover) else 1.1
            cp.fillRect(self.rect(), bg)
            cp.setPen(QPen(border_col, border_w))
            cp.drawRoundedRect(self.rect().adjusted(1, 1, -2, -2), 6, 6)

            thumb_rect = QRectF(8.0, 6.0, 68.0, float(self.height()) - 12.0)
            if self._page_traj is not None:
                render_page_onto_painter(
                    cp,
                    thumb_rect,
                    page=self._page_traj,
                    drawing_page=self._drawing_page,
                    theme_name=self._theme_name,
                    show_selection_handles=False,
                    compact_mode=True,
                    compiled_hw_path=self._hw_path,
                    compiled_diag_path=self._dg_path,
                )

            info_x = 82.0
            cp.setPen(QColor(pal.primary_text))
            cp.drawText(
                QRectF(info_x, 10.0, float(self.width()) - info_x - 8.0, 22.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                f"Page {self.page_index + 1}",
            )

            diag_cnt = len(self._drawing_page.diagram_blocks) if self._drawing_page else 0
            tbl_cnt = len(getattr(self._drawing_page, "table_blocks", [])) if self._drawing_page else 0
            res_cnt = (
                len(self._drawing_page.reserved_regions)
                if self._drawing_page
                else len(getattr(self._page_traj, "reserved_regions_mm", []) or [])
            )
            badges: list[str] = []
            if diag_cnt > 0:
                badges.append(f"Diagrams: {diag_cnt}")
            if tbl_cnt > 0:
                badges.append(f"Tables: {tbl_cnt}")
            if res_cnt > 0:
                badges.append(f"Reserved: {res_cnt}")
            if not badges:
                badges.append("Text only")

            cp.setPen(QColor(pal.primary_accent if (diag_cnt + tbl_cnt) > 0 else pal.secondary_text))
            cp.drawText(
                QRectF(info_x, 34.0, float(self.width()) - info_x - 8.0, 34.0),
                Qt.TextFlag.TextWordWrap,
                "\n".join(badges),
            )
            if diag_cnt > 0:
                cp.setPen(QColor(pal.secondary_text))
                cp.drawText(
                    QRectF(info_x, 74.0, float(self.width()) - info_x - 8.0, 26.0),
                    Qt.TextFlag.TextWordWrap,
                    "Drag to move diagram",
                )
            cp.end()
            self._pixmap_cache = pix
            self._pixmap_key = key

        painter.drawPixmap(QPointF(0.0, 0.0), self._pixmap_cache)


class PageThumbnailNavigator(QWidget):
    """Scrollable navigator showing clickable Page 1..N cards and supporting cross-page diagram drops."""

    page_selected = Signal(int)
    diagram_move_to_page = Signal(int, int, str)  # (src_page_idx, dest_page_idx, diagram_id)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tiles: list[PageThumbnailTile] = []
        self._theme_name = "light_green"

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        hdr = QLabel("Pages (Click or Drop Diagram)")
        hdr.setStyleSheet("font-weight: 600;")
        lay.addWidget(hdr)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setMinimumHeight(190)
        self._container = QWidget()
        self._tiles_lay = QVBoxLayout(self._container)
        self._tiles_lay.setContentsMargins(2, 2, 2, 2)
        self._tiles_lay.setSpacing(6)
        self._tiles_lay.addStretch()
        self._scroll.setWidget(self._container)
        lay.addWidget(self._scroll, 1)

    def set_theme_name(self, theme_name: str) -> None:
        self._theme_name = theme_name
        for tile in self._tiles:
            tile._theme_name = theme_name
            tile._pixmap_cache = None
            tile.update()

    def tiles(self) -> list[PageThumbnailTile]:
        return list(self._tiles)

    def refresh(
        self,
        *,
        drawing_doc: DrawingDocument | None,
        trajectories: DocumentTrajectories | None,
        selected_page_index: int,
        selected_element_id: str = "",
    ) -> None:
        page_count = (
            len(drawing_doc.pages)
            if drawing_doc is not None
            else (len(trajectories.pages) if trajectories is not None else 0)
        )
        # Reuse existing tile widgets when page count is unchanged to avoid UI churn
        if len(self._tiles) != page_count:
            for t in self._tiles:
                self._tiles_lay.removeWidget(t)
                t.deleteLater()
            self._tiles.clear()
            for idx in range(page_count):
                tile = PageThumbnailTile(idx, self._container)
                tile.clicked.connect(self.page_selected.emit)
                tile.diagram_dropped.connect(self.diagram_move_to_page.emit)
                self._tiles_lay.insertWidget(idx, tile)
                self._tiles.append(tile)

        for idx, tile in enumerate(self._tiles):
            dpage = drawing_doc.pages[idx] if (drawing_doc and idx < len(drawing_doc.pages)) else None
            tpage = trajectories.pages[idx] if (trajectories and idx < len(trajectories.pages)) else None
            tile.set_data(
                drawing_page=dpage,
                page_traj=tpage,
                selected=(idx == selected_page_index),
                theme_name=self._theme_name,
                selected_element_id=selected_element_id,
            )
