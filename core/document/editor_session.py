"""Unified authoritative document editor operations, synchronization, overlap & bounds checks, and Undo/Redo."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, Signal

from core.diagram.diagram_models import (
    BBox,
    DetectedDiagram,
    DrawingDiagramBlock,
    DrawingDocument,
    DrawingImageBlock,
    DrawingPage,
    DrawingSeparatorBlock,
    DrawingTableBlock,
    DrawingTableCell,
    DrawingTextBlock,
    ReservedBlankRegion,
    compute_strokes_bbox,
    scale_strokes,
)
from core.document.semantic_document import build_semantic_document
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
    overflow_code: str = ""  # "" | "NO_ROOM_ON_PAGE" | "ELEMENT_TOO_LARGE"
    can_shrink: bool = False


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


def _snapshot_state(
    state: "ActiveProjectState",
    *,
    page_indices: list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any] | None:
    doc = ensure_drawing_document(state)
    if doc is None:
        return None
    if page_indices is not None:
        valid = sorted({int(i) for i in page_indices if 0 <= int(i) < len(doc.pages)})
        if valid:
            return {
                "scope": "pages",
                "page_count": len(doc.pages),
                "pages": {
                    str(i): doc.pages[i].model_dump(
                        mode="json",
                        exclude={"handwriting_strokes", "diagram_strokes"},
                    )
                    for i in valid
                },
                "detected_diagrams": [d.model_dump(mode="json") for d in state.detected_diagrams],
                "document_text": state.document_text,
                "selected_page_index": int(state.selected_page_index),
                "selected_element_kind": str(state.selected_element_kind),
                "selected_element_id": str(state.selected_element_id),
            }
    return {
        "drawing_document": doc.model_dump(
            mode="json",
            exclude={"pages": {"__all__": {"handwriting_strokes", "diagram_strokes"}}},
        ),
        "detected_diagrams": [d.model_dump(mode="json") for d in state.detected_diagrams],
        "document_text": state.document_text,
        "selected_page_index": int(state.selected_page_index),
        "selected_element_kind": str(state.selected_element_kind),
        "selected_element_id": str(state.selected_element_id),
    }


def _restore_snapshot(state: "ActiveProjectState", snap: dict[str, Any]) -> None:
    if snap.get("scope") == "pages" and state.drawing_document is not None:
        doc = state.drawing_document
        for key, pg_data in (snap.get("pages") or {}).items():
            idx = int(key)
            if 0 <= idx < len(doc.pages):
                restored_pg = DrawingPage.model_validate(pg_data)
                restored_pg.page_index = idx
                restored_pg.sync_flat_strokes()
                doc.pages[idx] = restored_pg
    else:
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
    if "document_text" in snap:
        state.document_text = str(snap["document_text"])
    else:
        state.document_text = "\f".join(pg.text_content for pg in doc.pages)
    state.trajectories = doc.to_document_trajectories()
    state.semantic_document = build_semantic_document(
        doc,
        title=state.document_title or state.name,
        profile_id=state.active_profile_id,
        page_config=state.page_config,
        detected_diagrams=state.detected_diagrams,
    )
    state.dirty = True
    state.mark_gcode_outdated("Document geometry changed (Undo/Redo).")


def _push_undo(
    state: "ActiveProjectState",
    *,
    page_indices: list[int] | tuple[int, ...] | None = None,
) -> None:
    snap = _snapshot_state(state, page_indices=page_indices)
    if snap is not None:
        state.editor_undo_stack.append(snap)
        if len(state.editor_undo_stack) > MAX_UNDO_HISTORY:
            state.editor_undo_stack = state.editor_undo_stack[-MAX_UNDO_HISTORY:]
        state.editor_redo_stack.clear()


def _sync_state_after_edit(
    state: "ActiveProjectState",
    doc: DrawingDocument,
    *,
    page_index: int,
    kind: str,
    element_id: str,
    reason: str,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Shared authoritative commit finalizing trajectories, semantic tree, dirty state, and G-code lockout."""
    state.selected_page_index = min(max(0, page_index), max(0, len(doc.pages) - 1))
    state.selected_element_kind = kind
    state.selected_element_id = element_id
    state.document_text = "\f".join(pg.text_content for pg in doc.pages)
    state.trajectories = doc.to_document_trajectories()
    state.semantic_document = build_semantic_document(
        doc,
        title=state.document_title or state.name,
        profile_id=state.active_profile_id,
        page_config=state.page_config,
        detected_diagrams=state.detected_diagrams,
    )
    state.dirty = True
    state.mark_gcode_outdated(reason)
    warnings = _recompute_post_edit_warnings(state, state.selected_page_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=reason,
        warnings=warnings,
        new_page_index=state.selected_page_index,
    )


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
    if machine is not None and state.trajectories is not None and 0 <= page_index < len(state.trajectories.pages):
        single_page_traj = type(state.trajectories)(
            pages=[state.trajectories.pages[page_index]],
            seed=state.trajectories.seed,
            profile_name=state.trajectories.profile_name,
        )
        plan = build_multipass_plan(
            single_page_traj,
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

    _push_undo(state, page_indices=[page_index])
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


def move_text_blocks(
    state: "ActiveProjectState",
    page_index: int,
    block_ids: list[str] | tuple[str, ...],
    dx_mm: float,
    dy_mm: float,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Atomically translate a cluster of selected text blocks by the EXACT same (dx, dy) delta.

    Clamps the union bounding box against printable page bounds so the cluster never splits,
    never regenerates handwriting, and preserves relative spacing and stroke geometry.
    """
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")

    unique_ids = list(dict.fromkeys(bid for bid in block_ids if bid))
    if not unique_ids:
        return DocumentEditResult(ok=False, message="No text blocks selected.")
    if len(unique_ids) == 1:
        return move_text_block(state, page_index, unique_ids[0], dx_mm, dy_mm, machine=machine)

    pg = doc.pages[page_index]
    id_set = set(unique_ids)
    selected_indices = [i for i, tb in enumerate(pg.text_blocks) if tb.id in id_set]
    if len(selected_indices) != len(id_set):
        found = {pg.text_blocks[i].id for i in selected_indices}
        missing = [bid for bid in unique_ids if bid not in found]
        return DocumentEditResult(
            ok=False,
            message=f"Selected text block(s) not found on Page {page_index + 1}: {', '.join(missing)}.",
        )

    blocks = [pg.text_blocks[i] for i in selected_indices]
    ux0 = min(tb.bbox_mm.x0 for tb in blocks)
    uy0 = min(tb.bbox_mm.y0 for tb in blocks)
    ux1 = max(tb.bbox_mm.x1 for tb in blocks)
    uy1 = max(tb.bbox_mm.y1 for tb in blocks)
    gw, gh = ux1 - ux0, uy1 - uy0

    x_min, y_min, x_max, y_max = _page_printable_bounds(pg)
    new_ux0 = max(x_min, min(max(x_min, x_max - gw), ux0 + dx_mm))
    new_uy0 = max(y_min, min(max(y_min, y_max - gh), uy0 + dy_mm))
    eff_dx = new_ux0 - ux0
    eff_dy = new_uy0 - uy0
    if abs(eff_dx) < 1e-4 and abs(eff_dy) < 1e-4:
        return DocumentEditResult(ok=False, message="Selected cluster already at boundary or unchanged.")

    _push_undo(state, page_indices=[page_index])
    for i in selected_indices:
        pg.text_blocks[i] = pg.text_blocks[i].translated(eff_dx, eff_dy)
    pg.sync_flat_strokes()

    state.selected_page_index = page_index
    state.selected_element_kind = "text"
    state.selected_element_id = unique_ids[-1]
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Moved {len(selected_indices)} selected text blocks as a cluster.")
    warnings = _recompute_post_edit_warnings(state, page_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Moved {len(selected_indices)} selected line(s) by ({eff_dx:+.1f}, {eff_dy:+.1f}) mm on Page {page_index + 1}.",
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

    _push_undo(state, page_indices=[page_index])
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

    _push_undo(state, page_indices=[page_index])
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
    *,
    align_to_ruled: bool = False,
    allow_minor_margin_overhang: bool = False,
) -> tuple[float, float] | None:
    """Return valid (x0, y0) inside dest_page printable area that does not collide, or None."""
    x_min, y_min, x_max, y_max = _page_printable_bounds(dest_page)
    usable_w = x_max - x_min
    usable_h = y_max - y_min
    max_right = (
        min(dest_page.width_mm - 2.0, x_max + 3.5)
        if allow_minor_margin_overhang
        else x_max
    )
    eff_max_w = max_right - x_min
    if w_mm > eff_max_w + 0.01 or h_mm > usable_h + 0.01:
        return None

    occupied: list[BBox] = [
        *[tb.bbox_mm for tb in dest_page.text_blocks],
        *[tbl.bbox_mm for tbl in getattr(dest_page, "table_blocks", [])],
        *[db.bbox_mm for db in dest_page.diagram_blocks],
        *[im.bbox_mm for im in getattr(dest_page, "image_blocks", [])],
        *[sp.bbox_mm for sp in getattr(dest_page, "separator_blocks", [])],
        *[res.bbox_mm for res in dest_page.reserved_regions],
    ]

    def _free_at(cx: float, cy: float) -> bool:
        if cx < x_min - 0.01 or cy < y_min - 0.01 or cx + w_mm > max_right + 0.01 or cy + h_mm > y_max + 0.01:
            return False
        cand = BBox(x0=cx, y0=cy, x1=cx + w_mm, y1=cy + h_mm)
        for box in occupied:
            if not (cand.x1 <= box.x0 + 1.0 or box.x1 <= cand.x0 + 1.0 or cand.y1 <= box.y0 + 1.0 or box.y1 <= cand.y0 + 1.0):
                return False
        return True

    centered_x = x_min + max(0.0, (usable_w - w_mm) * 0.5)
    cand_xs: list[float] = []
    if preferred_x is not None:
        cand_xs.append(max(x_min, min(max(x_min, max_right - w_mm), preferred_x)))
    if align_to_ruled or allow_minor_margin_overhang:
        cand_xs.extend([x_min, centered_x, max(x_min, max_right - w_mm)])
    else:
        cand_xs.extend([centered_x, x_min, max(x_min, max_right - w_mm)])

    cand_ys: list[float] = []
    if preferred_y is not None:
        cand_ys.append(max(y_min, min(y_max - h_mm, preferred_y)))
    if align_to_ruled and dest_page.paper_type == "ruled" and dest_page.ruled_baselines_mm:
        first_line_drop = min(6.0, max(2.5, h_mm * 0.35))
        for ry in dest_page.ruled_baselines_mm:
            aligned_y = max(y_min, ry - first_line_drop)
            if aligned_y + h_mm <= y_max + 0.01:
                cand_ys.append(aligned_y)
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


def _create_blank_page_from_config(state: "ActiveProjectState", doc: DrawingDocument) -> DrawingPage:
    """Create a new empty DrawingPage matching active PageConfig or reference document geometry."""
    cfg = state.page_config
    ref_page = doc.pages[0] if doc.pages else None
    eff_w, eff_h = cfg.effective_dimensions() if hasattr(cfg, "effective_dimensions") else (
        ref_page.width_mm if ref_page else 210.0,
        ref_page.height_mm if ref_page else 297.0,
    )
    width_mm = float(eff_w)
    height_mm = float(eff_h)
    margin_left = float(getattr(cfg, "margin_left_mm", ref_page.margin_left_mm if ref_page else 15.0))
    margin_top = float(getattr(cfg, "margin_top_mm", ref_page.margin_top_mm if ref_page else 20.0))
    margin_right = float(getattr(cfg, "margin_right_mm", ref_page.margin_right_mm if ref_page else 15.0))
    margin_bottom = float(getattr(cfg, "margin_bottom_mm", ref_page.margin_bottom_mm if ref_page else 20.0))
    paper_type = str(getattr(cfg, "paper_type", ref_page.paper_type if ref_page else "unruled"))
    draw_ruled = bool(getattr(cfg, "draw_ruled_lines", ref_page.draw_ruled_lines if ref_page else False))
    if hasattr(cfg, "ruled_baseline_positions") and paper_type == "ruled":
        ruled_ys = list(cfg.ruled_baseline_positions())
    elif ref_page is not None and paper_type == "ruled":
        ruled_ys = list(ref_page.ruled_baselines_mm)
    else:
        ruled_ys = []
    pg = DrawingPage(
        page_index=len(doc.pages),
        width_mm=width_mm,
        height_mm=height_mm,
        margin_left_mm=margin_left,
        margin_top_mm=margin_top,
        margin_right_mm=margin_right,
        margin_bottom_mm=margin_bottom,
        paper_type="ruled" if paper_type == "ruled" else "unruled",
        draw_ruled_lines=draw_ruled,
        ruled_baselines_mm=ruled_ys,
    )
    pg.sync_flat_strokes()
    return pg


def append_new_blank_page(
    state: "ActiveProjectState",
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Append an empty page using active page configuration with Undo/Redo and G-code sync."""
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    _push_undo(state)
    new_page = _create_blank_page_from_config(state, doc)
    doc.pages.append(new_page)
    new_idx = len(doc.pages) - 1
    state.selected_page_index = new_idx
    state.selected_element_kind = ""
    state.selected_element_id = ""
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Created new Page {new_idx + 1}.")
    warnings = _recompute_post_edit_warnings(state, new_idx, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Created Page {new_idx + 1}.",
        warnings=warnings,
        new_page_index=new_idx,
    )


def _overflow_result(
    dest_page: DrawingPage,
    dest_page_index: int,
    kind: str,
    element_id: str,
    w_mm: float,
    h_mm: float,
    *,
    can_shrink: bool = True,
) -> DocumentEditResult:
    x_min, y_min, x_max, y_max = _page_printable_bounds(dest_page)
    usable_w = x_max - x_min
    usable_h = y_max - y_min
    code = "ELEMENT_TOO_LARGE" if (w_mm > usable_w + 0.01 or h_mm > usable_h + 0.01) else "NO_ROOM_ON_PAGE"
    return DocumentEditResult(
        ok=False,
        message=(
            f"The selected element does not fit on this page. "
            f"Page {dest_page_index + 1} does not have enough free room for {kind} '{element_id}' "
            f"({w_mm:.1f} × {h_mm:.1f} mm) without overlapping existing content or exceeding margins."
        ),
        overflow_code=code,
        can_shrink=can_shrink,
    )


def _cleanup_empty_src_page(doc: DrawingDocument, src_page_index: int, dest_page_index: int) -> int:
    """Remove source page when completely empty and more than 1 page remains; return adjusted dest index."""
    final_dest_index = dest_page_index
    if not (0 <= src_page_index < len(doc.pages)):
        return final_dest_index
    src_page = doc.pages[src_page_index]
    if (
        len(doc.pages) > 1
        and src_page_index != final_dest_index
        and not src_page.text_blocks
        and not getattr(src_page, "table_blocks", [])
        and not src_page.diagram_blocks
        and not getattr(src_page, "image_blocks", [])
        and not getattr(src_page, "separator_blocks", [])
        and not src_page.reserved_regions
    ):
        doc.pages.pop(src_page_index)
        if src_page_index < final_dest_index:
            final_dest_index -= 1
        for i, p in enumerate(doc.pages):
            p.page_index = i
    return final_dest_index


def move_diagram_between_pages(
    state: "ActiveProjectState",
    src_page_index: int,
    dest_page_index: int,
    diagram_id: str,
    *,
    target_x_mm: float | None = None,
    target_y_mm: float | None = None,
    create_if_missing: bool = False,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move a diagram cleanly from src_page to dest_page without duplication and with room validation."""
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    if not (0 <= src_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid source page index.")
    creating_new = create_if_missing and dest_page_index == len(doc.pages)
    if not creating_new and not (0 <= dest_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid destination page index.")
    if src_page_index == dest_page_index:
        return DocumentEditResult(ok=False, message="Source and destination pages are the same.")

    src_page = doc.pages[src_page_index]
    idx = next((i for i, db in enumerate(src_page.diagram_blocks) if db.diagram_id == diagram_id), -1)
    if idx < 0:
        return DocumentEditResult(
            ok=False,
            message=f"Diagram '{diagram_id}' was not found on Page {src_page_index + 1}.",
        )

    db = src_page.diagram_blocks[idx]
    dest_page = _create_blank_page_from_config(state, doc) if creating_new else doc.pages[dest_page_index]
    slot = _find_non_overlapping_slot(
        dest_page,
        db.bbox_mm.width,
        db.bbox_mm.height,
        target_x_mm,
        target_y_mm,
    )
    if slot is None:
        return _overflow_result(
            dest_page,
            dest_page_index,
            "diagram",
            diagram_id,
            db.bbox_mm.width,
            db.bbox_mm.height,
            can_shrink=True,
        )

    _push_undo(state)
    if creating_new:
        doc.pages.append(dest_page)
    place_x, place_y = slot
    moved_block = db.translated(place_x - db.bbox_mm.x0, place_y - db.bbox_mm.y0)

    src_page.diagram_blocks.pop(idx)
    dest_page.diagram_blocks.append(moved_block)
    src_page.sync_flat_strokes()
    dest_page.sync_flat_strokes()

    final_dest_index = _cleanup_empty_src_page(doc, src_page_index, dest_page_index)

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
        or (kind == "image" and any(im.image_id == element_id for im in getattr(pg, "image_blocks", [])))
        or (kind == "separator" and any(sp.id == element_id for sp in getattr(pg, "separator_blocks", [])))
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
    elif kind == "image":
        pg.image_blocks = [im for im in getattr(pg, "image_blocks", []) if im.image_id != element_id]
    elif kind == "separator":
        pg.separator_blocks = [sp for sp in getattr(pg, "separator_blocks", []) if sp.id != element_id]
    elif kind == "reserved":
        pg.reserved_regions = [rr for rr in pg.reserved_regions if rr.diagram_id != element_id]

    pg.sync_flat_strokes()
    new_idx = page_index
    if (
        len(doc.pages) > 1
        and not pg.text_blocks
        and not getattr(pg, "table_blocks", [])
        and not pg.diagram_blocks
        and not getattr(pg, "image_blocks", [])
        and not getattr(pg, "separator_blocks", [])
        and not pg.reserved_regions
    ):
        doc.pages.pop(page_index)
        for i, p in enumerate(doc.pages):
            p.page_index = i
        new_idx = min(page_index, len(doc.pages) - 1)

    return _sync_state_after_edit(
        state,
        doc,
        page_index=new_idx,
        kind="",
        element_id="",
        reason=f"Deleted {kind} element '{element_id}'.",
        machine=machine,
    )


def delete_elements(
    state: "ActiveProjectState",
    page_index: int,
    items: list[tuple[str, str]] | tuple[tuple[str, str], ...],
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Atomically delete one or more selected elements from a page in ONE transaction.

    Validates all targets before mutating so a partial failure never leaves the document
    corrupted. Removes each target exactly once, preserves relative order of all remaining
    elements, synchronizes flat strokes & trajectories once, and pushes one undo snapshot.
    """
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")

    unique_items = list(dict.fromkeys((str(k), str(eid)) for k, eid in items if k and eid))
    if not unique_items:
        return DocumentEditResult(ok=False, message="No elements selected.")

    pg = doc.pages[page_index]
    by_kind: dict[str, set[str]] = {}
    for kind, eid in unique_items:
        by_kind.setdefault(kind, set()).add(eid)

    def _exists(kind: str, eid: str) -> bool:
        return (
            (kind == "text" and any(tb.id == eid for tb in pg.text_blocks))
            or (kind == "table" and any(tbl.table_id == eid for tbl in getattr(pg, "table_blocks", [])))
            or (kind == "diagram" and any(db.diagram_id == eid for db in pg.diagram_blocks))
            or (kind == "image" and any(im.image_id == eid for im in getattr(pg, "image_blocks", [])))
            or (kind == "separator" and any(sp.id == eid for sp in getattr(pg, "separator_blocks", [])))
            or (kind == "reserved" and any(rr.diagram_id == eid for rr in pg.reserved_regions))
        )

    missing = [f"{k}:{eid}" for k, eid in unique_items if not _exists(k, eid)]
    if missing:
        return DocumentEditResult(
            ok=False,
            message=f"Selected element(s) not found on Page {page_index + 1}: {', '.join(missing)}.",
        )

    _push_undo(state)
    if "text" in by_kind:
        drop = by_kind["text"]
        pg.text_blocks = [tb for tb in pg.text_blocks if tb.id not in drop]
    if "table" in by_kind:
        drop = by_kind["table"]
        pg.table_blocks = [tbl for tbl in pg.table_blocks if tbl.table_id not in drop]
    if "diagram" in by_kind:
        drop = by_kind["diagram"]
        pg.diagram_blocks = [db for db in pg.diagram_blocks if db.diagram_id not in drop]
        for det in state.detected_diagrams:
            if det.id in drop:
                det.inclusion_choice = "exclude_reflow"
    if "image" in by_kind:
        drop = by_kind["image"]
        pg.image_blocks = [im for im in getattr(pg, "image_blocks", []) if im.image_id not in drop]
    if "separator" in by_kind:
        drop = by_kind["separator"]
        pg.separator_blocks = [sp for sp in getattr(pg, "separator_blocks", []) if sp.id not in drop]
    if "reserved" in by_kind:
        drop = by_kind["reserved"]
        pg.reserved_regions = [rr for rr in pg.reserved_regions if rr.diagram_id not in drop]

    pg.sync_flat_strokes()
    new_idx = page_index
    if (
        len(doc.pages) > 1
        and not pg.text_blocks
        and not getattr(pg, "table_blocks", [])
        and not pg.diagram_blocks
        and not getattr(pg, "image_blocks", [])
        and not getattr(pg, "separator_blocks", [])
        and not pg.reserved_regions
    ):
        doc.pages.pop(page_index)
        for i, p in enumerate(doc.pages):
            p.page_index = i
        new_idx = min(page_index, len(doc.pages) - 1)

    state.document_text = "\f".join(p.text_content for p in doc.pages)
    return _sync_state_after_edit(
        state,
        doc,
        page_index=new_idx,
        kind="",
        element_id="",
        reason=f"Deleted {len(unique_items)} element(s) from Page {page_index + 1}.",
        machine=machine,
    )


def undo_edit(state: "ActiveProjectState") -> DocumentEditResult:
    """Undo the most recent document geometry edit."""
    if not state.editor_undo_stack:
        return DocumentEditResult(ok=False, message="Nothing to undo.")
    prev_snap = state.editor_undo_stack.pop()
    scoped_pages = (
        [int(k) for k in (prev_snap.get("pages") or {}).keys()]
        if prev_snap.get("scope") == "pages"
        else None
    )
    current_snap = _snapshot_state(state, page_indices=scoped_pages)
    if current_snap is not None:
        state.editor_redo_stack.append(current_snap)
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
    next_snap = state.editor_redo_stack.pop()
    scoped_pages = (
        [int(k) for k in (next_snap.get("pages") or {}).keys()]
        if next_snap.get("scope") == "pages"
        else None
    )
    current_snap = _snapshot_state(state, page_indices=scoped_pages)
    if current_snap is not None:
        state.editor_undo_stack.append(current_snap)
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

    _push_undo(state, page_indices=[page_index])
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

    _push_undo(state, page_indices=[page_index])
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
    create_if_missing: bool = False,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move a structured table cleanly between pages preserving borders and cell handwriting."""
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    if not (0 <= src_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid page index.")
    creating_new = create_if_missing and dest_page_index == len(doc.pages)
    if not creating_new and not (0 <= dest_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid page index.")
    if src_page_index == dest_page_index:
        return DocumentEditResult(ok=False, message="Source and destination pages are the same.")

    src_page = doc.pages[src_page_index]
    idx = next((i for i, t in enumerate(src_page.table_blocks) if t.table_id == table_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Table '{table_id}' not found.")

    tbl = src_page.table_blocks[idx]
    dest_page = _create_blank_page_from_config(state, doc) if creating_new else doc.pages[dest_page_index]
    slot = _find_non_overlapping_slot(dest_page, tbl.bbox_mm.width, tbl.bbox_mm.height, None, None)
    if slot is None:
        return _overflow_result(
            dest_page,
            dest_page_index,
            "table",
            table_id,
            tbl.bbox_mm.width,
            tbl.bbox_mm.height,
            can_shrink=not tbl.geometry_locked,
        )

    _push_undo(state)
    if creating_new:
        doc.pages.append(dest_page)
    px, py = slot
    moved_tbl = tbl.translated(px - tbl.bbox_mm.x0, py - tbl.bbox_mm.y0)
    src_page.table_blocks.pop(idx)
    dest_page.table_blocks.append(moved_tbl)
    src_page.sync_flat_strokes()
    dest_page.sync_flat_strokes()

    final_dest_index = _cleanup_empty_src_page(doc, src_page_index, dest_page_index)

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


def move_text_between_pages(
    state: "ActiveProjectState",
    src_page_index: int,
    dest_page_index: int,
    block_id: str,
    *,
    target_x_mm: float | None = None,
    target_y_mm: float | None = None,
    create_if_missing: bool = False,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move a text block/paragraph/numbered list between pages preserving style, strokes, and numbering."""
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    if not (0 <= src_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid source page index.")
    creating_new = create_if_missing and dest_page_index == len(doc.pages)
    if not creating_new and not (0 <= dest_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid destination page index.")
    if src_page_index == dest_page_index:
        return DocumentEditResult(ok=False, message="Source and destination pages are the same.")

    src_page = doc.pages[src_page_index]
    idx = next((i for i, tb in enumerate(src_page.text_blocks) if tb.id == block_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Text block '{block_id}' not found on Page {src_page_index + 1}.")

    tb = src_page.text_blocks[idx]
    dest_page = _create_blank_page_from_config(state, doc) if creating_new else doc.pages[dest_page_index]
    pref_x = target_x_mm if target_x_mm is not None else max(dest_page.margin_left_mm, tb.bbox_mm.x0)
    slot = _find_non_overlapping_slot(
        dest_page,
        tb.bbox_mm.width,
        tb.bbox_mm.height,
        pref_x,
        target_y_mm,
        align_to_ruled=True,
        allow_minor_margin_overhang=True,
    )
    if slot is None:
        return _overflow_result(
            dest_page,
            dest_page_index,
            "text block",
            block_id,
            tb.bbox_mm.width,
            tb.bbox_mm.height,
            can_shrink=True,
        )

    _push_undo(state)
    if creating_new:
        doc.pages.append(dest_page)
    px, py = slot
    moved_tb = tb.translated(px - tb.bbox_mm.x0, py - tb.bbox_mm.y0)
    src_page.text_blocks.pop(idx)
    dest_page.text_blocks.append(moved_tb)
    src_page.sync_flat_strokes()
    dest_page.sync_flat_strokes()

    final_dest_index = _cleanup_empty_src_page(doc, src_page_index, dest_page_index)

    state.selected_page_index = final_dest_index
    state.selected_element_kind = "text"
    state.selected_element_id = block_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Moved text block '{block_id}' to Page {final_dest_index + 1}.")
    warnings = _recompute_post_edit_warnings(state, final_dest_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Moved text block '{block_id}' to Page {final_dest_index + 1} at ({px:.1f}, {py:.1f}) mm.",
        warnings=warnings,
        new_page_index=final_dest_index,
    )


def move_text_blocks_between_pages(
    state: "ActiveProjectState",
    src_page_index: int,
    dest_page_index: int,
    block_ids: list[str] | tuple[str, ...],
    *,
    create_if_missing: bool = False,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Batch-move multiple text blocks/lines to another page in ONE atomic transaction.

    Preserves each block's text, strokes, formatting/style, ID, and relative spacing/offsets,
    synchronizes the document once, and records a single undo/redo snapshot.
    """
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    if not (0 <= src_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid source page index.")
    creating_new = create_if_missing and dest_page_index == len(doc.pages)
    if not creating_new and not (0 <= dest_page_index < len(doc.pages)):
        if dest_page_index < 0:
            return DocumentEditResult(ok=False, message="Selected items are already on Page 1.")
        return DocumentEditResult(ok=False, message="Destination page is beyond the end of the document.")
    if src_page_index == dest_page_index:
        return DocumentEditResult(ok=False, message="Source and destination pages are the same.")

    unique_ids = list(dict.fromkeys(bid for bid in block_ids if bid))
    if not unique_ids:
        return DocumentEditResult(ok=False, message="No text blocks selected.")

    src_page = doc.pages[src_page_index]
    id_set = set(unique_ids)
    selected_indices = [i for i, tb in enumerate(src_page.text_blocks) if tb.id in id_set]
    if len(selected_indices) != len(id_set):
        found_ids = {src_page.text_blocks[i].id for i in selected_indices}
        missing = [bid for bid in unique_ids if bid not in found_ids]
        return DocumentEditResult(
            ok=False,
            message=f"Selected text block(s) not found on Page {src_page_index + 1}: {', '.join(missing)}.",
        )

    selected_blocks = [src_page.text_blocks[i] for i in selected_indices]
    ux0 = min(tb.bbox_mm.x0 for tb in selected_blocks)
    uy0 = min(tb.bbox_mm.y0 for tb in selected_blocks)
    ux1 = max(tb.bbox_mm.x1 for tb in selected_blocks)
    uy1 = max(tb.bbox_mm.y1 for tb in selected_blocks)
    group_w = max(1.0, ux1 - ux0)
    group_h = max(1.0, uy1 - uy0)

    dest_page = _create_blank_page_from_config(state, doc) if creating_new else doc.pages[dest_page_index]
    pref_x = max(dest_page.margin_left_mm, ux0)
    slot = _find_non_overlapping_slot(
        dest_page,
        group_w,
        group_h,
        pref_x,
        None,
        align_to_ruled=True,
        allow_minor_margin_overhang=True,
    )
    if slot is None:
        return _overflow_result(
            dest_page,
            dest_page_index,
            f"{len(selected_blocks)} text block(s)",
            unique_ids[0],
            group_w,
            group_h,
            can_shrink=False,
        )

    src_will_be_empty = (
        len(src_page.text_blocks) == len(selected_blocks)
        and not src_page.diagram_blocks
        and not getattr(src_page, "table_blocks", [])
        and not getattr(src_page, "image_blocks", [])
        and not getattr(src_page, "separator_blocks", [])
        and not src_page.reserved_regions
    )
    if creating_new or src_will_be_empty:
        _push_undo(state)
    else:
        _push_undo(state, page_indices=[src_page_index, dest_page_index])

    if creating_new:
        doc.pages.append(dest_page)

    px, py = slot
    dx = px - ux0
    dy = py - uy0
    moved_blocks = [tb.translated(dx, dy) for tb in selected_blocks]

    src_page.text_blocks = [tb for tb in src_page.text_blocks if tb.id not in id_set]
    dest_page.text_blocks.extend(moved_blocks)
    src_page.sync_flat_strokes()
    dest_page.sync_flat_strokes()

    final_dest_index = _cleanup_empty_src_page(doc, src_page_index, dest_page_index)

    state.selected_page_index = final_dest_index
    state.selected_element_kind = "text"
    state.selected_element_id = moved_blocks[0].id
    state.document_text = "\f".join(pg.text_content for pg in doc.pages)
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(
        f"Moved {len(moved_blocks)} text block(s) to Page {final_dest_index + 1}."
    )
    warnings = _recompute_post_edit_warnings(state, final_dest_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Moved {len(moved_blocks)} text block(s) to Page {final_dest_index + 1}.",
        warnings=warnings,
        new_page_index=final_dest_index,
    )


def move_reserved_between_pages(
    state: "ActiveProjectState",
    src_page_index: int,
    dest_page_index: int,
    diagram_id: str,
    *,
    create_if_missing: bool = False,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move a reserved blank region between pages with overlap validation."""
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    if not (0 <= src_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid source page index.")
    creating_new = create_if_missing and dest_page_index == len(doc.pages)
    if not creating_new and not (0 <= dest_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid destination page index.")
    if src_page_index == dest_page_index:
        return DocumentEditResult(ok=False, message="Source and destination pages are the same.")

    src_page = doc.pages[src_page_index]
    idx = next((i for i, rr in enumerate(src_page.reserved_regions) if rr.diagram_id == diagram_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Reserved region '{diagram_id}' not found.")

    rr = src_page.reserved_regions[idx]
    dest_page = _create_blank_page_from_config(state, doc) if creating_new else doc.pages[dest_page_index]
    w, h = rr.bbox_mm.width, rr.bbox_mm.height
    slot = _find_non_overlapping_slot(dest_page, w, h, None, None)
    if slot is None:
        return _overflow_result(
            dest_page,
            dest_page_index,
            "reserved region",
            diagram_id,
            w,
            h,
            can_shrink=True,
        )

    _push_undo(state)
    if creating_new:
        doc.pages.append(dest_page)
    px, py = slot
    moved_rr = rr.model_copy(update={"bbox_mm": BBox(x0=px, y0=py, x1=px + w, y1=py + h)})
    src_page.reserved_regions.pop(idx)
    dest_page.reserved_regions.append(moved_rr)
    src_page.sync_flat_strokes()
    dest_page.sync_flat_strokes()

    final_dest_index = _cleanup_empty_src_page(doc, src_page_index, dest_page_index)
    for det in state.detected_diagrams:
        if det.id == diagram_id:
            det.page_number = final_dest_index + 1
            break

    state.selected_page_index = final_dest_index
    state.selected_element_kind = "reserved"
    state.selected_element_id = diagram_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Moved reserved region '{diagram_id}' to Page {final_dest_index + 1}.")
    warnings = _recompute_post_edit_warnings(state, final_dest_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Moved reserved region '{diagram_id}' to Page {final_dest_index + 1}.",
        warnings=warnings,
        new_page_index=final_dest_index,
    )


def move_image_between_pages(
    state: "ActiveProjectState",
    src_page_index: int,
    dest_page_index: int,
    image_id: str,
    *,
    create_if_missing: bool = False,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move an image block cleanly between pages preserving raster bytes, crop, rotation, and tracing."""
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    if not (0 <= src_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid source page index.")
    creating_new = create_if_missing and dest_page_index == len(doc.pages)
    if not creating_new and not (0 <= dest_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid destination page index.")
    if src_page_index == dest_page_index:
        return DocumentEditResult(ok=False, message="Source and destination pages are the same.")

    src_page = doc.pages[src_page_index]
    idx = next((i for i, im in enumerate(src_page.image_blocks) if im.image_id == image_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Image '{image_id}' not found.")

    im = src_page.image_blocks[idx]
    dest_page = _create_blank_page_from_config(state, doc) if creating_new else doc.pages[dest_page_index]
    slot = _find_non_overlapping_slot(dest_page, im.bbox_mm.width, im.bbox_mm.height, None, None)
    if slot is None:
        return _overflow_result(
            dest_page,
            dest_page_index,
            "image",
            image_id,
            im.bbox_mm.width,
            im.bbox_mm.height,
            can_shrink=True,
        )

    _push_undo(state)
    if creating_new:
        doc.pages.append(dest_page)
    px, py = slot
    moved_im = im.translated(px - im.bbox_mm.x0, py - im.bbox_mm.y0)
    src_page.image_blocks.pop(idx)
    dest_page.image_blocks.append(moved_im)
    src_page.sync_flat_strokes()
    dest_page.sync_flat_strokes()

    final_dest_index = _cleanup_empty_src_page(doc, src_page_index, dest_page_index)
    return _sync_state_after_edit(
        state,
        doc,
        page_index=final_dest_index,
        kind="image",
        element_id=image_id,
        reason=f"Moved image '{image_id}' to Page {final_dest_index + 1}.",
        machine=machine,
    )


def move_separator_between_pages(
    state: "ActiveProjectState",
    src_page_index: int,
    dest_page_index: int,
    sep_id: str,
    *,
    create_if_missing: bool = False,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move a horizontal separator between pages."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= src_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document loaded.")
    creating_new = create_if_missing and dest_page_index == len(doc.pages)
    if not creating_new and not (0 <= dest_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid destination page index.")
    if src_page_index == dest_page_index:
        return DocumentEditResult(ok=False, message="Source and destination pages are the same.")

    src_page = doc.pages[src_page_index]
    idx = next((i for i, sp in enumerate(src_page.separator_blocks) if sp.id == sep_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Separator '{sep_id}' not found.")

    sp = src_page.separator_blocks[idx]
    dest_page = _create_blank_page_from_config(state, doc) if creating_new else doc.pages[dest_page_index]
    slot = _find_non_overlapping_slot(dest_page, sp.bbox_mm.width, sp.bbox_mm.height, dest_page.margin_left_mm, None)
    if slot is None:
        return _overflow_result(dest_page, dest_page_index, "separator", sep_id, sp.bbox_mm.width, sp.bbox_mm.height, can_shrink=False)

    _push_undo(state)
    if creating_new:
        doc.pages.append(dest_page)
    px, py = slot
    moved_sp = sp.translated(px - sp.bbox_mm.x0, py - sp.bbox_mm.y0)
    src_page.separator_blocks.pop(idx)
    dest_page.separator_blocks.append(moved_sp)
    src_page.sync_flat_strokes()
    dest_page.sync_flat_strokes()
    final_dest_index = _cleanup_empty_src_page(doc, src_page_index, dest_page_index)
    return _sync_state_after_edit(
        state,
        doc,
        page_index=final_dest_index,
        kind="separator",
        element_id=sep_id,
        reason=f"Moved separator '{sep_id}' to Page {final_dest_index + 1}.",
        machine=machine,
    )


def move_element_between_pages(
    state: "ActiveProjectState",
    src_page_index: int,
    dest_page_index: int,
    kind: str,
    element_id: str,
    *,
    create_if_missing: bool = False,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Unified dispatcher moving text, table, diagram, or reserved block across pages."""
    if kind == "text":
        return move_text_between_pages(
            state,
            src_page_index,
            dest_page_index,
            element_id,
            create_if_missing=create_if_missing,
            machine=machine,
        )
    if kind == "table":
        return move_table_between_pages(
            state,
            src_page_index,
            dest_page_index,
            element_id,
            create_if_missing=create_if_missing,
            machine=machine,
        )
    if kind == "diagram":
        return move_diagram_between_pages(
            state,
            src_page_index,
            dest_page_index,
            element_id,
            create_if_missing=create_if_missing,
            machine=machine,
        )
    if kind == "reserved":
        return move_reserved_between_pages(
            state,
            src_page_index,
            dest_page_index,
            element_id,
            create_if_missing=create_if_missing,
            machine=machine,
        )
    if kind == "image":
        return move_image_between_pages(
            state,
            src_page_index,
            dest_page_index,
            element_id,
            create_if_missing=create_if_missing,
            machine=machine,
        )
    if kind == "separator":
        return move_separator_between_pages(
            state,
            src_page_index,
            dest_page_index,
            element_id,
            create_if_missing=create_if_missing,
            machine=machine,
        )
    return DocumentEditResult(ok=False, message=f"Unsupported element type '{kind}'.")


def shrink_element_to_fit_page(
    state: "ActiveProjectState",
    src_page_index: int,
    dest_page_index: int,
    kind: str,
    element_id: str,
    *,
    create_if_missing: bool = False,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Explicit user-confirmed shrink & transfer when destination page cannot fit full-size element."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= src_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document loaded.")
    creating_new = create_if_missing and dest_page_index == len(doc.pages)
    if not creating_new and not (0 <= dest_page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid destination page index.")
    src_page = doc.pages[src_page_index]
    dest_page = _create_blank_page_from_config(state, doc) if creating_new else doc.pages[dest_page_index]

    ratios = (0.90, 0.80, 0.72, 0.64, 0.55, 0.45)

    if kind == "diagram":
        idx = next((i for i, d in enumerate(src_page.diagram_blocks) if d.diagram_id == element_id), -1)
        if idx < 0:
            return DocumentEditResult(ok=False, message=f"Diagram '{element_id}' not found.")
        db = src_page.diagram_blocks[idx]
        chosen: tuple[DrawingDiagramBlock, tuple[float, float]] | None = None
        for r in ratios:
            cand_w = max(15.0, db.bbox_mm.width * r)
            scaled = db.resized_proportionally(cand_w)
            slot = _find_non_overlapping_slot(dest_page, scaled.bbox_mm.width, scaled.bbox_mm.height, None, None)
            if slot is not None:
                chosen = (scaled, slot)
                break
        if chosen is None:
            return DocumentEditResult(
                ok=False,
                message=f"Could not reduce diagram '{element_id}' enough to fit cleanly on Page {dest_page_index + 1}.",
            )
        scaled, (px, py) = chosen
        _push_undo(state)
        if creating_new:
            doc.pages.append(dest_page)
        moved = scaled.translated(px - scaled.bbox_mm.x0, py - scaled.bbox_mm.y0)
        src_page.diagram_blocks.pop(idx)
        dest_page.diagram_blocks.append(moved)

    elif kind == "table":
        idx = next((i for i, t in enumerate(src_page.table_blocks) if t.table_id == element_id), -1)
        if idx < 0:
            return DocumentEditResult(ok=False, message=f"Table '{element_id}' not found.")
        tbl = src_page.table_blocks[idx]
        synth = TableSynthesizer(synthesizer or HandwritingSynthesizer())
        profile = state.active_profile or HandwritingProfile(name="Default Parametric Style")
        cfg = SynthesisConfig.from_page_config(state.page_config, base=state.synthesis_config)
        chosen_t: tuple[DrawingTableBlock, tuple[float, float]] | None = None
        for r in ratios[:5]:
            new_cws = [round(max(10.0, cw * r), 2) for cw in tbl.col_widths_mm]
            new_rhs = [round(max(5.5, rh * r), 2) for rh in tbl.row_heights_mm]
            cand_tbl = tbl.model_copy(
                update={"col_widths_mm": new_cws, "row_heights_mm": new_rhs, "geometry_locked": False}
            )
            rebuilt = synth.rebuild_table_geometry_and_strokes(cand_tbl, profile=profile, config=cfg)
            rebuilt = rebuilt.model_copy(update={"geometry_locked": tbl.geometry_locked})
            slot = _find_non_overlapping_slot(dest_page, rebuilt.bbox_mm.width, rebuilt.bbox_mm.height, None, None)
            if slot is not None:
                chosen_t = (rebuilt, slot)
                break
        if chosen_t is None:
            return DocumentEditResult(
                ok=False,
                message=f"Could not reduce table '{element_id}' enough to fit cleanly on Page {dest_page_index + 1}.",
            )
        rebuilt, (px, py) = chosen_t
        _push_undo(state)
        if creating_new:
            doc.pages.append(dest_page)
        src_page.table_blocks.pop(idx)
        dest_page.table_blocks.append(rebuilt.translated(px - rebuilt.bbox_mm.x0, py - rebuilt.bbox_mm.y0))

    elif kind == "text":
        idx = next((i for i, tb in enumerate(src_page.text_blocks) if tb.id == element_id), -1)
        if idx < 0:
            return DocumentEditResult(ok=False, message=f"Text block '{element_id}' not found.")
        tb = src_page.text_blocks[idx]
        chosen_tb: tuple[DrawingTextBlock, tuple[float, float]] | None = None
        for r in ratios[:5]:
            ox, oy = tb.bbox_mm.x0, tb.bbox_mm.y0
            new_strokes = scale_strokes(tb.strokes, ox, oy, r, r)
            new_box = BBox(
                x0=ox,
                y0=oy,
                x1=ox + max(8.0, tb.bbox_mm.width * r),
                y1=oy + max(4.0, tb.bbox_mm.height * r),
            )
            cand_tb = tb.model_copy(update={"strokes": new_strokes, "bbox_mm": new_box})
            slot = _find_non_overlapping_slot(
                dest_page,
                cand_tb.bbox_mm.width,
                cand_tb.bbox_mm.height,
                dest_page.margin_left_mm,
                None,
                align_to_ruled=True,
            )
            if slot is not None:
                chosen_tb = (cand_tb, slot)
                break
        if chosen_tb is None:
            return DocumentEditResult(
                ok=False,
                message=f"Could not reduce text block '{element_id}' enough to fit cleanly on Page {dest_page_index + 1}.",
            )
        cand_tb, (px, py) = chosen_tb
        _push_undo(state)
        if creating_new:
            doc.pages.append(dest_page)
        src_page.text_blocks.pop(idx)
        dest_page.text_blocks.append(cand_tb.translated(px - cand_tb.bbox_mm.x0, py - cand_tb.bbox_mm.y0))

    elif kind == "reserved":
        idx = next((i for i, rr in enumerate(src_page.reserved_regions) if rr.diagram_id == element_id), -1)
        if idx < 0:
            return DocumentEditResult(ok=False, message=f"Reserved region '{element_id}' not found.")
        rr = src_page.reserved_regions[idx]
        chosen_rr: tuple[ReservedBlankRegion, tuple[float, float]] | None = None
        for r in ratios:
            nw = max(10.0, rr.bbox_mm.width * r)
            nh = max(8.0, rr.bbox_mm.height * r)
            slot = _find_non_overlapping_slot(dest_page, nw, nh, None, None)
            if slot is not None:
                chosen_rr = (rr, slot)
                rr = rr.model_copy(
                    update={"bbox_mm": BBox(x0=slot[0], y0=slot[1], x1=slot[0] + nw, y1=slot[1] + nh)}
                )
                break
        if chosen_rr is None:
            return DocumentEditResult(
                ok=False,
                message=f"Could not reduce reserved region '{element_id}' to fit cleanly on Page {dest_page_index + 1}.",
            )
        _push_undo(state)
        if creating_new:
            doc.pages.append(dest_page)
        src_page.reserved_regions.pop(idx)
        dest_page.reserved_regions.append(rr)
    else:
        return DocumentEditResult(ok=False, message=f"Unsupported element type '{kind}'.")

    src_page.sync_flat_strokes()
    dest_page.sync_flat_strokes()
    final_dest_index = _cleanup_empty_src_page(doc, src_page_index, dest_page_index)
    if kind in {"diagram", "reserved"}:
        for det in state.detected_diagrams:
            if det.id == element_id:
                det.page_number = final_dest_index + 1
                break

    state.selected_page_index = final_dest_index
    state.selected_element_kind = kind
    state.selected_element_id = element_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Resized & moved {kind} '{element_id}' to Page {final_dest_index + 1}.")
    warnings = _recompute_post_edit_warnings(state, final_dest_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Reduced size and moved {kind} '{element_id}' to Page {final_dest_index + 1}.",
        warnings=warnings,
        new_page_index=final_dest_index,
    )


def duplicate_element(
    state: "ActiveProjectState",
    page_index: int,
    kind: str,
    element_id: str,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Create an independent duplicate of the selected element on the page (or a new page if full)."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to duplicate from.")
    pg = doc.pages[page_index]
    suffix = uuid.uuid4().hex[:5]

    if kind == "text":
        orig = next((t for t in pg.text_blocks if t.id == element_id), None)
        if orig is None:
            return DocumentEditResult(ok=False, message=f"Text block '{element_id}' not found.")
        w, h = orig.bbox_mm.width, orig.bbox_mm.height
        slot = _find_non_overlapping_slot(pg, w, h, orig.bbox_mm.x0, orig.bbox_mm.y1 + 4.0, align_to_ruled=True)
        dest_idx = page_index
        dest_pg = pg
        created_new = False
        if slot is None:
            dest_pg = _create_blank_page_from_config(state, doc)
            dest_idx = len(doc.pages)
            slot = _find_non_overlapping_slot(dest_pg, w, h, dest_pg.margin_left_mm, None, align_to_ruled=True)
            created_new = True
        if slot is None:
            return _overflow_result(dest_pg, dest_idx, "text block", element_id, w, h, can_shrink=False)
        _push_undo(state)
        if created_new:
            doc.pages.append(dest_pg)
        new_id = f"tb_{suffix}"
        dup = orig.translated(slot[0] - orig.bbox_mm.x0, slot[1] - orig.bbox_mm.y0).model_copy(update={"id": new_id})
        dest_pg.text_blocks.append(dup)

    elif kind == "table":
        orig_t = next((t for t in pg.table_blocks if t.table_id == element_id), None)
        if orig_t is None:
            return DocumentEditResult(ok=False, message=f"Table '{element_id}' not found.")
        w, h = orig_t.bbox_mm.width, orig_t.bbox_mm.height
        slot = _find_non_overlapping_slot(pg, w, h, orig_t.bbox_mm.x0, orig_t.bbox_mm.y1 + 4.0)
        dest_idx = page_index
        dest_pg = pg
        created_new = False
        if slot is None:
            dest_pg = _create_blank_page_from_config(state, doc)
            dest_idx = len(doc.pages)
            slot = _find_non_overlapping_slot(dest_pg, w, h, None, None)
            created_new = True
        if slot is None:
            return _overflow_result(dest_pg, dest_idx, "table", element_id, w, h, can_shrink=False)
        _push_undo(state)
        if created_new:
            doc.pages.append(dest_pg)
        new_id = f"tbl_{suffix}"
        dup_t = orig_t.translated(slot[0] - orig_t.bbox_mm.x0, slot[1] - orig_t.bbox_mm.y0).model_copy(
            update={"table_id": new_id}
        )
        dest_pg.table_blocks.append(dup_t)

    elif kind == "diagram":
        orig_d = next((d for d in pg.diagram_blocks if d.diagram_id == element_id), None)
        if orig_d is None:
            return DocumentEditResult(ok=False, message=f"Diagram '{element_id}' not found.")
        w, h = orig_d.bbox_mm.width, orig_d.bbox_mm.height
        slot = _find_non_overlapping_slot(pg, w, h, orig_d.bbox_mm.x0, orig_d.bbox_mm.y1 + 4.0)
        dest_idx = page_index
        dest_pg = pg
        created_new = False
        if slot is None:
            dest_pg = _create_blank_page_from_config(state, doc)
            dest_idx = len(doc.pages)
            slot = _find_non_overlapping_slot(dest_pg, w, h, None, None)
            created_new = True
        if slot is None:
            return _overflow_result(dest_pg, dest_idx, "diagram", element_id, w, h, can_shrink=False)
        _push_undo(state)
        if created_new:
            doc.pages.append(dest_pg)
        new_id = f"diag_{suffix}"
        dup_d = orig_d.translated(slot[0] - orig_d.bbox_mm.x0, slot[1] - orig_d.bbox_mm.y0).model_copy(
            update={"diagram_id": new_id}
        )
        dest_pg.diagram_blocks.append(dup_d)

    elif kind == "reserved":
        orig_r = next((r for r in pg.reserved_regions if r.diagram_id == element_id), None)
        if orig_r is None:
            return DocumentEditResult(ok=False, message=f"Reserved region '{element_id}' not found.")
        w, h = orig_r.bbox_mm.width, orig_r.bbox_mm.height
        slot = _find_non_overlapping_slot(pg, w, h, orig_r.bbox_mm.x0, orig_r.bbox_mm.y1 + 4.0)
        dest_idx = page_index
        dest_pg = pg
        created_new = False
        if slot is None:
            dest_pg = _create_blank_page_from_config(state, doc)
            dest_idx = len(doc.pages)
            slot = _find_non_overlapping_slot(dest_pg, w, h, None, None)
            created_new = True
        if slot is None:
            return _overflow_result(dest_pg, dest_idx, "reserved region", element_id, w, h, can_shrink=False)
        _push_undo(state)
        if created_new:
            doc.pages.append(dest_pg)
        new_id = f"res_{suffix}"
        dup_r = orig_r.model_copy(
            update={"diagram_id": new_id, "bbox_mm": BBox(x0=slot[0], y0=slot[1], x1=slot[0] + w, y1=slot[1] + h)}
        )
        dest_pg.reserved_regions.append(dup_r)

    else:
        return DocumentEditResult(ok=False, message=f"Unsupported element type '{kind}'.")

    dest_pg.sync_flat_strokes()
    state.selected_page_index = dest_idx
    state.selected_element_kind = kind
    state.selected_element_id = new_id
    state.trajectories = doc.to_document_trajectories()
    state.dirty = True
    state.mark_gcode_outdated(f"Duplicated {kind} '{element_id}' as '{new_id}' on Page {dest_idx + 1}.")
    warnings = _recompute_post_edit_warnings(state, dest_idx, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Duplicated {kind} '{element_id}' onto Page {dest_idx + 1}.",
        warnings=warnings,
        new_page_index=dest_idx,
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
    """Update a single text block's text and resynthesize only that block while preserving formatting and anchors."""
    from core.document.semantic_editor import edit_text_block_with_format

    return edit_text_block_with_format(
        state,
        page_index,
        block_id,
        new_text,
        synthesizer=synthesizer,
        machine=machine,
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

    _push_undo(state, page_indices=[page_index])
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


def _reindex_document_pages(doc: DrawingDocument) -> None:
    """Re-index page numbers consistently across DrawingDocument without regenerating handwriting."""
    for new_idx, pg in enumerate(doc.pages):
        pg.page_index = new_idx
        for tb in getattr(pg, "text_blocks", []):
            if hasattr(tb, "page_index"):
                tb.page_index = new_idx
        for db in getattr(pg, "diagram_blocks", []):
            if hasattr(db, "page_index"):
                db.page_index = new_idx
        for tbl in getattr(pg, "table_blocks", []):
            if hasattr(tbl, "page_index"):
                tbl.page_index = new_idx


def _sync_trajectories_pages_order(
    state: ProjectWorkspaceState,
    doc: DrawingDocument,
    index_mapping: list[int],
) -> None:
    """Reorder/drop existing PageTrajectories in lockstep with DrawingDocument without re-synthesis."""
    if state.trajectories is not None and len(state.trajectories.pages) >= len(index_mapping):
        old_pages = state.trajectories.pages
        if all(0 <= old_i < len(old_pages) for old_i in index_mapping):
            reordered = []
            for new_idx, old_i in enumerate(index_mapping):
                tpage = old_pages[old_i]
                tpage.page_index = new_idx
                reordered.append(tpage)
            state.trajectories.pages = reordered
            return
    state.trajectories = doc.to_document_trajectories()


def delete_page(
    state: ProjectWorkspaceState,
    page_index: int,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Delete an entire page and re-index remaining pages safely (never leaves 0 pages)."""
    doc = ensure_drawing_document(state)
    if doc is None or not doc.pages:
        return DocumentEditResult(ok=False, message="No pages available to delete.")
    total = len(doc.pages)
    if not (0 <= page_index < total):
        return DocumentEditResult(
            ok=False,
            message=f"Invalid page number {page_index + 1}. Valid range is 1 to {total}.",
        )
    if total <= 1:
        return DocumentEditResult(
            ok=False,
            message="Cannot delete the only remaining page in the document.",
        )

    _push_undo(state)
    removed = doc.pages.pop(page_index)
    old_indices = [i for i in range(total) if i != page_index]
    _reindex_document_pages(doc)
    _sync_trajectories_pages_order(state, doc, old_indices)

    new_sel = min(page_index, len(doc.pages) - 1)
    state.selected_page_index = new_sel
    state.selected_element_kind = ""
    state.selected_element_id = ""
    state.dirty = True
    state.mark_gcode_outdated(f"Deleted Page {page_index + 1}.")
    warnings = _recompute_post_edit_warnings(state, new_sel, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Deleted Page {page_index + 1} ({len(removed.text_blocks)} text block(s)). Now viewing Page {new_sel + 1} of {len(doc.pages)}.",
        warnings=warnings,
        new_page_index=new_sel,
    )


def move_page(
    state: ProjectWorkspaceState,
    src_index: int,
    dest_index: int,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move an entire page from src_index to dest_index preserving all content & strokes without re-synthesis."""
    doc = ensure_drawing_document(state)
    if doc is None or not doc.pages:
        return DocumentEditResult(ok=False, message="No pages available to reorder.")
    total = len(doc.pages)
    if not (0 <= src_index < total):
        return DocumentEditResult(
            ok=False,
            message=f"Source page {src_index + 1} is out of range (1..{total}).",
        )
    if not (0 <= dest_index < total):
        return DocumentEditResult(
            ok=False,
            message=f"Destination page {dest_index + 1} is out of range (1..{total}).",
        )
    if src_index == dest_index:
        return DocumentEditResult(
            ok=False,
            message=f"Page {src_index + 1} is already at position {dest_index + 1}.",
        )

    _push_undo(state)
    order = list(range(total))
    moved_old_idx = order.pop(src_index)
    order.insert(dest_index, moved_old_idx)

    moved_page = doc.pages.pop(src_index)
    doc.pages.insert(dest_index, moved_page)
    _reindex_document_pages(doc)
    _sync_trajectories_pages_order(state, doc, order)

    state.selected_page_index = dest_index
    state.selected_element_kind = ""
    state.selected_element_id = ""
    state.dirty = True
    state.mark_gcode_outdated(f"Moved Page {src_index + 1} to position {dest_index + 1}.")
    warnings = _recompute_post_edit_warnings(state, dest_index, machine or state.active_machine)
    return DocumentEditResult(
        ok=True,
        message=f"Moved Page {src_index + 1} to Page {dest_index + 1} of {total}.",
        warnings=warnings,
        new_page_index=dest_index,
    )


def move_page_forward(
    state: ProjectWorkspaceState,
    page_index: int,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move the specified page one position forward (toward the end of the document)."""
    return move_page(state, page_index, page_index + 1, machine=machine)


def move_page_backward(
    state: ProjectWorkspaceState,
    page_index: int,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move the specified page one position backward (toward the start of the document)."""
    return move_page(state, page_index, page_index - 1, machine=machine)
