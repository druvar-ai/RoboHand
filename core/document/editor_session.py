"""Unified authoritative document editor operations, synchronization, overlap & bounds checks, and Undo/Redo."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, Signal

from core.diagram.diagram_models import (
    BBox,
    DetectedDiagram,
    DrawingDiagramBlock,
    DrawingDocument,
    DrawingPage,
    DrawingTableBlock,
    DrawingTableCell,
    DrawingTextBlock,
    compute_strokes_bbox,
)
from core.handwriting.profile import HandwritingProfile
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.handwriting.table_synthesizer import TableSynthesizer
from core.printer.machine_profile import MachineProfile
from core.printer.multipass import build_multipass_plan

if TYPE_CHECKING:
    from app.project_manager import ActiveProjectState


MAX_UNDO_HISTORY = 30


@dataclass
class DocumentEditResult:
    """Outcome of any document layout or geometry editing operation."""

    ok: bool
    message: str = ""
    warnings: list[str] = field(default_factory=list)
    new_page_index: int | None = None


def ensure_drawing_document(state: "ActiveProjectState") -> DrawingDocument | None:
    """Guarantee a single authoritative DrawingDocument synchronized with ActiveProjectState.trajectories."""
    if state.drawing_document is None and state.trajectories is not None:
        state.drawing_document = DrawingDocument.from_document_trajectories(
            state.trajectories,
            draw_ruled_lines=state.page_config.draw_ruled_lines,
        )
    elif state.drawing_document is not None and state.trajectories is None:
        state.trajectories = state.drawing_document.to_document_trajectories()
    return state.drawing_document


def _page_printable_bounds(pg: DrawingPage) -> tuple[float, float, float, float]:
    return (
        pg.margin_left_mm,
        pg.margin_top_mm,
        max(pg.margin_left_mm + 10.0, pg.width_mm - pg.margin_right_mm),
        max(pg.margin_top_mm + 10.0, pg.height_mm - pg.margin_bottom_mm),
    )


def _snapshot_state(state: "ActiveProjectState") -> dict[str, Any] | None:
    doc = ensure_drawing_document(state)
    if doc is None:
        return None
    return {
        "drawing_document": doc.model_dump(mode="json"),
        "detected_diagrams": [d.model_dump(mode="json") for d in state.detected_diagrams],
        "selected_page_index": int(state.selected_page_index),
        "selected_element_kind": str(state.selected_element_kind),
        "selected_element_id": str(state.selected_element_id),
    }


def _restore_snapshot(state: "ActiveProjectState", snap: dict[str, Any]) -> None:
    doc = DrawingDocument.model_validate(snap["drawing_document"])
    for i, pg in enumerate(doc.pages):
        pg.page_index = i
        pg.sync_flat_strokes()
    state.drawing_document = doc
    state.detected_diagrams = [
        DetectedDiagram.model_validate(d) for d in snap.get("detected_diagrams", [])
    ]
    state.selected_page_index = min(
        max(0, int(snap.get("selected_page_index", 0))),
        max(0, len(doc.pages) - 1),
    )
    state.selected_element_kind = str(snap.get("selected_element_kind", ""))
    state.selected_element_id = str(snap.get("selected_element_id", ""))
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated("Document geometry changed (Undo/Redo).")


def _push_undo(state: "ActiveProjectState") -> None:
    snap = _snapshot_state(state)
    if snap is not None:
        state.editor_undo_stack.append(snap)
        if len(state.editor_undo_stack) > MAX_UNDO_HISTORY:
            state.editor_undo_stack = state.editor_undo_stack[-MAX_UNDO_HISTORY:]
        state.editor_redo_stack.clear()


def detect_page_overlaps(pg: DrawingPage, tolerance_mm: float = 0.5) -> list[str]:
    """Warn if text blocks and diagram blocks (or multiple diagrams) overlap on a page."""
    warnings: list[str] = []

    def _overlaps(a: BBox, b: BBox) -> bool:
        return not (
            a.x1 <= b.x0 + tolerance_mm
            or b.x1 <= a.x0 + tolerance_mm
            or a.y1 <= b.y0 + tolerance_mm
            or b.y1 <= a.y0 + tolerance_mm
        )

    for tb in pg.text_blocks:
        for db in pg.diagram_blocks:
            if _overlaps(tb.bbox_mm, db.bbox_mm):
                warnings.append(
                    f"Page {pg.page_index + 1}: Text block '{tb.id}' overlaps diagram '{db.diagram_id}'."
                )
        for tbl in getattr(pg, "table_blocks", []):
            if _overlaps(tb.bbox_mm, tbl.bbox_mm):
                warnings.append(
                    f"Page {pg.page_index + 1}: Text block '{tb.id}' overlaps table '{tbl.table_id}'."
                )
        for res in pg.reserved_regions:
            if _overlaps(tb.bbox_mm, res.bbox_mm):
                warnings.append(
                    f"Page {pg.page_index + 1}: Text block '{tb.id}' enters reserved blank region '{res.diagram_id}'."
                )
    for tbl in getattr(pg, "table_blocks", []):
        for db in pg.diagram_blocks:
            if _overlaps(tbl.bbox_mm, db.bbox_mm):
                warnings.append(
                    f"Page {pg.page_index + 1}: Table '{tbl.table_id}' overlaps diagram '{db.diagram_id}'."
                )
    for i, db_a in enumerate(pg.diagram_blocks):
        for db_b in pg.diagram_blocks[i + 1 :]:
            if _overlaps(db_a.bbox_mm, db_b.bbox_mm):
                warnings.append(
                    f"Page {pg.page_index + 1}: Diagram '{db_a.diagram_id}' overlaps '{db_b.diagram_id}'."
                )
    return warnings


def _recompute_post_edit_warnings(
    state: "ActiveProjectState",
    page_index: int,
    machine: MachineProfile | None,
) -> list[str]:
    doc = state.drawing_document
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return []
    warnings = detect_page_overlaps(doc.pages[page_index])
    if machine is not None and state.trajectories is not None:
        plan = build_multipass_plan(
            state.trajectories,
            machine,
            orientation=state.page_config.orientation,
        )
        warnings.extend(plan.warnings)
    return list(dict.fromkeys(warnings))


def move_text_block(
    state: "ActiveProjectState",
    page_index: int,
    block_id: str,
    dx_mm: float,
    dy_mm: float,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Reposition a DrawingTextBlock, updating all underlying vector stroke coordinates and G-code state."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")

    pg = doc.pages[page_index]
    idx = next((i for i, tb in enumerate(pg.text_blocks) if tb.id == block_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Text block '{block_id}' not found on page {page_index + 1}.")

    tb = pg.text_blocks[idx]
    x_min, y_min, x_max, y_max = _page_printable_bounds(pg)
    bw, bh = tb.bbox_mm.width, tb.bbox_mm.height

    new_x0 = max(x_min, min(max(x_min, x_max - bw), tb.bbox_mm.x0 + dx_mm))
    new_y0 = max(y_min, min(max(y_min, y_max - bh), tb.bbox_mm.y0 + dy_mm))
    eff_dx = new_x0 - tb.bbox_mm.x0
    eff_dy = new_y0 - tb.bbox_mm.y0
    if abs(eff_dx) < 1e-4 and abs(eff_dy) < 1e-4:
        return DocumentEditResult(ok=False, message="Text block already at boundary or unchanged.")

    _push_undo(state)
    pg.text_blocks[idx] = tb.translated(eff_dx, eff_dy)
    pg.sync_flat_strokes()
    state.selected_page_index = page_index
    state.selected_element_kind = "text"
    state.selected_element_id = block_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated("Text block repositioned.")
    warnings = _recompute_post_edit_warnings(state, page_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Moved text block to ({new_x0:.1f}, {new_y0:.1f}) mm on Page {page_index + 1}.",
        warnings=warnings,
        new_page_index=page_index,
    )


def move_diagram_block(
    state: "ActiveProjectState",
    page_index: int,
    diagram_id: str,
    dx_mm: float,
    dy_mm: float,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Reposition a DrawingDiagramBlock on its current page while preserving all internal geometry."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")

    pg = doc.pages[page_index]
    idx = next((i for i, db in enumerate(pg.diagram_blocks) if db.diagram_id == diagram_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Diagram '{diagram_id}' not found on page {page_index + 1}.")

    db = pg.diagram_blocks[idx]
    x_min, y_min, x_max, y_max = _page_printable_bounds(pg)
    bw, bh = db.bbox_mm.width, db.bbox_mm.height

    new_x0 = max(x_min, min(max(x_min, x_max - bw), db.bbox_mm.x0 + dx_mm))
    new_y0 = max(y_min, min(max(y_min, y_max - bh), db.bbox_mm.y0 + dy_mm))
    eff_dx = new_x0 - db.bbox_mm.x0
    eff_dy = new_y0 - db.bbox_mm.y0
    if abs(eff_dx) < 1e-4 and abs(eff_dy) < 1e-4:
        return DocumentEditResult(ok=False, message="Diagram position unchanged or at margin limit.")

    _push_undo(state)
    pg.diagram_blocks[idx] = db.translated(eff_dx, eff_dy)
    pg.sync_flat_strokes()
    for det in state.detected_diagrams:
        if det.id == diagram_id:
            det.offset_x_mm += eff_dx
            det.offset_y_mm += eff_dy
            break

    state.selected_page_index = page_index
    state.selected_element_kind = "diagram"
    state.selected_element_id = diagram_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated("Diagram repositioned.")
    warnings = _recompute_post_edit_warnings(state, page_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Moved diagram '{diagram_id}' to ({new_x0:.1f}, {new_y0:.1f}) mm on Page {page_index + 1}.",
        warnings=warnings,
        new_page_index=page_index,
    )


def resize_diagram_block(
    state: "ActiveProjectState",
    page_index: int,
    diagram_id: str,
    new_width_mm: float,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Proportionally resize a DrawingDiagramBlock and all its vector shapes/connectors/labels."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")

    pg = doc.pages[page_index]
    idx = next((i for i, db in enumerate(pg.diagram_blocks) if db.diagram_id == diagram_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Diagram '{diagram_id}' not found on page {page_index + 1}.")

    db = pg.diagram_blocks[idx]
    x_min, y_min, x_max, y_max = _page_printable_bounds(pg)
    old_w = max(1e-3, db.bbox_mm.width)
    old_h = max(1e-3, db.bbox_mm.height)
    aspect = old_h / old_w

    max_w_allowed = max(15.0, x_max - db.bbox_mm.x0)
    max_h_allowed = max(15.0, y_max - db.bbox_mm.y0)
    max_w_by_height = max_h_allowed / max(0.05, aspect)
    clamped_w = max(15.0, min(new_width_mm, max_w_allowed, max_w_by_height))

    if abs(clamped_w - old_w) < 0.05:
        return DocumentEditResult(ok=False, message="Diagram size unchanged or constrained by margins.")

    _push_undo(state)
    scale_ratio = clamped_w / old_w
    resized = db.resized_proportionally(clamped_w)
    pg.diagram_blocks[idx] = resized
    pg.sync_flat_strokes()

    for det in state.detected_diagrams:
        if det.id == diagram_id:
            det.scale = max(0.2, min(3.0, det.scale * scale_ratio))
            break

    state.selected_page_index = page_index
    state.selected_element_kind = "diagram"
    state.selected_element_id = diagram_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated("Diagram resized.")
    warnings = _recompute_post_edit_warnings(state, page_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Resized diagram '{diagram_id}' to {resized.bbox_mm.width:.1f} × {resized.bbox_mm.height:.1f} mm.",
        warnings=warnings,
        new_page_index=page_index,
    )


def _find_non_overlapping_slot(
    dest_page: DrawingPage,
    w_mm: float,
    h_mm: float,
    preferred_x: float | None,
    preferred_y: float | None,
) -> tuple[float, float] | None:
    """Return valid (x0, y0) inside dest_page printable area that does not collide, or None."""
    x_min, y_min, x_max, y_max = _page_printable_bounds(dest_page)
    usable_w = x_max - x_min
    usable_h = y_max - y_min
    if w_mm > usable_w + 0.01 or h_mm > usable_h + 0.01:
        return None

    occupied: list[BBox] = [
        *[tb.bbox_mm for tb in dest_page.text_blocks],
        *[tbl.bbox_mm for tbl in getattr(dest_page, "table_blocks", [])],
        *[db.bbox_mm for db in dest_page.diagram_blocks],
        *[res.bbox_mm for res in dest_page.reserved_regions],
    ]

    def _free_at(cx: float, cy: float) -> bool:
        if cx < x_min - 0.01 or cy < y_min - 0.01 or cx + w_mm > x_max + 0.01 or cy + h_mm > y_max + 0.01:
            return False
        cand = BBox(x0=cx, y0=cy, x1=cx + w_mm, y1=cy + h_mm)
        for box in occupied:
            if not (cand.x1 <= box.x0 + 1.0 or box.x1 <= cand.x0 + 1.0 or cand.y1 <= box.y0 + 1.0 or box.y1 <= cand.y0 + 1.0):
                return False
        return True

    centered_x = x_min + max(0.0, (usable_w - w_mm) * 0.5)
    cand_xs: list[float] = []
    if preferred_x is not None:
        cand_xs.append(max(x_min, min(x_max - w_mm, preferred_x)))
    cand_xs.extend([centered_x, x_min, max(x_min, x_max - w_mm)])

    cand_ys: list[float] = []
    if preferred_y is not None:
        cand_ys.append(max(y_min, min(y_max - h_mm, preferred_y)))
    cand_ys.append(y_min)
    for box in occupied:
        cand_ys.append(box.y1 + 4.0)
        cand_ys.append(box.y0 - h_mm - 4.0)
    cand_ys.append(max(y_min, y_max - h_mm))

    for cy in cand_ys:
        for cx in cand_xs:
            if _free_at(cx, cy):
                return (cx, cy)

    # Fine vertical scan fallback in 4mm increments
    y_scan = y_min
    while y_scan + h_mm <= y_max + 0.01:
        for cx in cand_xs:
            if _free_at(cx, y_scan):
                return (cx, y_scan)
        y_scan += 4.0

    return None


def move_diagram_between_pages(
    state: "ActiveProjectState",
    src_page_index: int,
    dest_page_index: int,
    diagram_id: str,
    *,
    target_x_mm: float | None = None,
    target_y_mm: float | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move a diagram cleanly from src_page to dest_page without duplication and with room validation."""
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    if not (0 <= src_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid source page index.")
    if not (0 <= dest_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid destination page index.")
    if src_page_index == dest_page_index:
        return DocumentEditResult(ok=False, message="Source and destination pages are the same.")

    src_page = doc.pages[src_page_index]
    dest_page = doc.pages[dest_page_index]
    idx = next((i for i, db in enumerate(src_page.diagram_blocks) if db.diagram_id == diagram_id), -1)
    if idx < 0:
        return DocumentEditResult(
            ok=False,
            message=f"Diagram '{diagram_id}' was not found on Page {src_page_index + 1}.",
        )

    db = src_page.diagram_blocks[idx]
    slot = _find_non_overlapping_slot(
        dest_page,
        db.bbox_mm.width,
        db.bbox_mm.height,
        target_x_mm,
        target_y_mm,
    )
    if slot is None:
        return DocumentEditResult(
            ok=False,
            message=(
                f"Page {dest_page_index + 1} does not have enough free room to place diagram '{diagram_id}' "
                f"({db.bbox_mm.width:.1f} × {db.bbox_mm.height:.1f} mm) without overlapping existing content "
                "or exceeding margins."
            ),
        )

    _push_undo(state)
    place_x, place_y = slot
    moved_block = db.translated(place_x - db.bbox_mm.x0, place_y - db.bbox_mm.y0)

    src_page.diagram_blocks.pop(idx)
    dest_page.diagram_blocks.append(moved_block)
    src_page.sync_flat_strokes()
    dest_page.sync_flat_strokes()

    # Remove source page only if completely empty AND more than 1 page exists
    final_dest_index = dest_page_index
    if (
        len(doc.pages) > 1
        and not src_page.text_blocks
        and not getattr(src_page, "table_blocks", [])
        and not src_page.diagram_blocks
        and not src_page.reserved_regions
    ):
        doc.pages.pop(src_page_index)
        if src_page_index < final_dest_index:
            final_dest_index -= 1
        for i, p in enumerate(doc.pages):
            p.page_index = i

    for det in state.detected_diagrams:
        if det.id == diagram_id:
            det.page_number = final_dest_index + 1
            break

    state.selected_page_index = final_dest_index
    state.selected_element_kind = "diagram"
    state.selected_element_id = diagram_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(
        f"Diagram '{diagram_id}' moved from Page {src_page_index + 1} to Page {final_dest_index + 1}."
    )
    warnings = _recompute_post_edit_warnings(state, final_dest_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Moved diagram '{diagram_id}' to Page {final_dest_index + 1} at ({place_x:.1f}, {place_y:.1f}) mm.",
        warnings=warnings,
        new_page_index=final_dest_index,
    )


def delete_element(
    state: "ActiveProjectState",
    page_index: int,
    kind: str,
    element_id: str,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Delete a selected text or diagram block from the document and invalidate stale G-code."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")

    pg = doc.pages[page_index]
    exists = (
        (kind == "text" and any(tb.id == element_id for tb in pg.text_blocks))
        or (kind == "table" and any(tbl.table_id == element_id for tbl in getattr(pg, "table_blocks", [])))
        or (kind == "diagram" and any(db.diagram_id == element_id for db in pg.diagram_blocks))
        or (kind == "reserved" and any(rr.diagram_id == element_id for rr in pg.reserved_regions))
    )
    if not exists:
        return DocumentEditResult(ok=False, message="Selected element could not be deleted.")

    _push_undo(state)
    if kind == "text":
        pg.text_blocks = [tb for tb in pg.text_blocks if tb.id != element_id]
    elif kind == "table":
        pg.table_blocks = [tbl for tbl in pg.table_blocks if tbl.table_id != element_id]
    elif kind == "diagram":
        pg.diagram_blocks = [db for db in pg.diagram_blocks if db.diagram_id != element_id]
        for det in state.detected_diagrams:
            if det.id == element_id:
                det.inclusion_choice = "exclude_reflow"
                break
    elif kind == "reserved":
        pg.reserved_regions = [rr for rr in pg.reserved_regions if rr.diagram_id != element_id]

    pg.sync_flat_strokes()
    new_idx = page_index
    if (
        len(doc.pages) > 1
        and not pg.text_blocks
        and not getattr(pg, "table_blocks", [])
        and not pg.diagram_blocks
        and not pg.reserved_regions
    ):
        doc.pages.pop(page_index)
        for i, p in enumerate(doc.pages):
            p.page_index = i
        new_idx = min(page_index, len(doc.pages) - 1)

    state.selected_page_index = new_idx
    state.selected_element_kind = ""
    state.selected_element_id = ""
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Deleted {kind} element '{element_id}'.")
    warnings = _recompute_post_edit_warnings(state, new_idx, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Deleted {kind} element '{element_id}'.",
        warnings=warnings,
        new_page_index=new_idx,
    )


def undo_edit(state: "ActiveProjectState") -> DocumentEditResult:
    """Undo the most recent document geometry edit."""
    if not state.editor_undo_stack:
        return DocumentEditResult(ok=False, message="Nothing to undo.")
    current_snap = _snapshot_state(state)
    if current_snap is not None:
        state.editor_redo_stack.append(current_snap)
    prev_snap = state.editor_undo_stack.pop()
    _restore_snapshot(state, prev_snap)
    return DocumentEditResult(
        ok=True,
        message="Undid last document edit.",
        new_page_index=state.selected_page_index,
    )


def redo_edit(state: "ActiveProjectState") -> DocumentEditResult:
    """Redo the most recently undone document geometry edit."""
    if not state.editor_redo_stack:
        return DocumentEditResult(ok=False, message="Nothing to redo.")
    current_snap = _snapshot_state(state)
    if current_snap is not None:
        state.editor_undo_stack.append(current_snap)
    next_snap = state.editor_redo_stack.pop()
    _restore_snapshot(state, next_snap)
    return DocumentEditResult(
        ok=True,
        message="Redid document edit.",
        new_page_index=state.selected_page_index,
    )


class DocumentEditorBridge(QObject):
    """Qt event bus keeping main preview, compact thumbnail, full preview window, and state synchronized."""

    document_changed = Signal()
    selection_changed = Signal(int, str, str)  # (page_index, kind, element_id)
    page_changed = Signal(int)
    zoom_changed = Signal(float)
    edit_feedback = Signal(bool, str, list)  # (ok, message, warnings)

    def notify_document_changed(self) -> None:
        self.document_changed.emit()

    def notify_selection_changed(self, page_index: int, kind: str, element_id: str) -> None:
        self.selection_changed.emit(page_index, kind, element_id)

    def notify_page_changed(self, page_index: int) -> None:
        self.page_changed.emit(page_index)

    def notify_zoom_changed(self, zoom: float) -> None:
        self.zoom_changed.emit(zoom)

    def notify_edit_result(self, result: DocumentEditResult) -> None:
        self.edit_feedback.emit(result.ok, result.message, list(result.warnings))
        if result.ok:
            self.document_changed.emit()


def move_table_block(
    state: "ActiveProjectState",
    page_index: int,
    table_id: str,
    dx_mm: float,
    dy_mm: float,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Reposition a DrawingTableBlock together with all its cell borders and handwritten text."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")

    pg = doc.pages[page_index]
    idx = next((i for i, t in enumerate(pg.table_blocks) if t.table_id == table_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Table '{table_id}' not found on Page {page_index + 1}.")

    tbl = pg.table_blocks[idx]
    x_min, y_min, x_max, y_max = _page_printable_bounds(pg)
    bw, bh = tbl.bbox_mm.width, tbl.bbox_mm.height

    new_x0 = max(x_min, min(max(x_min, x_max - bw), tbl.bbox_mm.x0 + dx_mm))
    new_y0 = max(y_min, min(max(y_min, y_max - bh), tbl.bbox_mm.y0 + dy_mm))
    eff_dx = new_x0 - tbl.bbox_mm.x0
    eff_dy = new_y0 - tbl.bbox_mm.y0
    if abs(eff_dx) < 1e-4 and abs(eff_dy) < 1e-4:
        return DocumentEditResult(ok=False, message="Table already at page boundary or unchanged.")

    _push_undo(state)
    pg.table_blocks[idx] = tbl.translated(eff_dx, eff_dy)
    pg.sync_flat_strokes()
    state.selected_page_index = page_index
    state.selected_element_kind = "table"
    state.selected_element_id = table_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated("Table repositioned.")
    warnings = _recompute_post_edit_warnings(state, page_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Moved table '{table_id}' to ({new_x0:.1f}, {new_y0:.1f}) mm on Page {page_index + 1}.",
        warnings=warnings,
        new_page_index=page_index,
    )


def resize_table_block(
    state: "ActiveProjectState",
    page_index: int,
    table_id: str,
    new_width_mm: float,
    *,
    new_height_mm: float | None = None,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Resize a table proportionally and re-fit handwritten cell text inside new column/row bounds."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")

    pg = doc.pages[page_index]
    idx = next((i for i, t in enumerate(pg.table_blocks) if t.table_id == table_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Table '{table_id}' not found on Page {page_index + 1}.")

    tbl = pg.table_blocks[idx]
    if tbl.geometry_locked:
        return DocumentEditResult(ok=False, message=f"Table '{table_id}' geometry is locked.")

    x_min, y_min, x_max, y_max = _page_printable_bounds(pg)
    old_w = max(1e-3, tbl.bbox_mm.width)
    old_h = max(1e-3, tbl.bbox_mm.height)
    max_w_allowed = max(30.0, x_max - tbl.bbox_mm.x0)
    clamped_w = max(30.0, min(new_width_mm, max_w_allowed))
    ratio_w = clamped_w / old_w

    new_col_widths = [round(max(10.0, cw * ratio_w), 2) for cw in tbl.col_widths_mm]
    if new_height_mm is not None:
        max_h_allowed = max(20.0, y_max - tbl.bbox_mm.y0)
        clamped_h = max(20.0, min(new_height_mm, max_h_allowed))
        ratio_h = clamped_h / old_h
    else:
        ratio_h = ratio_w
        max_h_allowed = max(20.0, y_max - tbl.bbox_mm.y0)
        if old_h * ratio_h > max_h_allowed:
            ratio_h = max_h_allowed / old_h
    new_row_heights = [round(max(5.5, rh * ratio_h), 2) for rh in tbl.row_heights_mm]

    if abs(sum(new_col_widths) - old_w) < 0.05 and abs(sum(new_row_heights) - old_h) < 0.05:
        return DocumentEditResult(ok=False, message="Table dimensions unchanged.")

    updated = tbl.model_copy(
        update={
            "col_widths_mm": new_col_widths,
            "row_heights_mm": new_row_heights,
        }
    )
    return update_table_structure(
        state,
        page_index,
        updated,
        synthesizer=synthesizer,
        machine=machine,
    )


def update_table_structure(
    state: "ActiveProjectState",
    page_index: int,
    updated_table: DrawingTableBlock,
    *,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Commit edited table structure, column/row sizing, cell text/padding/offsets, and rebuild handwriting."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")

    pg = doc.pages[page_index]
    idx = next((i for i, t in enumerate(pg.table_blocks) if t.table_id == updated_table.table_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Table '{updated_table.table_id}' not found.")

    _push_undo(state)
    synth = TableSynthesizer(synthesizer or HandwritingSynthesizer())
    profile = state.active_profile or HandwritingProfile(name="Default Parametric Style")
    cfg = SynthesisConfig.from_page_config(state.page_config, base=state.synthesis_config)
    rebuilt = synth.rebuild_table_geometry_and_strokes(
        updated_table,
        profile=profile,
        config=cfg,
    )
    pg.table_blocks[idx] = rebuilt
    pg.sync_flat_strokes()
    state.selected_page_index = page_index
    state.selected_element_kind = "table"
    state.selected_element_id = rebuilt.table_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Updated table '{rebuilt.table_id}'.")
    warnings = _recompute_post_edit_warnings(state, page_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Updated table '{rebuilt.table_id}' ({rebuilt.rows_count}×{rebuilt.cols_count}).",
        warnings=warnings,
        new_page_index=page_index,
    )


def move_table_between_pages(
    state: "ActiveProjectState",
    src_page_index: int,
    dest_page_index: int,
    table_id: str,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move a structured table cleanly between pages preserving borders and cell handwriting."""
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    if not (0 <= src_page_index < len(doc.pages)) or not (0 <= dest_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid page index.")
    if src_page_index == dest_page_index:
        return DocumentEditResult(ok=False, message="Source and destination pages are the same.")

    src_page = doc.pages[src_page_index]
    dest_page = doc.pages[dest_page_index]
    idx = next((i for i, t in enumerate(src_page.table_blocks) if t.table_id == table_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Table '{table_id}' not found.")

    tbl = src_page.table_blocks[idx]
    slot = _find_non_overlapping_slot(dest_page, tbl.bbox_mm.width, tbl.bbox_mm.height, None, None)
    if slot is None:
        return DocumentEditResult(
            ok=False,
            message=f"Page {dest_page_index + 1} does not have enough free room for table '{table_id}'.",
        )

    _push_undo(state)
    px, py = slot
    moved_tbl = tbl.translated(px - tbl.bbox_mm.x0, py - tbl.bbox_mm.y0)
    src_page.table_blocks.pop(idx)
    dest_page.table_blocks.append(moved_tbl)
    src_page.sync_flat_strokes()
    dest_page.sync_flat_strokes()

    final_dest_index = dest_page_index
    if (
        len(doc.pages) > 1
        and not src_page.text_blocks
        and not src_page.table_blocks
        and not src_page.diagram_blocks
        and not src_page.reserved_regions
    ):
        doc.pages.pop(src_page_index)
        if src_page_index < final_dest_index:
            final_dest_index -= 1
        for i, p in enumerate(doc.pages):
            p.page_index = i

    state.selected_page_index = final_dest_index
    state.selected_element_kind = "table"
    state.selected_element_id = table_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Moved table '{table_id}' to Page {final_dest_index + 1}.")
    warnings = _recompute_post_edit_warnings(state, final_dest_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Moved table '{table_id}' to Page {final_dest_index + 1}.",
        warnings=warnings,
        new_page_index=final_dest_index,
    )


def edit_text_block_content(
    state: "ActiveProjectState",
    page_index: int,
    block_id: str,
    new_text: str,
    *,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Update a single text block's text and resynthesize only that block at its current position."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")
    pg = doc.pages[page_index]
    idx = next((i for i, tb in enumerate(pg.text_blocks) if tb.id == block_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Text block '{block_id}' not found.")

    clean_text = new_text.strip()
    if not clean_text:
        return DocumentEditResult(ok=False, message="Text block content cannot be empty.")

    tb = pg.text_blocks[idx]
    _push_undo(state)

    synth = synthesizer or HandwritingSynthesizer()
    profile = state.active_profile or HandwritingProfile(name="Default Parametric Style")
    cfg = SynthesisConfig.from_page_config(state.page_config, base=state.synthesis_config)
    sub_cfg = cfg.model_copy(
        update={
            "margin_left_mm": max(pg.margin_left_mm, tb.bbox_mm.x0),
            "margin_top_mm": max(pg.margin_top_mm, tb.bbox_mm.y0),
            "first_baseline_mm": max(pg.margin_top_mm, tb.bbox_mm.y0) + cfg.writing_size_mm,
            "draw_ruled_lines": False,
        }
    )
    traj = synth.synthesize(clean_text, profile=profile, config=sub_cfg)
    new_strokes = [s for p in traj.pages for s in p.strokes if not getattr(s, "is_diagram", False)]
    if not new_strokes:
        return DocumentEditResult(ok=False, message="Failed generating strokes for edited text.")

    pg.text_blocks[idx] = tb.model_copy(
        update={
            "text": clean_text,
            "bbox_mm": compute_strokes_bbox(new_strokes, fallback=tb.bbox_mm),
            "strokes": new_strokes,
        }
    )
    pg.sync_flat_strokes()
    state.selected_page_index = page_index
    state.selected_element_kind = "text"
    state.selected_element_id = block_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Edited text block '{block_id}'.")
    warnings = _recompute_post_edit_warnings(state, page_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Updated text block '{block_id}'.",
        warnings=warnings,
        new_page_index=page_index,
    )


def reorder_page_element(
    state: "ActiveProjectState",
    page_index: int,
    kind: str,
    element_id: str,
    delta: int,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Reorder an element within its category list on the current page (-1 up, +1 down)."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to reorder.")
    pg = doc.pages[page_index]
    step = -1 if delta < 0 else 1

    if kind == "text":
        items = pg.text_blocks
        idx = next((i for i, it in enumerate(items) if it.id == element_id), -1)
    elif kind == "table":
        items = pg.table_blocks
        idx = next((i for i, it in enumerate(items) if it.table_id == element_id), -1)
    elif kind == "diagram":
        items = pg.diagram_blocks
        idx = next((i for i, it in enumerate(items) if it.diagram_id == element_id), -1)
    else:
        return DocumentEditResult(ok=False, message="Element category cannot be reordered.")

    target = idx + step
    if idx < 0 or not (0 <= target < len(items)):
        return DocumentEditResult(ok=False, message="Element is already at list boundary.")

    _push_undo(state)
    items[idx], items[target] = items[target], items[idx]
    pg.sync_flat_strokes()
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Reordered {kind} element '{element_id}'.")
    warnings = _recompute_post_edit_warnings(state, page_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Reordered {kind} '{element_id}'.",
        warnings=warnings,
        new_page_index=page_index,
    )


def insert_library_diagram_into_page(
    state: "ActiveProjectState",
    page_index: int,
    library_diagram: DetectedDiagram,
    *,
    library_asset_id: str,
    vectorizer=None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Insert an independent copy of a stored Diagram Library asset into the target page."""
    import uuid
    from core.diagram.diagram_vectorizer import DiagramVectorizer

    doc = ensure_drawing_document(state)
    if doc is None or not doc.pages:
        return DocumentEditResult(ok=False, message="Generate or open a document before inserting a diagram.")
    idx = min(max(0, page_index), len(doc.pages) - 1)
    dest_page = doc.pages[idx]

    x_min, y_min, x_max, y_max = _page_printable_bounds(dest_page)
    usable_w = max(20.0, x_max - x_min)
    usable_h = max(20.0, y_max - y_min)

    aspect = library_diagram.page_bbox_pt.height / max(1.0, library_diagram.page_bbox_pt.width)
    base_w_mm = min(usable_w * 0.85, max(50.0, library_diagram.page_bbox_pt.width * 0.28))
    target_w = min(usable_w * 0.90, base_w_mm)
    target_h = target_w * aspect
    if target_h > usable_h * 0.65:
        target_h = usable_h * 0.65
        target_w = target_h / max(0.1, aspect)

    slot = _find_non_overlapping_slot(dest_page, target_w, target_h, None, None)
    if slot is None:
        place_x = x_min + max(0.0, (usable_w - target_w) * 0.5)
        place_y = y_min + max(0.0, min(usable_h - target_h, usable_h * 0.1))
    else:
        place_x, place_y = slot

    _push_undo(state)
    new_diag_id = f"lib_{uuid.uuid4().hex[:8]}"
    cloned = library_diagram.model_copy(
        deep=True,
        update={
            "id": new_diag_id,
            "page_number": idx + 1,
            "inclusion_choice": "include",
            "scale": 1.0,
            "offset_x_mm": 0.0,
            "offset_y_mm": 0.0,
            "library_asset_id": library_asset_id,
        },
    )
    vec = vectorizer or DiagramVectorizer()
    profile = state.active_profile or HandwritingProfile(name="Default Parametric Style")
    block = vec.vectorize_diagram(
        cloned,
        origin_x_mm=place_x,
        origin_y_mm=place_y,
        target_width_mm=target_w,
        target_height_mm=target_h,
        profile=profile,
        seed=state.synthesis_config.seed,
    )
    block = block.model_copy(update={"library_asset_id": library_asset_id})
    dest_page.diagram_blocks.append(block)
    dest_page.sync_flat_strokes()
    state.detected_diagrams.append(cloned)
    state.selected_page_index = idx
    state.selected_element_kind = "diagram"
    state.selected_element_id = new_diag_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Inserted diagram '{new_diag_id}' from Diagram Library.")
    warnings = _recompute_post_edit_warnings(state, idx, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Inserted library diagram onto Page {idx + 1} at ({place_x:.1f}, {place_y:.1f}) mm.",
        warnings=warnings,
        new_page_index=idx,
    )
