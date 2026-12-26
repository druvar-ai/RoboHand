"""Intelligent content-aware empty-space detection, preview, and vertical compaction.

Rules strictly enforced:
- Detection and preview are 100% read-only (never mutate the live document).
- Compaction works on a transactional deep copy; never partially mutates the live document.
- Pure translation ONLY (never rescales, compresses, splits, or regenerates strokes).
- Strictly preserves reading order (page_index, y0, x0).
- Distinguishes normal line spacing from excessive internal gaps, trailing blank space,
  and completely empty pages.
- Validates total unit count, zero duplicates, printable bounds, and zero overlaps
  before committing as a single undo/redo step.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from core.diagram.diagram_models import BBox, DrawingDocument, DrawingPage

if TYPE_CHECKING:
    from core.document.editor_session import DocumentEditResult
    from core.printer.machine_profile import MachineProfile

RegionKind = Literal["empty_page", "trailing_space", "internal_gap"]


@dataclass(frozen=True)
class EmptySpaceRegion:
    """Automatically detected removable empty region on a document page."""

    region_id: str
    page_index: int
    kind: RegionKind
    bbox_mm: BBox
    height_mm: float
    description: str
    safe_to_remove: bool = True


@dataclass(frozen=True)
class _MovableUnit:
    kind: str  # "text" | "table" | "diagram" | "image" | "separator"
    uid: str
    obj: Any
    orig_page_index: int
    orig_bbox: BBox


def _unit_id(kind: str, obj: Any) -> str:
    if kind == "text":
        return str(obj.id)
    if kind == "table":
        return str(obj.table_id)
    if kind == "diagram":
        return str(obj.diagram_id)
    if kind == "image":
        return str(obj.image_id)
    if kind == "separator":
        return str(obj.id)
    return ""


def _collect_page_units(pg: DrawingPage, *, deep_copy: bool = False) -> list[_MovableUnit]:
    """Collect movable units on a page in reading order.

    ``deep_copy=False`` (default) avoids expensive stroke duplication during
    read-only detection, preview, and single-pass translation (since
    ``.translated()`` already returns a new object).
    """
    page_units: list[_MovableUnit] = []
    for tb in pg.text_blocks:
        obj = tb.model_copy(deep=True) if deep_copy else tb
        page_units.append(_MovableUnit("text", tb.id, obj, pg.page_index, tb.bbox_mm))
    for tbl in getattr(pg, "table_blocks", []):
        obj = tbl.model_copy(deep=True) if deep_copy else tbl
        page_units.append(_MovableUnit("table", tbl.table_id, obj, pg.page_index, tbl.bbox_mm))
    for db in pg.diagram_blocks:
        obj = db.model_copy(deep=True) if deep_copy else db
        page_units.append(_MovableUnit("diagram", db.diagram_id, obj, pg.page_index, db.bbox_mm))
    for im in getattr(pg, "image_blocks", []):
        obj = im.model_copy(deep=True) if deep_copy else im
        page_units.append(_MovableUnit("image", im.image_id, obj, pg.page_index, im.bbox_mm))
    for sp in getattr(pg, "separator_blocks", []):
        obj = sp.model_copy(deep=True) if deep_copy else sp
        page_units.append(_MovableUnit("separator", sp.id, obj, pg.page_index, sp.bbox_mm))
    page_units.sort(key=lambda u: (round(u.orig_bbox.y0, 2), round(u.orig_bbox.x0, 2)))
    return page_units


def _collect_ordered_units(doc: DrawingDocument, *, deep_copy: bool = False) -> list[_MovableUnit]:
    """Collect every movable content unit across all pages in strict reading order."""
    units: list[_MovableUnit] = []
    for pg in doc.pages:
        units.extend(_collect_page_units(pg, deep_copy=deep_copy))
    return units


def detect_empty_space_regions(
    doc: DrawingDocument,
    *,
    min_internal_gap_mm: float = 16.0,
    min_trailing_space_mm: float = 22.0,
) -> list[EmptySpaceRegion]:
    """Read-only scan identifying empty pages, large internal gaps, and trailing blank space."""
    regions: list[EmptySpaceRegion] = []
    if not doc.pages:
        return regions

    for pg in doc.pages:
        x_min = pg.margin_left_mm
        y_min = pg.margin_top_mm
        x_max = max(x_min + 1.0, pg.width_mm - pg.margin_right_mm)
        y_max = max(y_min + 1.0, pg.height_mm - pg.margin_bottom_mm)
        has_reserved = bool(pg.reserved_regions)
        units = _collect_page_units(pg)

        if not units:
            h = round(y_max - y_min, 1)
            regions.append(
                EmptySpaceRegion(
                    region_id=f"p{pg.page_index + 1}_empty",
                    page_index=pg.page_index,
                    kind="empty_page",
                    bbox_mm=BBox(x0=x_min, y0=y_min, x1=x_max, y1=y_max),
                    height_mm=h,
                    description=f"Page {pg.page_index + 1} — Empty page ({h:.0f} mm)",
                    safe_to_remove=not has_reserved,
                )
            )
            continue

        # Detect large internal vertical gaps (normal 7.5-10mm line spacing is untouched)
        prev_bottom = units[0].orig_bbox.y1
        gap_idx = 0
        for u in units[1:]:
            gap = u.orig_bbox.y0 - prev_bottom
            if gap >= min_internal_gap_mm:
                gap_idx += 1
                gh = round(gap, 1)
                regions.append(
                    EmptySpaceRegion(
                        region_id=f"p{pg.page_index + 1}_gap_{gap_idx}",
                        page_index=pg.page_index,
                        kind="internal_gap",
                        bbox_mm=BBox(x0=x_min, y0=prev_bottom, x1=x_max, y1=u.orig_bbox.y0),
                        height_mm=gh,
                        description=f"Page {pg.page_index + 1} — Large gap #{gap_idx} ({gh:.0f} mm)",
                        safe_to_remove=not has_reserved,
                    )
                )
            if u.orig_bbox.y1 > prev_bottom:
                prev_bottom = u.orig_bbox.y1

        # Detect trailing unused vertical space at bottom of page
        trailing = y_max - prev_bottom
        if trailing >= min_trailing_space_mm:
            th = round(trailing, 1)
            regions.append(
                EmptySpaceRegion(
                    region_id=f"p{pg.page_index + 1}_trailing",
                    page_index=pg.page_index,
                    kind="trailing_space",
                    bbox_mm=BBox(x0=x_min, y0=prev_bottom, x1=x_max, y1=y_max),
                    height_mm=th,
                    description=f"Page {pg.page_index + 1} — Trailing blank space ({th:.0f} mm)",
                    safe_to_remove=not has_reserved,
                )
            )

    return regions


def _bbox_overlaps(a: BBox, b: BBox, tol: float = 0.25) -> bool:
    return (
        a.x0 < b.x1 - tol
        and a.x1 > b.x0 + tol
        and a.y0 < b.y1 - tol
        and a.y1 > b.y0 + tol
    )


def _blank_page_like(template: DrawingPage, page_index: int) -> DrawingPage:
    return DrawingPage(
        page_index=page_index,
        width_mm=template.width_mm,
        height_mm=template.height_mm,
        margin_left_mm=template.margin_left_mm,
        margin_top_mm=template.margin_top_mm,
        margin_right_mm=template.margin_right_mm,
        margin_bottom_mm=template.margin_bottom_mm,
        paper_type=template.paper_type,
        ruled_baselines_mm=list(template.ruled_baselines_mm),
        page_break_before=False,
    )


def _validate_compacted_document(
    orig_units: list[_MovableUnit],
    new_doc: DrawingDocument,
) -> tuple[bool, str]:
    """Verify zero lost/duplicated units, printable bounds, and zero overlaps."""
    expected_keys = {(u.kind, u.uid) for u in orig_units}
    seen_keys: set[tuple[str, str]] = set()

    for pg in new_doc.pages:
        x_min = pg.margin_left_mm - 0.5
        y_min = pg.margin_top_mm - 0.5
        x_max = pg.width_mm - pg.margin_right_mm + 0.5
        y_max = pg.height_mm - pg.margin_bottom_mm + 0.5

        placed_boxes: list[tuple[str, BBox]] = []
        for kind, coll in (
            ("text", pg.text_blocks),
            ("table", getattr(pg, "table_blocks", [])),
            ("diagram", pg.diagram_blocks),
            ("image", getattr(pg, "image_blocks", [])),
            ("separator", getattr(pg, "separator_blocks", [])),
        ):
            for obj in coll:
                key = (kind, _unit_id(kind, obj))
                if key in seen_keys:
                    return False, f"Duplicate element detected during compaction: {key}"
                seen_keys.add(key)
                bb = obj.bbox_mm
                if bb.x0 < x_min - 2.0 or bb.y0 < y_min - 2.0 or bb.x1 > x_max + 2.0 or bb.y1 > y_max + 2.0:
                    return False, f"Element {key} exceeds printable bounds on Page {pg.page_index + 1}."
                for other_id, other_bb in placed_boxes:
                    if _bbox_overlaps(bb, other_bb):
                        return False, f"Overlap detected between {key} and {other_id} on Page {pg.page_index + 1}."
                placed_boxes.append((f"{kind}:{key[1]}", bb))

    if seen_keys != expected_keys:
        return False, "Compaction changed the set of document elements (loss or mismatch)."
    return True, ""


def compute_compacted_document(
    doc: DrawingDocument,
    *,
    min_saving_mm: float = 8.0,
    gap_mm: float = 2.5,
    selected_region_ids: set[str] | None = None,
    all_regions: list[EmptySpaceRegion] | None = None,
) -> tuple[bool, bool, str, DrawingDocument | None, int, int]:
    """Build a compacted copy of ``doc`` without mutating the input.

    Returns:
        ``(ok, changed, message, new_doc_or_none, moved_count, removed_blank_pages)``
    """
    if not doc.pages:
        return False, False, "No document pages available to compact.", None, 0, 0

    if selected_region_ids is not None and len(selected_region_ids) == 0:
        return True, False, "No empty regions selected for removal.", None, 0, 0

    if any(bool(pg.reserved_regions) for pg in doc.pages):
        return (
            False,
            False,
            "Layout unchanged because safe compaction was not possible (document contains reserved regions).",
            None,
            0,
            0,
        )

    orig_units = _collect_ordered_units(doc)
    orig_page_count = len(doc.pages)

    if not orig_units:
        if orig_page_count > 1:
            single = _blank_page_like(doc.pages[0], 0)
            single.sync_flat_strokes()
            new_doc = DrawingDocument(pages=[single])
            return (
                True,
                True,
                f"Empty space removed successfully. Removed {orig_page_count - 1} blank page(s).",
                new_doc,
                0,
                orig_page_count - 1,
            )
        return True, False, "No significant empty space found.", None, 0, 0

    # Filter pages/gaps if caller selected specific regions
    allow_reflow = True
    allowed_empty_pages: set[int] | None = None
    if selected_region_ids is not None:
        all_regs = all_regions if all_regions is not None else detect_empty_space_regions(doc)
        chosen = [r for r in all_regs if r.region_id in selected_region_ids and r.safe_to_remove]
        if not chosen:
            return True, False, "No safe selected empty regions to remove.", None, 0, 0
        allowed_empty_pages = {r.page_index for r in chosen if r.kind == "empty_page"}
        allow_reflow = any(r.kind in {"trailing_space", "internal_gap"} for r in chosen)

    if not allow_reflow and allowed_empty_pages is not None:
        kept_pages = [
            pg.model_copy(deep=True)
            for pg in doc.pages
            if pg.page_index not in allowed_empty_pages or bool(_collect_page_units(pg))
        ]
        if not kept_pages:
            kept_pages = [_blank_page_like(doc.pages[0], 0)]
        for i, pg in enumerate(kept_pages):
            pg.page_index = i
            pg.sync_flat_strokes()
        removed = orig_page_count - len(kept_pages)
        if removed <= 0:
            return True, False, "No significant empty space found.", None, 0, 0
        new_doc = DrawingDocument(pages=kept_pages)
        return (
            True,
            True,
            f"Empty space removed successfully ({removed} blank page(s) removed; {len(new_doc.pages)} page(s) remaining).",
            new_doc,
            0,
            removed,
        )

    template = doc.pages[0]
    new_pages: list[DrawingPage] = [_blank_page_like(template, 0)]
    cur_pg = new_pages[0]
    y_min = cur_pg.margin_top_mm
    y_max = cur_pg.height_mm - cur_pg.margin_bottom_mm
    x_min = cur_pg.margin_left_mm
    x_max = cur_pg.width_mm - cur_pg.margin_right_mm
    cursor_y = y_min
    moved_count = 0
    total_y_saved_mm = 0.0

    for unit in orig_units:
        bb = unit.orig_bbox
        uh = max(0.5, bb.height)
        uw = max(0.5, bb.width)
        usable_h = max(1.0, y_max - y_min)
        usable_w = max(1.0, x_max - x_min)

        if uh > usable_h + 2.0 or uw > usable_w + 2.0:
            return (
                False,
                False,
                "Layout unchanged because safe compaction was not possible (an element exceeds printable page size).",
                None,
                0,
                0,
            )

        if cursor_y > y_min + 0.01 and (cursor_y + uh) > y_max + 0.01:
            cur_pg = _blank_page_like(template, len(new_pages))
            new_pages.append(cur_pg)
            y_min = cur_pg.margin_top_mm
            y_max = cur_pg.height_mm - cur_pg.margin_bottom_mm
            x_min = cur_pg.margin_left_mm
            x_max = cur_pg.width_mm - cur_pg.margin_right_mm
            cursor_y = y_min

        target_x0 = max(x_min, min(max(x_min, x_max - uw), bb.x0))
        dx = target_x0 - bb.x0
        dy = cursor_y - bb.y0
        translated = unit.obj.translated(dx, dy)

        if unit.kind == "text":
            cur_pg.text_blocks.append(translated)
        elif unit.kind == "table":
            cur_pg.table_blocks.append(translated)
        elif unit.kind == "diagram":
            cur_pg.diagram_blocks.append(translated)
        elif unit.kind == "image":
            cur_pg.image_blocks.append(translated)
        elif unit.kind == "separator":
            cur_pg.separator_blocks.append(translated)

        if cur_pg.page_index != unit.orig_page_index or abs(dx) >= 0.5 or abs(dy) >= 0.5:
            moved_count += 1
        if cur_pg.page_index < unit.orig_page_index:
            total_y_saved_mm += usable_h
        elif cur_pg.page_index == unit.orig_page_index and dy < -0.1:
            total_y_saved_mm += abs(dy)

        cursor_y = translated.bbox_mm.y1 + gap_mm

    for pg in new_pages:
        pg.sync_flat_strokes()

    new_doc = DrawingDocument(pages=new_pages)
    valid, reason = _validate_compacted_document(orig_units, new_doc)
    if not valid:
        return (
            False,
            False,
            f"Layout unchanged because safe compaction was not possible ({reason}).",
            None,
            0,
            0,
        )

    removed_pages = max(0, orig_page_count - len(new_doc.pages))
    if removed_pages == 0 and total_y_saved_mm < min_saving_mm:
        return True, False, "No significant empty space found.", None, 0, 0

    msg = "Empty space removed successfully."
    if removed_pages > 0:
        msg = f"Empty space removed successfully ({removed_pages} blank/extra page(s) removed; {len(new_doc.pages)} page(s) remaining)."
    return True, True, msg, new_doc, moved_count, removed_pages


def compute_compacted_page(
    page: DrawingPage,
    *,
    min_saving_mm: float = 8.0,
    gap_mm: float = 2.5,
    selected_region_ids: set[str] | None = None,
) -> tuple[bool, bool, str, DrawingPage | None, int]:
    """Compact unused vertical space strictly within ONE page without affecting any other page.

    Returns ``(ok, changed, message, new_page_or_none, moved_count)``.
    """
    if selected_region_ids is not None and len(selected_region_ids) == 0:
        return True, False, "No empty regions selected on this page.", None, 0
    if bool(page.reserved_regions):
        return (
            False,
            False,
            f"Page {page.page_index + 1} unchanged because it contains reserved regions.",
            None,
            0,
        )

    units = _collect_page_units(page, deep_copy=False)
    if not units:
        return True, False, f"Page {page.page_index + 1} is empty (no content to compact).", None, 0

    new_pg = _blank_page_like(page, page.page_index)
    y_min = new_pg.margin_top_mm
    y_max = new_pg.height_mm - new_pg.margin_bottom_mm
    x_min = new_pg.margin_left_mm
    x_max = new_pg.width_mm - new_pg.margin_right_mm
    cursor_y = y_min
    moved_count = 0
    total_y_saved_mm = 0.0

    for unit in units:
        bb = unit.orig_bbox
        uh = max(0.5, bb.height)
        uw = max(0.5, bb.width)
        if cursor_y + uh > y_max + 2.0 or uw > (x_max - x_min) + 2.0:
            return (
                False,
                False,
                f"Page {page.page_index + 1} unchanged because safe compaction would exceed printable bounds.",
                None,
                0,
            )
        target_x0 = max(x_min, min(max(x_min, x_max - uw), bb.x0))
        dx = target_x0 - bb.x0
        dy = cursor_y - bb.y0
        translated = unit.obj.translated(dx, dy)
        if unit.kind == "text":
            new_pg.text_blocks.append(translated)
        elif unit.kind == "table":
            new_pg.table_blocks.append(translated)
        elif unit.kind == "diagram":
            new_pg.diagram_blocks.append(translated)
        elif unit.kind == "image":
            new_pg.image_blocks.append(translated)
        elif unit.kind == "separator":
            new_pg.separator_blocks.append(translated)

        if abs(dx) >= 0.5 or abs(dy) >= 0.5:
            moved_count += 1
        if dy < -0.1:
            total_y_saved_mm += abs(dy)
        cursor_y = translated.bbox_mm.y1 + gap_mm

    new_pg.sync_flat_strokes()
    tmp_doc = DrawingDocument(pages=[new_pg])
    valid, reason = _validate_compacted_document(units, tmp_doc)
    if not valid:
        return (
            False,
            False,
            f"Page {page.page_index + 1} unchanged because safe compaction was not possible ({reason}).",
            None,
            0,
        )

    if total_y_saved_mm < min_saving_mm:
        return True, False, f"No significant empty space found on Page {page.page_index + 1}.", None, 0

    return (
        True,
        True,
        f"Empty space removed on Page {page.page_index + 1} ({moved_count} unit(s) compacted, ~{total_y_saved_mm:.1f} mm saved).",
        new_pg,
        moved_count,
    )


def compact_current_page_empty_space(
    state: Any,
    page_index: int | None = None,
    *,
    min_saving_mm: float = 8.0,
    gap_mm: float = 2.5,
    selected_region_ids: set[str] | None = None,
    machine: "MachineProfile | None" = None,
) -> "DocumentEditResult":
    """Transactionally compact vertical empty space strictly on ONE page as a single undoable edit."""
    from core.document.editor_session import (
        DocumentEditResult,
        _push_undo,
        _sync_state_after_edit,
        ensure_drawing_document,
    )

    doc = ensure_drawing_document(state)
    if doc is None or not doc.pages:
        return DocumentEditResult(ok=False, message="No active document loaded.")

    idx = state.selected_page_index if page_index is None else int(page_index)
    if not (0 <= idx < len(doc.pages)):
        return DocumentEditResult(ok=False, message=f"Invalid page index {idx + 1}.")

    ok, changed, msg, new_pg, _moved = compute_compacted_page(
        doc.pages[idx],
        min_saving_mm=min_saving_mm,
        gap_mm=gap_mm,
        selected_region_ids=selected_region_ids,
    )
    if not ok or not changed or new_pg is None:
        return DocumentEditResult(ok=ok, message=msg, new_page_index=idx)

    _push_undo(state, page_indices=[idx])
    doc.pages[idx] = new_pg
    state.document_text = "\f".join(p.text_content for p in doc.pages)
    return _sync_state_after_edit(
        state,
        doc,
        page_index=idx,
        kind="",
        element_id="",
        reason=msg,
        machine=machine,
    )


def compact_document_empty_space(
    state: Any,
    *,
    min_saving_mm: float = 8.0,
    gap_mm: float = 2.5,
    selected_region_ids: set[str] | None = None,
    machine: "MachineProfile | None" = None,
) -> "DocumentEditResult":
    """Transactionally compact vertical empty space on ``state`` as a single undoable edit."""
    from core.document.editor_session import (
        DocumentEditResult,
        _push_undo,
        _sync_state_after_edit,
        ensure_drawing_document,
    )

    doc = ensure_drawing_document(state)
    if doc is None or not doc.pages:
        return DocumentEditResult(ok=False, message="No active document loaded.")

    ok, changed, msg, new_doc, _moved, _removed = compute_compacted_document(
        doc,
        min_saving_mm=min_saving_mm,
        gap_mm=gap_mm,
        selected_region_ids=selected_region_ids,
    )
    if not ok or not changed or new_doc is None:
        return DocumentEditResult(ok=ok, message=msg, new_page_index=state.selected_page_index)

    _push_undo(state)
    state.drawing_document = new_doc
    state.document_text = "\f".join(p.text_content for p in new_doc.pages)
    new_idx = min(max(0, state.selected_page_index), len(new_doc.pages) - 1)
    return _sync_state_after_edit(
        state,
        new_doc,
        page_index=new_idx,
        kind="",
        element_id="",
        reason=msg,
        machine=machine,
    )
