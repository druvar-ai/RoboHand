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


def _stroke_line_bands(strokes: list[Any], merge_tol_mm: float = 1.5) -> list[tuple[float, float]]:
    """Merge stroke Y-intervals into sorted visual line bands ``[(y0, y1), ...]``."""
    import math

    intervals: list[tuple[float, float]] = []
    for st in strokes:
        pts = getattr(st, "points", None)
        if not pts:
            continue
        ys = [float(p.y) for p in pts if math.isfinite(float(p.y))]
        if not ys:
            continue
        intervals.append((min(ys), max(ys)))
    if not intervals:
        return []
    intervals.sort(key=lambda iv: iv[0])
    bands: list[tuple[float, float]] = [intervals[0]]
    for y0, y1 in intervals[1:]:
        py0, py1 = bands[-1]
        if y0 <= py1 + merge_tol_mm:
            bands[-1] = (py0, max(py1, y1))
        else:
            bands.append((y0, y1))
    return bands


@dataclass(frozen=True)
class PageEmptySpaceDiagnostics:
    """Explainable empty-space detection diagnostics for a single page."""

    page_number: int
    block_count: int
    line_group_count: int
    detected_gaps_mm: list[float]
    qualifying_gaps_mm: list[float]
    trailing_space_mm: float
    eligible: bool
    excluded_reason: str = ""


def _effective_unit_y_bands(unit: _MovableUnit) -> list[tuple[float, float]]:
    """Return actual occupied vertical bands for a unit, inspecting strokes when block is tall."""
    bb = unit.orig_bbox
    if unit.kind == "text" and bb.height >= 14.0:
        strokes = getattr(unit.obj, "strokes", None) or []
        if strokes:
            bands = _stroke_line_bands(strokes)
            if len(bands) >= 2:
                return bands
    return [(bb.y0, bb.y1)]


def analyze_empty_space_diagnostics(
    doc: DrawingDocument,
    *,
    min_internal_gap_mm: float = 14.0,
    min_trailing_space_mm: float = 20.0,
) -> list[PageEmptySpaceDiagnostics]:
    """Return per-page diagnostic summary explaining every detected gap and exclusion reason."""
    import math

    out: list[PageEmptySpaceDiagnostics] = []
    for pg in doc.pages:
        y_min = pg.margin_top_mm
        y_max = max(y_min + 1.0, pg.height_mm - pg.margin_bottom_mm)
        units = _collect_page_units(pg)
        has_reserved = bool(pg.reserved_regions)
        if not units:
            trailing = max(0.0, round(y_max - y_min, 1))
            reason = "Contains reserved regions." if has_reserved else ""
            out.append(
                PageEmptySpaceDiagnostics(
                    page_number=pg.page_index + 1,
                    block_count=0,
                    line_group_count=0,
                    detected_gaps_mm=[],
                    qualifying_gaps_mm=[],
                    trailing_space_mm=trailing,
                    eligible=not has_reserved,
                    excluded_reason=reason,
                )
            )
            continue

        all_bands: list[tuple[float, float]] = []
        for u in units:
            for y0, y1 in _effective_unit_y_bands(u):
                if math.isfinite(y0) and math.isfinite(y1):
                    all_bands.append((min(y0, y1), max(y0, y1)))
        all_bands.sort(key=lambda iv: iv[0])
        merged: list[tuple[float, float]] = []
        for y0, y1 in all_bands:
            if not merged or y0 > merged[-1][1] + 0.5:
                merged.append((y0, y1))
            else:
                merged[-1] = (merged[-1][0], max(merged[-1][1], y1))

        gaps: list[float] = []
        qual_gaps: list[float] = []
        for i in range(1, len(merged)):
            g = round(max(0.0, merged[i][0] - merged[i - 1][1]), 1)
            gaps.append(g)
            if g >= min_internal_gap_mm:
                qual_gaps.append(g)
        last_bottom = merged[-1][1] if merged else y_min
        trailing = max(0.0, round(y_max - last_bottom, 1))
        eligible = (not has_reserved) and (bool(qual_gaps) or trailing >= min_trailing_space_mm)
        reason = ""
        if has_reserved:
            reason = "Contains reserved regions."
        elif not eligible:
            reason = (
                f"No gap >= {min_internal_gap_mm:.0f} mm and trailing space {trailing:.1f} mm "
                f"< {min_trailing_space_mm:.0f} mm."
            )
        out.append(
            PageEmptySpaceDiagnostics(
                page_number=pg.page_index + 1,
                block_count=len(units),
                line_group_count=len(merged),
                detected_gaps_mm=gaps,
                qualifying_gaps_mm=qual_gaps,
                trailing_space_mm=trailing,
                eligible=eligible,
                excluded_reason=reason,
            )
        )
    return out


def detect_empty_space_regions(
    doc: DrawingDocument,
    *,
    min_internal_gap_mm: float = 14.0,
    min_trailing_space_mm: float = 20.0,
) -> list[EmptySpaceRegion]:
    """Read-only scan identifying empty pages, large internal gaps, and trailing blank space.

    Inspects actual handwriting stroke bands inside tall multi-line text blocks so
    visible blank gaps between lines are detected even when merged into one block.
    """
    import math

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

        # Build merged visual line bands using actual stroke bounds when available
        all_bands: list[tuple[float, float]] = []
        for u in units:
            for y0, y1 in _effective_unit_y_bands(u):
                if math.isfinite(y0) and math.isfinite(y1):
                    all_bands.append((min(y0, y1), max(y0, y1)))
        all_bands.sort(key=lambda iv: iv[0])
        merged: list[tuple[float, float]] = []
        for y0, y1 in all_bands:
            if not merged or y0 > merged[-1][1] + 0.5:
                merged.append((y0, y1))
            else:
                merged[-1] = (merged[-1][0], max(merged[-1][1], y1))

        if not merged:
            continue

        # Detect large internal vertical gaps (normal 7.5-10mm line spacing is untouched)
        gap_idx = 0
        for i in range(1, len(merged)):
            prev_bottom = merged[i - 1][1]
            cur_top = merged[i][0]
            gap = cur_top - prev_bottom
            if gap >= min_internal_gap_mm:
                gap_idx += 1
                gh = round(gap, 1)
                regions.append(
                    EmptySpaceRegion(
                        region_id=f"p{pg.page_index + 1}_gap_{gap_idx}",
                        page_index=pg.page_index,
                        kind="internal_gap",
                        bbox_mm=BBox(x0=x_min, y0=prev_bottom, x1=x_max, y1=cur_top),
                        height_mm=gh,
                        description=f"Page {pg.page_index + 1} — Large gap #{gap_idx} ({gh:.0f} mm)",
                        safe_to_remove=not has_reserved,
                    )
                )

        # Detect trailing unused vertical space at bottom of page
        last_bottom = merged[-1][1]
        trailing = y_max - last_bottom
        if trailing >= min_trailing_space_mm:
            th = round(trailing, 1)
            regions.append(
                EmptySpaceRegion(
                    region_id=f"p{pg.page_index + 1}_trailing",
                    page_index=pg.page_index,
                    kind="trailing_space",
                    bbox_mm=BBox(x0=x_min, y0=last_bottom, x1=x_max, y1=y_max),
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
        # Preserve pages containing reserved regions instead of blocking every other safe page.
        safe_pages_exist = any(not pg.reserved_regions for pg in doc.pages)
        if not safe_pages_exist:
            return (
                False,
                False,
                "Layout unchanged because safe compaction was not possible (all pages contain reserved regions).",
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
    only_internal_gaps: dict[int, set[str]] = {}
    if selected_region_ids is not None:
        all_regs = all_regions if all_regions is not None else detect_empty_space_regions(doc)
        chosen = [r for r in all_regs if r.region_id in selected_region_ids and r.safe_to_remove]
        if not chosen:
            return True, False, "No safe selected empty regions to remove.", None, 0, 0
        allowed_empty_pages = {r.page_index for r in chosen if r.kind == "empty_page"}
        has_trailing = any(r.kind == "trailing_space" for r in chosen)
        has_internal = any(r.kind == "internal_gap" for r in chosen)
        allow_reflow = has_trailing
        if has_internal and not has_trailing and not allowed_empty_pages:
            # User selected ONLY specific internal gap(s): compact strictly those gaps in-place
            # on their own pages without unnecessarily reflowing unrelated pages.
            for r in chosen:
                if r.kind == "internal_gap":
                    only_internal_gaps.setdefault(r.page_index, set()).add(r.region_id)
            new_pages_sel: list[DrawingPage] = []
            tot_moved_sel = 0
            tot_saved_sel = 0.0
            for pg in doc.pages:
                if pg.page_index in only_internal_gaps:
                    p_ok, p_chg, p_msg, p_new, p_moved = compute_compacted_page(
                        pg,
                        min_saving_mm=min_saving_mm,
                        gap_mm=gap_mm,
                        selected_region_ids=only_internal_gaps[pg.page_index],
                        page_regions=[r for r in all_regs if r.page_index == pg.page_index],
                    )
                    if not p_ok:
                        return False, False, p_msg, None, 0, 0
                    if p_chg and p_new is not None:
                        new_pages_sel.append(p_new)
                        tot_moved_sel += p_moved
                        tot_saved_sel += min_saving_mm
                    else:
                        new_pages_sel.append(pg.model_copy(deep=True))
                else:
                    new_pages_sel.append(pg.model_copy(deep=True))
            if tot_moved_sel == 0:
                return True, False, "No significant empty space found in selected gaps.", None, 0, 0
            new_doc_sel = DrawingDocument(pages=new_pages_sel)
            valid, reason = _validate_compacted_document(orig_units, new_doc_sel)
            if not valid:
                return (
                    False,
                    False,
                    f"Layout unchanged because safe compaction was not possible ({reason}).",
                    None,
                    0,
                    0,
                )
            return (
                True,
                True,
                f"Empty space removed successfully ({tot_moved_sel} unit(s) compacted across {len(only_internal_gaps)} page(s)).",
                new_doc_sel,
                tot_moved_sel,
                0,
            )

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


def _collapse_in_block_gaps(
    tb: Any,
    checked_gaps: list[tuple[float, float]],
    *,
    target_gap_mm: float = 2.5,
) -> tuple[Any, float]:
    """Translate lower stroke bands upward inside a tall DrawingTextBlock for checked internal gaps.

    Pure vertical translation per stroke; never rescales, deletes, or distorts strokes.
    Returns ``(updated_block_or_original, total_shift_saved_mm)``.
    """
    from core.diagram.diagram_models import compute_strokes_bbox

    strokes = getattr(tb, "strokes", None) or []
    if not strokes or not checked_gaps:
        return tb, 0.0

    # Sort checked gaps inside this block's vertical span from top to bottom
    bb = tb.bbox_mm
    inside = [
        (g0, g1)
        for g0, g1 in sorted(checked_gaps, key=lambda iv: iv[0])
        if g0 >= bb.y0 - 0.5 and g1 <= bb.y1 + 0.5 and (g1 - g0) > target_gap_mm + 0.5
    ]
    if not inside:
        return tb, 0.0

    new_strokes = []
    for st in strokes:
        pts = getattr(st, "points", None) or []
        if not pts:
            new_strokes.append(st)
            continue
        sy0 = min(p.y for p in pts)
        shift = 0.0
        for g0, g1 in inside:
            if sy0 >= g1 - 1.0:
                shift += (g1 - g0 - target_gap_mm)
        if shift > 0.05:
            new_pts = [p.model_copy(update={"y": p.y - shift}) for p in pts]
            new_strokes.append(st.model_copy(update={"points": new_pts}))
        else:
            new_strokes.append(st)

    total_saved = sum((g1 - g0 - target_gap_mm) for g0, g1 in inside)
    if total_saved < 0.5:
        return tb, 0.0
    updated = tb.model_copy(update={"strokes": new_strokes, "bbox_mm": compute_strokes_bbox(new_strokes)})
    return updated, total_saved


def compute_compacted_page(
    page: DrawingPage,
    *,
    min_saving_mm: float = 8.0,
    gap_mm: float = 2.5,
    selected_region_ids: set[str] | None = None,
    page_regions: list[EmptySpaceRegion] | None = None,
) -> tuple[bool, bool, str, DrawingPage | None, int]:
    """Compact unused vertical space strictly within ONE page without affecting any other page.

    When ``selected_region_ids`` is given, ONLY the checked internal gaps are collapsed;
    unchecked gaps keep their exact original vertical spacing.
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

    # Determine which internal gap intervals should actually be collapsed
    selected_gap_intervals: list[tuple[float, float]] | None = None
    if selected_region_ids is not None:
        regs = page_regions
        if regs is None:
            regs = [r for r in detect_empty_space_regions(DrawingDocument(pages=[page])) if r.page_index == page.page_index]
        chosen_gaps = [
            r for r in regs
            if r.region_id in selected_region_ids and r.safe_to_remove and r.kind == "internal_gap"
        ]
        selected_gap_intervals = [(r.bbox_mm.y0, r.bbox_mm.y1) for r in chosen_gaps]
        # If user selected only trailing_space on a single page (and no internal gaps),
        # only top leading space (if any) can move content upward without pulling from the next page.
        if not selected_gap_intervals:
            leading_mm = units[0].orig_bbox.y0 - page.margin_top_mm
            if leading_mm < min_saving_mm:
                return (
                    True,
                    False,
                    f"No removable internal gaps on Page {page.page_index + 1}. "
                    "Trailing space below content can be compacted using 'Remove Empty Space – Entire Document'.",
                    None,
                    0,
                )

    new_pg = _blank_page_like(page, page.page_index)
    y_min = new_pg.margin_top_mm
    y_max = new_pg.height_mm - new_pg.margin_bottom_mm
    x_min = new_pg.margin_left_mm
    x_max = new_pg.width_mm - new_pg.margin_right_mm
    cursor_y = y_min
    moved_count = 0
    total_y_saved_mm = 0.0
    prev_orig_bottom: float | None = None

    for i_u, unit in enumerate(units):
        unit_obj = unit.obj
        bb = unit.orig_bbox
        # If checked internal gaps fall INSIDE this tall DrawingTextBlock, collapse them directly
        if unit.kind == "text" and selected_gap_intervals:
            collapsed_obj, saved_in_blk = _collapse_in_block_gaps(
                unit_obj,
                selected_gap_intervals,
                target_gap_mm=gap_mm,
            )
            if saved_in_blk > 0.0:
                unit_obj = collapsed_obj
                bb = unit_obj.bbox_mm
                total_y_saved_mm += saved_in_blk
                moved_count += 1
        uh = max(0.5, bb.height)
        uw = max(0.5, bb.width)
        if i_u == 0:
            desired_y = y_min
        elif selected_gap_intervals is not None and prev_orig_bottom is not None:
            # Collapse only if this boundary overlaps a checked internal gap; else keep original spacing
            orig_gap = max(0.0, unit.orig_bbox.y0 - prev_orig_bottom)
            is_checked_gap = any(
                abs(prev_orig_bottom - g0) <= 1.0 and abs(unit.orig_bbox.y0 - g1) <= 1.0
                for g0, g1 in selected_gap_intervals
            )
            desired_y = cursor_y if is_checked_gap else (prev_placed_bottom + orig_gap)
        else:
            desired_y = cursor_y
        if desired_y + uh > y_max + 2.0 or uw > (x_max - x_min) + 2.0:
            return (
                False,
                False,
                f"Page {page.page_index + 1} unchanged because safe compaction would exceed printable bounds.",
                None,
                0,
            )
        target_x0 = max(x_min, min(max(x_min, x_max - uw), bb.x0))
        dx = target_x0 - bb.x0
        dy = desired_y - bb.y0
        translated = unit_obj.translated(dx, dy)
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
        prev_orig_bottom = bb.y1 if prev_orig_bottom is None else max(prev_orig_bottom, bb.y1)
        prev_placed_bottom = translated.bbox_mm.y1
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
