"""Semantic Word-style document editing operations with incremental handwriting regeneration."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import cv2
import numpy as np

from core.diagram.diagram_models import (
    BBox,
    DetectedDiagram,
    DiagramConnector,
    DiagramLabel,
    DiagramShape,
    DrawingDiagramBlock,
    DrawingDocument,
    DrawingImageBlock,
    DrawingPage,
    DrawingSeparatorBlock,
    DrawingTableBlock,
    DrawingTableCell,
    DrawingTextBlock,
    SemanticTextFormat,
    TextBlockKind,
    compute_strokes_bbox,
)
from core.diagram.diagram_vectorizer import DiagramVectorizer
from core.document.editor_session import (
    DocumentEditResult,
    _create_blank_page_from_config,
    _find_non_overlapping_slot,
    _page_printable_bounds,
    _push_undo,
    _sync_state_after_edit,
    delete_element,
    ensure_drawing_document,
)
from core.geometry.curves import clean_stroke
from core.geometry.strokes import Point2D, VectorStroke
from core.handwriting.profile import HandwritingProfile
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.handwriting.table_synthesizer import TableSynthesizer
from core.printer.machine_profile import MachineProfile

if TYPE_CHECKING:
    from app.project_manager import ActiveProjectState


@dataclass
class DocumentMatch:
    """Single Find/Replace match location inside the semantic document."""

    page_index: int
    kind: Literal["text", "table_cell", "diagram_label"]
    element_id: str
    sub_id: str  # "" for text, "r:c" for table_cell, label.id for diagram_label
    start: int
    end: int
    matched_text: str
    context: str


def _active_profile_and_cfg(state: "ActiveProjectState") -> tuple[HandwritingProfile, SynthesisConfig]:
    profile = state.active_profile or HandwritingProfile(name="Default Parametric Style")
    cfg = SynthesisConfig.from_page_config(state.page_config, base=state.synthesis_config)
    return profile, cfg


def _usable_block_width(pg: DrawingPage, ox: float) -> float:
    x_min, _, x_max, _ = _page_printable_bounds(pg)
    cols = max(1, getattr(pg, "columns", 1))
    col_gap = 6.0 if cols > 1 else 0.0
    total_w = max(20.0, x_max - x_min)
    if cols == 1:
        return max(18.0, x_max - ox)
    col_w = max(18.0, (total_w - col_gap * (cols - 1)) / cols)
    return col_w


# ---------------------------------------------------------------------------
# PART 3, 4 & 5: Incremental Text Editing, Formatting, Split, Merge, Insert
# ---------------------------------------------------------------------------


def edit_text_block_with_format(
    state: "ActiveProjectState",
    page_index: int,
    block_id: str,
    new_text: str,
    *,
    formatting: SemanticTextFormat | None = None,
    block_kind: TextBlockKind | None = None,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Edit ONE text block's semantic text/formatting and regenerate ONLY that block's handwriting."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to edit.")
    pg = doc.pages[page_index]
    idx = next((i for i, tb in enumerate(pg.text_blocks) if tb.id == block_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Text block '{block_id}' not found.")

    clean_text = new_text.strip("\r\n")
    if not clean_text.strip():
        return delete_element(state, page_index, "text", block_id, machine=machine)

    orig_tb = pg.text_blocks[idx]
    if clean_text == orig_tb.text and formatting is None and block_kind is None:
        return DocumentEditResult(
            ok=True,
            message="No text changes to apply.",
            new_page_index=page_index,
        )

    target_kind: TextBlockKind = block_kind or orig_tb.block_kind
    target_fmt = (formatting or orig_tb.formatting).model_copy(
        update={"style_profile_id": state.active_profile_id}
    )

    synth = synthesizer or HandwritingSynthesizer()
    profile, cfg = _active_profile_and_cfg(state)
    ox = (
        orig_tb.anchor_x_mm
        if orig_tb.anchor_x_mm is not None
        else max(pg.margin_left_mm, orig_tb.bbox_mm.x0)
    )
    if orig_tb.anchor_y_mm is not None:
        oy = orig_tb.anchor_y_mm
    elif cfg.paper_type == "ruled" and pg.ruled_baselines_mm:
        approx_base = orig_tb.bbox_mm.y0 + cfg.writing_size_mm * 0.65
        target_ry = min(pg.ruled_baselines_mm, key=lambda ry: abs(ry - approx_base))
        oy = max(pg.margin_top_mm, target_ry - cfg.writing_size_mm * 0.65)
    else:
        oy = max(pg.margin_top_mm, orig_tb.bbox_mm.y0 - cfg.writing_size_mm * 0.25)
    avail_w = _usable_block_width(pg, ox)

    try:
        strokes, bbox, _meta = synth.synthesize_semantic_block(
            clean_text,
            origin_x_mm=ox,
            origin_y_mm=oy,
            max_width_mm=avail_w,
            block_kind=target_kind,
            formatting=target_fmt,
            profile=profile,
            config=cfg,
            ruled_baselines_mm=pg.ruled_baselines_mm if pg.paper_type == "ruled" else None,
        )
    except Exception as exc:
        return DocumentEditResult(
            ok=False,
            message=f"Handwriting regeneration failed; original content preserved: {exc}",
        )

    _push_undo(state)
    updated_tb = orig_tb.model_copy(
        update={
            "text": clean_text,
            "block_kind": target_kind,
            "formatting": target_fmt,
            "anchor_x_mm": ox,
            "anchor_y_mm": oy,
            "strokes": strokes,
            "bbox_mm": bbox,
        }
    )
    pg.text_blocks[idx] = updated_tb
    pg.sync_flat_strokes()

    # Reflow forward automatically if edited block now exceeds bottom printable margin
    _, _, _, y_max = _page_printable_bounds(pg)
    if updated_tb.bbox_mm.y1 > y_max + 0.5:
        _reflow_pages_in_place(state, doc, start_page_index=page_index)

    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="text",
        element_id=block_id,
        reason=f"Updated text block '{block_id}'.",
        machine=machine,
    )


def apply_block_formatting(
    state: "ActiveProjectState",
    page_index: int,
    block_id: str,
    *,
    format_updates: dict[str, Any] | None = None,
    block_kind: TextBlockKind | None = None,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Apply rich Word formatting or paragraph/heading type to the selected text block."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page to format.")
    pg = doc.pages[page_index]
    tb = next((t for t in pg.text_blocks if t.id == block_id), None)
    if tb is None:
        return DocumentEditResult(ok=False, message=f"Text block '{block_id}' not found.")
    new_fmt = tb.formatting.model_copy(update=dict(format_updates or {}))
    return edit_text_block_with_format(
        state,
        page_index,
        block_id,
        tb.text,
        formatting=new_fmt,
        block_kind=block_kind or tb.block_kind,
        synthesizer=synthesizer,
        machine=machine,
    )


def split_text_block(
    state: "ActiveProjectState",
    page_index: int,
    block_id: str,
    cursor_offset: int,
    *,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Split a paragraph/list block at cursor_offset into two independent semantic blocks."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx = next((i for i, tb in enumerate(pg.text_blocks) if tb.id == block_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Text block '{block_id}' not found.")

    orig = pg.text_blocks[idx]
    pos = max(1, min(len(orig.text) - 1, int(cursor_offset)))
    left_txt = orig.text[:pos].strip()
    right_txt = orig.text[pos:].strip()
    if not left_txt or not right_txt:
        return DocumentEditResult(ok=False, message="Place cursor inside non-empty text to split paragraph.")

    synth = synthesizer or HandwritingSynthesizer()
    profile, cfg = _active_profile_and_cfg(state)
    ox = max(pg.margin_left_mm, orig.bbox_mm.x0)
    oy = max(pg.margin_top_mm, orig.bbox_mm.y0)
    avail_w = _usable_block_width(pg, ox)
    rules = pg.ruled_baselines_mm if pg.paper_type == "ruled" else None

    try:
        s_left, b_left, _ = synth.synthesize_semantic_block(
            left_txt,
            origin_x_mm=ox,
            origin_y_mm=oy,
            max_width_mm=avail_w,
            block_kind=orig.block_kind,
            formatting=orig.formatting,
            profile=profile,
            config=cfg,
            ruled_baselines_mm=rules,
        )
        para_gap = orig.formatting.paragraph_spacing_mm if orig.formatting.paragraph_spacing_mm is not None else cfg.paragraph_spacing_mm
        ry2 = b_left.y1 + max(3.5, para_gap)
        s_right, b_right, _ = synth.synthesize_semantic_block(
            right_txt,
            origin_x_mm=ox,
            origin_y_mm=ry2,
            max_width_mm=avail_w,
            block_kind=orig.block_kind,
            formatting=orig.formatting,
            profile=profile,
            config=cfg,
            ruled_baselines_mm=rules,
        )
    except Exception as exc:
        return DocumentEditResult(ok=False, message=f"Failed to split paragraph: {exc}")

    _push_undo(state)
    tb_left = orig.model_copy(
        update={
            "text": left_txt,
            "anchor_x_mm": ox,
            "anchor_y_mm": oy,
            "strokes": s_left,
            "bbox_mm": b_left,
        }
    )
    new_id = f"tb_{uuid.uuid4().hex[:10]}"
    tb_right = DrawingTextBlock(
        id=new_id,
        block_kind=orig.block_kind,
        text=right_txt,
        bbox_mm=b_right,
        anchor_x_mm=ox,
        anchor_y_mm=ry2,
        strokes=s_right,
        formatting=orig.formatting.model_copy(),
        column_index=orig.column_index,
    )
    pg.text_blocks = [*pg.text_blocks[:idx], tb_left, tb_right, *pg.text_blocks[idx + 1 :]]
    pg.sync_flat_strokes()
    _, _, _, y_max = _page_printable_bounds(pg)
    if tb_right.bbox_mm.y1 > y_max + 0.5:
        _reflow_pages_in_place(state, doc, start_page_index=page_index)

    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="text",
        element_id=new_id,
        reason=f"Split text block '{block_id}' into '{orig.id}' and '{new_id}'.",
        machine=machine,
    )


def merge_text_blocks(
    state: "ActiveProjectState",
    page_index: int,
    first_block_id: str,
    second_block_id: str,
    *,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Merge two text blocks on the same page into one continuous handwriting block."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx_a = next((i for i, t in enumerate(pg.text_blocks) if t.id == first_block_id), -1)
    idx_b = next((i for i, t in enumerate(pg.text_blocks) if t.id == second_block_id), -1)
    if idx_a < 0 or idx_b < 0 or idx_a == idx_b:
        return DocumentEditResult(ok=False, message="Select two distinct text blocks to merge.")

    lo, hi = min(idx_a, idx_b), max(idx_a, idx_b)
    tb_a, tb_b = pg.text_blocks[lo], pg.text_blocks[hi]
    merged_text = f"{tb_a.text.rstrip()} {tb_b.text.lstrip()}".strip()

    synth = synthesizer or HandwritingSynthesizer()
    profile, cfg = _active_profile_and_cfg(state)
    ox = max(pg.margin_left_mm, tb_a.bbox_mm.x0)
    oy = max(pg.margin_top_mm, tb_a.bbox_mm.y0)
    avail_w = _usable_block_width(pg, ox)
    rules = pg.ruled_baselines_mm if pg.paper_type == "ruled" else None

    try:
        strokes, bbox, _ = synth.synthesize_semantic_block(
            merged_text,
            origin_x_mm=ox,
            origin_y_mm=oy,
            max_width_mm=avail_w,
            block_kind=tb_a.block_kind,
            formatting=tb_a.formatting,
            profile=profile,
            config=cfg,
            ruled_baselines_mm=rules,
        )
    except Exception as exc:
        return DocumentEditResult(ok=False, message=f"Merge synthesis failed; original blocks preserved: {exc}")

    _push_undo(state)
    merged_tb = tb_a.model_copy(
        update={
            "text": merged_text,
            "anchor_x_mm": ox,
            "anchor_y_mm": oy,
            "strokes": strokes,
            "bbox_mm": bbox,
        }
    )
    pg.text_blocks[lo] = merged_tb
    pg.text_blocks.pop(hi)
    pg.sync_flat_strokes()

    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="text",
        element_id=merged_tb.id,
        reason=f"Merged text block '{tb_b.id}' into '{merged_tb.id}'.",
        machine=machine,
    )


def insert_new_text_block(
    state: "ActiveProjectState",
    page_index: int,
    text: str,
    *,
    block_kind: TextBlockKind = "paragraph",
    formatting: SemanticTextFormat | None = None,
    origin_x_mm: float | None = None,
    origin_y_mm: float | None = None,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Insert a new handwritten paragraph, heading, or list item using the active HandwritingProfile."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document loaded.")
    if not text.strip():
        return DocumentEditResult(ok=False, message="Cannot insert empty text block.")

    pg = doc.pages[page_index]
    x_min, y_min, x_max, _ = _page_printable_bounds(pg)
    ox = origin_x_mm if origin_x_mm is not None else x_min
    fmt = (formatting or SemanticTextFormat()).model_copy(
        update={
            "style_profile_id": state.active_profile_id,
            "heading_level": 1 if block_kind == "heading" else (2 if block_kind == "subheading" else 0),
        }
    )

    synth = synthesizer or HandwritingSynthesizer()
    profile, cfg = _active_profile_and_cfg(state)
    avail_w = _usable_block_width(pg, ox)
    rules = pg.ruled_baselines_mm if pg.paper_type == "ruled" else None

    try:
        temp_strokes, temp_box, _ = synth.synthesize_semantic_block(
            text.strip(),
            origin_x_mm=ox,
            origin_y_mm=y_min,
            max_width_mm=avail_w,
            block_kind=block_kind,
            formatting=fmt,
            profile=profile,
            config=cfg,
            ruled_baselines_mm=rules,
        )
    except Exception as exc:
        return DocumentEditResult(ok=False, message=f"Handwriting synthesis failed: {exc}")

    slot = _find_non_overlapping_slot(
        pg,
        temp_box.width,
        temp_box.height,
        ox,
        origin_y_mm,
        align_to_ruled=True,
        allow_minor_margin_overhang=True,
    )
    target_page_idx = page_index
    _push_undo(state)
    if slot is None:
        new_pg = _create_blank_page_from_config(state, doc)
        doc.pages.append(new_pg)
        pg = new_pg
        target_page_idx = len(doc.pages) - 1
        place_x, place_y = pg.margin_left_mm, pg.margin_top_mm
    else:
        place_x, place_y = slot

    new_id = f"tb_{uuid.uuid4().hex[:10]}"
    block = DrawingTextBlock(
        id=new_id,
        block_kind=block_kind,
        text=text.strip(),
        bbox_mm=temp_box,
        anchor_x_mm=ox,
        anchor_y_mm=y_min,
        strokes=temp_strokes,
        formatting=fmt,
    ).translated(place_x - temp_box.x0, place_y - temp_box.y0)

    pg.text_blocks.append(block)
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=target_page_idx,
        kind="text",
        element_id=new_id,
        reason=f"Inserted {block_kind} '{new_id}' on Page {target_page_idx + 1}.",
        machine=machine,
    )


def insert_horizontal_separator(
    state: "ActiveProjectState",
    page_index: int,
    *,
    y_mm: float | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Insert a horizontal pen-drawn separator rule on the active page."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    x_min, y_min, x_max, y_max = _page_printable_bounds(pg)
    w = max(20.0, x_max - x_min)
    slot = _find_non_overlapping_slot(pg, w, 3.0, x_min, y_mm)
    py = slot[1] + 1.5 if slot is not None else min(y_max - 4.0, y_min + 10.0)

    _push_undo(state)
    sep_id = f"sep_{uuid.uuid4().hex[:8]}"
    sep = DrawingSeparatorBlock(
        id=sep_id,
        bbox_mm=BBox(x0=x_min, y0=py - 0.8, x1=x_max, y1=py + 0.8),
        thickness_mm=0.6,
        stroke=VectorStroke(
            points=[Point2D(x=x_min, y=py), Point2D(x=x_max, y=py)],
            is_pen_down=True,
            is_inferred=True,
            is_diagram=True,
            source="diagram",
        ),
    )
    pg.separator_blocks.append(sep)
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="separator",
        element_id=sep_id,
        reason=f"Inserted horizontal separator '{sep_id}'.",
        machine=machine,
    )


# ---------------------------------------------------------------------------
# PART 6: Cell-Level & Structural Table Editing
# ---------------------------------------------------------------------------


def edit_single_table_cell(
    state: "ActiveProjectState",
    page_index: int,
    table_id: str,
    row: int,
    col: int,
    new_text: str,
    *,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Edit ONE cell in a structured table and regenerate ONLY that cell's handwriting strokes."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx = next((i for i, t in enumerate(pg.table_blocks) if t.table_id == table_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Table '{table_id}' not found.")

    _push_undo(state)
    synth = TableSynthesizer(synthesizer or HandwritingSynthesizer())
    profile, cfg = _active_profile_and_cfg(state)
    updated_tbl = synth.rebuild_single_cell_handwriting(
        pg.table_blocks[idx],
        row=row,
        col=col,
        new_text=new_text,
        profile=profile,
        config=cfg,
    )
    pg.table_blocks[idx] = updated_tbl
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="table",
        element_id=table_id,
        reason=f"Edited cell ({row + 1}, {col + 1}) in table '{table_id}'.",
        machine=machine,
    )


def merge_table_cell_range(
    state: "ActiveProjectState",
    page_index: int,
    table_id: str,
    r0: int,
    c0: int,
    r1: int,
    c1: int,
    *,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Merge a rectangular range of cells inside a structured table."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx = next((i for i, t in enumerate(pg.table_blocks) if t.table_id == table_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Table '{table_id}' not found.")

    _push_undo(state)
    synth = TableSynthesizer(synthesizer or HandwritingSynthesizer())
    profile, cfg = _active_profile_and_cfg(state)
    pg.table_blocks[idx] = synth.merge_cells(
        pg.table_blocks[idx],
        r0=r0,
        c0=c0,
        r1=r1,
        c1=c1,
        profile=profile,
        config=cfg,
    )
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="table",
        element_id=table_id,
        reason=f"Merged cells in table '{table_id}'.",
        machine=machine,
    )


def split_table_merged_cell(
    state: "ActiveProjectState",
    page_index: int,
    table_id: str,
    row: int,
    col: int,
    *,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Split a merged cell at (row, col) back into individual 1x1 cells."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx = next((i for i, t in enumerate(pg.table_blocks) if t.table_id == table_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Table '{table_id}' not found.")

    _push_undo(state)
    synth = TableSynthesizer(synthesizer or HandwritingSynthesizer())
    profile, cfg = _active_profile_and_cfg(state)
    pg.table_blocks[idx] = synth.split_cell(
        pg.table_blocks[idx],
        row=row,
        col=col,
        profile=profile,
        config=cfg,
    )
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="table",
        element_id=table_id,
        reason=f"Split cell ({row + 1}, {col + 1}) in table '{table_id}'.",
        machine=machine,
    )


def modify_table_rows_cols(
    state: "ActiveProjectState",
    page_index: int,
    table_id: str,
    action: Literal["add_row", "del_row", "add_col", "del_col"],
    *,
    target_index: int = -1,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Add or remove a row or column cleanly in a structured DrawingTableBlock."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx = next((i for i, t in enumerate(pg.table_blocks) if t.table_id == table_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Table '{table_id}' not found.")

    tbl = pg.table_blocks[idx]
    ox, oy = tbl.bbox_mm.x0, tbl.bbox_mm.y0
    rows_count, cols_count = tbl.rows_count, tbl.cols_count
    row_hs = list(tbl.row_heights_mm)
    col_ws = list(tbl.col_widths_mm)
    cells = [c.model_copy(deep=True) for c in tbl.cells]

    if action == "add_row":
        new_r = rows_count
        rows_count += 1
        row_hs.append(round(sum(row_hs) / max(1, len(row_hs)), 2))
        for c in range(cols_count):
            cells.append(
                DrawingTableCell(
                    row=new_r,
                    col=c,
                    bbox_mm=BBox(x0=ox, y0=oy, x1=ox + col_ws[c], y1=oy + row_hs[-1]),
                    text="",
                    padding_mm=tbl.cell_padding_mm,
                )
            )
    elif action == "del_row":
        if rows_count <= 1:
            return DocumentEditResult(ok=False, message="Table must keep at least 1 row.")
        rm_r = rows_count - 1 if target_index < 0 else min(rows_count - 1, target_index)
        rows_count -= 1
        row_hs.pop(rm_r)
        kept: list[DrawingTableCell] = []
        for c in cells:
            if c.row == rm_r:
                continue
            if c.row > rm_r:
                c.row -= 1
            elif c.row + c.row_span > rm_r and c.row_span > 1:
                c.row_span -= 1
            kept.append(c)
        cells = kept
    elif action == "add_col":
        new_c = cols_count
        cols_count += 1
        col_ws.append(round(sum(col_ws) / max(1, len(col_ws)), 2))
        for r in range(rows_count):
            cells.append(
                DrawingTableCell(
                    row=r,
                    col=new_c,
                    bbox_mm=BBox(x0=ox, y0=oy, x1=ox + col_ws[-1], y1=oy + row_hs[r]),
                    text="",
                    is_header=(r == 0),
                    padding_mm=tbl.cell_padding_mm,
                )
            )
    elif action == "del_col":
        if cols_count <= 1:
            return DocumentEditResult(ok=False, message="Table must keep at least 1 column.")
        rm_c = cols_count - 1 if target_index < 0 else min(cols_count - 1, target_index)
        cols_count -= 1
        col_ws.pop(rm_c)
        kept_c: list[DrawingTableCell] = []
        for c in cells:
            if c.col == rm_c:
                continue
            if c.col > rm_c:
                c.col -= 1
            elif c.col + c.col_span > rm_c and c.col_span > 1:
                c.col_span -= 1
            kept_c.append(c)
        cells = kept_c

    _push_undo(state)
    updated_tbl = tbl.model_copy(
        update={
            "rows_count": rows_count,
            "cols_count": cols_count,
            "row_heights_mm": row_hs,
            "col_widths_mm": col_ws,
            "cells": cells,
        }
    )
    synth = TableSynthesizer(synthesizer or HandwritingSynthesizer())
    profile, cfg = _active_profile_and_cfg(state)
    pg.table_blocks[idx] = synth.rebuild_table_geometry_and_strokes(
        updated_tbl,
        profile=profile,
        config=cfg,
    )
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="table",
        element_id=table_id,
        reason=f"Updated table '{table_id}' dimensions ({rows_count}×{cols_count}).",
        machine=machine,
    )


def insert_blank_table(
    state: "ActiveProjectState",
    page_index: int,
    *,
    rows: int = 3,
    cols: int = 3,
    synthesizer: HandwritingSynthesizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Insert a brand-new editable structured table with handwritten placeholder-free header cells."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document loaded.")
    pg = doc.pages[page_index]
    x_min, y_min, x_max, _ = _page_printable_bounds(pg)
    usable_w = max(45.0, x_max - x_min)
    r_cnt = max(1, min(20, rows))
    c_cnt = max(1, min(10, cols))
    cw = round(min(usable_w * 0.9, max(45.0, usable_w)) / c_cnt, 2)
    col_ws = [cw] * c_cnt
    row_hs = [10.0] * r_cnt
    est_w = sum(col_ws)
    est_h = sum(row_hs)
    slot = _find_non_overlapping_slot(pg, est_w, est_h, x_min, None)
    dest_idx = page_index
    _push_undo(state)
    if slot is None:
        pg = _create_blank_page_from_config(state, doc)
        doc.pages.append(pg)
        dest_idx = len(doc.pages) - 1
        px, py = pg.margin_left_mm, pg.margin_top_mm
    else:
        px, py = slot

    tbl_id = f"tbl_{uuid.uuid4().hex[:8]}"
    cells: list[DrawingTableCell] = []
    for r in range(r_cnt):
        for c in range(c_cnt):
            txt = f"Col {c + 1}" if r == 0 else ""
            cells.append(
                DrawingTableCell(
                    row=r,
                    col=c,
                    bbox_mm=BBox(
                        x0=px + c * cw,
                        y0=py + r * 10.0,
                        x1=px + (c + 1) * cw,
                        y1=py + (r + 1) * 10.0,
                    ),
                    text=txt,
                    is_header=(r == 0),
                    padding_mm=1.6,
                )
            )
    raw_tbl = DrawingTableBlock(
        table_id=tbl_id,
        title="New Table",
        bbox_mm=BBox(x0=px, y0=py, x1=px + est_w, y1=py + est_h),
        rows_count=r_cnt,
        cols_count=c_cnt,
        col_widths_mm=col_ws,
        row_heights_mm=row_hs,
        cells=cells,
    )
    synth = TableSynthesizer(synthesizer or HandwritingSynthesizer())
    profile, cfg = _active_profile_and_cfg(state)
    pg.table_blocks.append(
        synth.rebuild_table_geometry_and_strokes(raw_tbl, profile=profile, config=cfg)
    )
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=dest_idx,
        kind="table",
        element_id=tbl_id,
        reason=f"Inserted {r_cnt}×{c_cnt} table '{tbl_id}' on Page {dest_idx + 1}.",
        machine=machine,
    )


# ---------------------------------------------------------------------------
# PART 7: Component-Level Editable Diagrams inside Full Document Editor
# ---------------------------------------------------------------------------


def ensure_detected_diagram_for_block(
    state: "ActiveProjectState",
    block: DrawingDiagramBlock,
    pg: DrawingPage,
) -> DetectedDiagram:
    """Return existing semantic DetectedDiagram for block or reconstruct a clean editable wrapper."""
    det = next((d for d in state.detected_diagrams if d.id == block.diagram_id), None)
    if det is not None:
        return det
    pt_scale = 72.0 / 25.4
    det = DetectedDiagram(
        id=block.diagram_id,
        page_number=pg.page_index + 1,
        page_bbox_pt=BBox(
            x0=block.bbox_mm.x0 * pt_scale,
            y0=block.bbox_mm.y0 * pt_scale,
            x1=block.bbox_mm.x1 * pt_scale,
            y1=block.bbox_mm.y1 * pt_scale,
        ),
        page_width_pt=pg.width_mm * pt_scale,
        page_height_pt=pg.height_mm * pt_scale,
        source_kind="manual_region",
        diagram_type=block.diagram_type,
        shapes=[
            DiagramShape(
                id=f"shp_{uuid.uuid4().hex[:6]}",
                kind="rectangle",
                bbox=BBox(x0=0.05, y0=0.05, x1=0.95, y1=0.95),
            )
        ],
    )
    state.detected_diagrams.append(det)
    return det


def _revectorize_block_from_semantic(
    state: "ActiveProjectState",
    pg: DrawingPage,
    block_idx: int,
    det: DetectedDiagram,
    *,
    vectorizer: DiagramVectorizer | None = None,
) -> DrawingDiagramBlock:
    old = pg.diagram_blocks[block_idx]
    vec = vectorizer or DiagramVectorizer()
    profile, cfg = _active_profile_and_cfg(state)
    new_blk = vec.vectorize_diagram(
        det,
        origin_x_mm=old.bbox_mm.x0,
        origin_y_mm=old.bbox_mm.y0,
        target_width_mm=max(15.0, old.bbox_mm.width),
        target_height_mm=max(12.0, old.bbox_mm.height),
        profile=profile,
        seed=cfg.seed,
    )
    return new_blk.model_copy(
        update={
            "library_asset_id": old.library_asset_id,
            "rotation_deg": old.rotation_deg,
            "stroke_thickness_mm": old.stroke_thickness_mm,
        }
    )


def edit_diagram_label_inline(
    state: "ActiveProjectState",
    page_index: int,
    diagram_id: str,
    label_id: str,
    new_text: str,
    *,
    vectorizer: DiagramVectorizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Update a semantic diagram label text and regenerate handwriting strokes preserving geometry."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    b_idx = next((i for i, d in enumerate(pg.diagram_blocks) if d.diagram_id == diagram_id), -1)
    if b_idx < 0:
        return DocumentEditResult(ok=False, message=f"Diagram '{diagram_id}' not found.")

    det = ensure_detected_diagram_for_block(state, pg.diagram_blocks[b_idx], pg)
    lbl = next((l for l in det.labels if l.id == label_id and not l.deleted), None)
    if lbl is None:
        return DocumentEditResult(ok=False, message=f"Label '{label_id}' not found in diagram.")

    _push_undo(state)
    lbl.text = new_text.strip()
    lbl.source = "manual"
    pg.diagram_blocks[b_idx] = _revectorize_block_from_semantic(state, pg, b_idx, det, vectorizer=vectorizer)
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="diagram",
        element_id=diagram_id,
        reason=f"Updated label '{label_id}' on diagram '{diagram_id}'.",
        machine=machine,
    )


def add_diagram_component(
    state: "ActiveProjectState",
    page_index: int,
    diagram_id: str,
    *,
    comp_type: Literal["shape", "connector", "label"],
    kind: str = "rectangle",
    text: str = "",
    bbox_norm: BBox | None = None,
    points_norm: list[Point2D] | None = None,
    stroke_width_mm: float = 0.5,
    vectorizer: DiagramVectorizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Add a shape, connector/arrow, or semantic label to an existing diagram block."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    b_idx = next((i for i, d in enumerate(pg.diagram_blocks) if d.diagram_id == diagram_id), -1)
    if b_idx < 0:
        return DocumentEditResult(ok=False, message=f"Diagram '{diagram_id}' not found.")

    det = ensure_detected_diagram_for_block(state, pg.diagram_blocks[b_idx], pg)
    _push_undo(state)
    if comp_type == "shape":
        shp_id = f"shp_{uuid.uuid4().hex[:6]}"
        det.shapes.append(
            DiagramShape(
                id=shp_id,
                kind=kind,  # type: ignore[arg-type]
                bbox=bbox_norm or BBox(x0=0.35, y0=0.35, x1=0.65, y1=0.65),
                stroke_width_mm=stroke_width_mm,
            )
        )
    elif comp_type == "connector":
        conn_id = f"conn_{uuid.uuid4().hex[:6]}"
        det.connectors.append(
            DiagramConnector(
                id=conn_id,
                kind=kind if kind in {"line", "arrow", "double_arrow"} else "arrow",  # type: ignore[arg-type]
                points=points_norm or [Point2D(x=0.25, y=0.5), Point2D(x=0.75, y=0.5)],
                has_end_arrow=(kind in {"arrow", "double_arrow"}),
                has_start_arrow=(kind == "double_arrow"),
                stroke_width_mm=stroke_width_mm,
            )
        )
    elif comp_type == "label":
        lbl_id = f"lbl_{uuid.uuid4().hex[:6]}"
        det.labels.append(
            DiagramLabel(
                id=lbl_id,
                text=(text.strip() or "New Label"),
                bbox=bbox_norm or BBox(x0=0.35, y0=0.45, x1=0.65, y1=0.58),
                source="manual",
            )
        )

    pg.diagram_blocks[b_idx] = _revectorize_block_from_semantic(state, pg, b_idx, det, vectorizer=vectorizer)
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="diagram",
        element_id=diagram_id,
        reason=f"Added {comp_type} component to diagram '{diagram_id}'.",
        machine=machine,
    )


def update_or_delete_diagram_component(
    state: "ActiveProjectState",
    page_index: int,
    diagram_id: str,
    *,
    comp_kind: Literal["shape", "connector", "label"],
    comp_id: str,
    dx_norm: float = 0.0,
    dy_norm: float = 0.0,
    bbox_norm: BBox | None = None,
    stroke_width_mm: float | None = None,
    delete: bool = False,
    vectorizer: DiagramVectorizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move, resize, restyle, or delete a shape/connector/label inside a diagram cleanly."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    b_idx = next((i for i, d in enumerate(pg.diagram_blocks) if d.diagram_id == diagram_id), -1)
    if b_idx < 0:
        return DocumentEditResult(ok=False, message=f"Diagram '{diagram_id}' not found.")

    det = ensure_detected_diagram_for_block(state, pg.diagram_blocks[b_idx], pg)
    target = None
    if comp_kind == "shape":
        target = next((s for s in det.shapes if s.id == comp_id), None)
    elif comp_kind == "connector":
        target = next((c for c in det.connectors if c.id == comp_id), None)
    elif comp_kind == "label":
        target = next((l for l in det.labels if l.id == comp_id), None)
    if target is None:
        return DocumentEditResult(ok=False, message=f"Component '{comp_id}' not found.")

    _push_undo(state)
    if delete:
        target.deleted = True
    else:
        if stroke_width_mm is not None and hasattr(target, "stroke_width_mm"):
            target.stroke_width_mm = max(0.15, min(4.0, float(stroke_width_mm)))
        if isinstance(target, (DiagramShape, DiagramLabel)):
            if bbox_norm is not None:
                target.bbox = bbox_norm
            elif abs(dx_norm) > 1e-6 or abs(dy_norm) > 1e-6:
                target.bbox = BBox(
                    x0=max(0.0, min(0.95, target.bbox.x0 + dx_norm)),
                    y0=max(0.0, min(0.95, target.bbox.y0 + dy_norm)),
                    x1=max(0.05, min(1.0, target.bbox.x1 + dx_norm)),
                    y1=max(0.05, min(1.0, target.bbox.y1 + dy_norm)),
                )
        elif isinstance(target, DiagramConnector) and (abs(dx_norm) > 1e-6 or abs(dy_norm) > 1e-6):
            target.points = [
                Point2D(
                    x=max(0.0, min(1.0, p.x + dx_norm)),
                    y=max(0.0, min(1.0, p.y + dy_norm)),
                )
                for p in target.points
            ]

    pg.diagram_blocks[b_idx] = _revectorize_block_from_semantic(state, pg, b_idx, det, vectorizer=vectorizer)
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="diagram",
        element_id=diagram_id,
        reason=f"{'Deleted' if delete else 'Updated'} {comp_kind} '{comp_id}' in diagram '{diagram_id}'.",
        machine=machine,
    )


def group_diagram_components(
    state: "ActiveProjectState",
    page_index: int,
    diagram_id: str,
    component_ids: list[str],
    *,
    ungroup: bool = False,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Group or ungroup components inside a diagram using shared semantic group_id."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    b_idx = next((i for i, d in enumerate(pg.diagram_blocks) if d.diagram_id == diagram_id), -1)
    if b_idx < 0:
        return DocumentEditResult(ok=False, message=f"Diagram '{diagram_id}' not found.")

    det = ensure_detected_diagram_for_block(state, pg.diagram_blocks[b_idx], pg)
    id_set = set(component_ids)
    _push_undo(state)
    gid = None if ungroup else f"grp_{uuid.uuid4().hex[:6]}"
    changed = 0
    for item in [*det.shapes, *det.connectors, *det.labels]:
        if item.id in id_set:
            item.group_id = gid
            changed += 1
    if not changed:
        return DocumentEditResult(ok=False, message="No matching components to group/ungroup.")

    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="diagram",
        element_id=diagram_id,
        reason=f"{'Ungrouped' if ungroup else f'Grouped as {gid}'} ({changed} component(s)).",
        machine=machine,
    )


def rotate_diagram_block(
    state: "ActiveProjectState",
    page_index: int,
    diagram_id: str,
    rotation_deg: float,
    *,
    vectorizer: DiagramVectorizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Rotate a complete semantic diagram block cleanly and re-vectorize all shapes/arrows/labels."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    b_idx = next((i for i, d in enumerate(pg.diagram_blocks) if d.diagram_id == diagram_id), -1)
    if b_idx < 0:
        return DocumentEditResult(ok=False, message=f"Diagram '{diagram_id}' not found.")

    det = ensure_detected_diagram_for_block(state, pg.diagram_blocks[b_idx], pg)
    _push_undo(state)
    det.rotation_deg = float(rotation_deg)
    blk = pg.diagram_blocks[b_idx].model_copy(update={"rotation_deg": float(rotation_deg)})
    pg.diagram_blocks[b_idx] = blk
    pg.diagram_blocks[b_idx] = _revectorize_block_from_semantic(state, pg, b_idx, det, vectorizer=vectorizer)
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="diagram",
        element_id=diagram_id,
        reason=f"Rotated diagram '{diagram_id}' to {rotation_deg:.0f}°.",
        machine=machine,
    )


def insert_starter_diagram(
    state: "ActiveProjectState",
    page_index: int,
    *,
    title: str = "Input",
    vectorizer: DiagramVectorizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Insert a new editable box-and-arrow diagram directly onto the page."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document loaded.")
    pg = doc.pages[page_index]
    diag_w, diag_h = 85.0, 36.0
    slot = _find_non_overlapping_slot(pg, diag_w, diag_h, None, None)
    dest_idx = page_index
    _push_undo(state)
    if slot is None:
        pg = _create_blank_page_from_config(state, doc)
        doc.pages.append(pg)
        dest_idx = len(doc.pages) - 1
        px, py = pg.margin_left_mm, pg.margin_top_mm
    else:
        px, py = slot

    diag_id = f"diag_{uuid.uuid4().hex[:8]}"
    det = DetectedDiagram(
        id=diag_id,
        page_number=dest_idx + 1,
        page_bbox_pt=BBox(x0=0.0, y0=0.0, x1=240.0, y1=100.0),
        source_kind="manual_region",
        diagram_type="flowchart",
        shapes=[
            DiagramShape(id="shp_1", kind="rectangle", bbox=BBox(x0=0.04, y0=0.2, x1=0.38, y1=0.8)),
            DiagramShape(id="shp_2", kind="rectangle", bbox=BBox(x0=0.62, y0=0.2, x1=0.96, y1=0.8)),
        ],
        connectors=[
            DiagramConnector(
                id="conn_1",
                kind="arrow",
                points=[Point2D(x=0.38, y=0.5), Point2D(x=0.62, y=0.5)],
                has_end_arrow=True,
                source_shape_id="shp_1",
                target_shape_id="shp_2",
            )
        ],
        labels=[
            DiagramLabel(id="lbl_1", text=title or "Input", bbox=BBox(x0=0.07, y0=0.35, x1=0.35, y1=0.65), shape_id="shp_1", source="manual"),
            DiagramLabel(id="lbl_2", text="Process", bbox=BBox(x0=0.65, y0=0.35, x1=0.93, y1=0.65), shape_id="shp_2", source="manual"),
        ],
    )
    vec = vectorizer or DiagramVectorizer()
    profile, cfg = _active_profile_and_cfg(state)
    blk = vec.vectorize_diagram(
        det,
        origin_x_mm=px,
        origin_y_mm=py,
        target_width_mm=diag_w,
        target_height_mm=diag_h,
        profile=profile,
        seed=cfg.seed,
    )
    pg.diagram_blocks.append(blk)
    pg.sync_flat_strokes()
    state.detected_diagrams.append(det)
    return _sync_state_after_edit(
        state,
        doc,
        page_index=dest_idx,
        kind="diagram",
        element_id=diag_id,
        reason=f"Inserted new diagram '{diag_id}' on Page {dest_idx + 1}.",
        machine=machine,
    )


# ---------------------------------------------------------------------------
# PART 8: Image Insertion, Move, Resize, Crop, Rotate & Optional Vector Tracing
# ---------------------------------------------------------------------------


def insert_image_on_page(
    state: "ActiveProjectState",
    page_index: int,
    image_path: str | Path,
    *,
    width_mm: float | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Insert an image block preserving original pixels/aspect ratio separately from handwriting."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document loaded.")
    src_path = Path(image_path)
    if not src_path.exists():
        return DocumentEditResult(ok=False, message=f"Image file not found: {src_path}")

    raw_bytes = src_path.read_bytes()
    arr = np.frombuffer(raw_bytes, dtype=np.uint8)
    decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if decoded is None:
        return DocumentEditResult(ok=False, message=f"Unsupported or unreadable image: {src_path.name}")

    ih, iw = decoded.shape[:2]
    aspect = max(0.1, iw / max(1.0, float(ih)))

    pg = doc.pages[page_index]
    x_min, y_min, x_max, y_max = _page_printable_bounds(pg)
    usable_w = max(20.0, x_max - x_min)
    usable_h = max(20.0, y_max - y_min)
    target_w = min(usable_w * 0.85, width_mm or min(80.0, usable_w * 0.6))
    target_h = target_w / aspect
    if target_h > usable_h * 0.6:
        target_h = usable_h * 0.6
        target_w = target_h * aspect

    slot = _find_non_overlapping_slot(pg, target_w, target_h, None, None)
    dest_idx = page_index
    _push_undo(state)
    if slot is None:
        pg = _create_blank_page_from_config(state, doc)
        doc.pages.append(pg)
        dest_idx = len(doc.pages) - 1
        px, py = pg.margin_left_mm, pg.margin_top_mm
    else:
        px, py = slot

    img_id = f"img_{uuid.uuid4().hex[:8]}"
    blk = DrawingImageBlock(
        image_id=img_id,
        image_path=str(src_path),
        caption=src_path.name,
        bbox_mm=BBox(x0=px, y0=py, x1=px + target_w, y1=py + target_h),
        aspect_ratio=aspect,
    )
    blk.set_image_bytes(raw_bytes)
    pg.image_blocks.append(blk)
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=dest_idx,
        kind="image",
        element_id=img_id,
        reason=f"Inserted image '{src_path.name}' on Page {dest_idx + 1}.",
        machine=machine,
    )


def move_image_block(
    state: "ActiveProjectState",
    page_index: int,
    image_id: str,
    dx_mm: float,
    dy_mm: float,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx = next((i for i, im in enumerate(pg.image_blocks) if im.image_id == image_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Image '{image_id}' not found.")

    im = pg.image_blocks[idx]
    x_min, y_min, x_max, y_max = _page_printable_bounds(pg)
    new_x0 = max(x_min, min(max(x_min, x_max - im.bbox_mm.width), im.bbox_mm.x0 + dx_mm))
    new_y0 = max(y_min, min(max(y_min, y_max - im.bbox_mm.height), im.bbox_mm.y0 + dy_mm))
    eff_dx, eff_dy = new_x0 - im.bbox_mm.x0, new_y0 - im.bbox_mm.y0
    if abs(eff_dx) < 1e-4 and abs(eff_dy) < 1e-4:
        return DocumentEditResult(ok=False, message="Image already at page boundary or unchanged.")

    _push_undo(state)
    pg.image_blocks[idx] = im.translated(eff_dx, eff_dy)
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="image",
        element_id=image_id,
        reason=f"Moved image '{image_id}' to ({new_x0:.1f}, {new_y0:.1f}) mm.",
        machine=machine,
    )


def resize_image_block(
    state: "ActiveProjectState",
    page_index: int,
    image_id: str,
    new_w_mm: float,
    new_h_mm: float | None = None,
    *,
    maintain_aspect: bool | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx = next((i for i, im in enumerate(pg.image_blocks) if im.image_id == image_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Image '{image_id}' not found.")

    im = pg.image_blocks[idx]
    if maintain_aspect is not None:
        im = im.model_copy(update={"maintain_aspect_ratio": maintain_aspect})
    _, _, x_max, y_max = _page_printable_bounds(pg)
    clamped_w = max(10.0, min(new_w_mm, max(10.0, x_max - im.bbox_mm.x0)))
    resized = im.resized(clamped_w, new_h_mm)
    if resized.bbox_mm.y1 > y_max and resized.maintain_aspect_ratio:
        max_h = max(10.0, y_max - im.bbox_mm.y0)
        resized = im.resized(max_h * im.aspect_ratio)

    _push_undo(state)
    pg.image_blocks[idx] = resized
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="image",
        element_id=image_id,
        reason=f"Resized image '{image_id}' to {resized.bbox_mm.width:.1f} × {resized.bbox_mm.height:.1f} mm.",
        machine=machine,
    )


def crop_or_rotate_image_block(
    state: "ActiveProjectState",
    page_index: int,
    image_id: str,
    *,
    crop_box: BBox | None = None,
    rotation_deg: float | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Apply normalized crop and/or rotation cleanly on a DrawingImageBlock."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx = next((i for i, im in enumerate(pg.image_blocks) if im.image_id == image_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Image '{image_id}' not found.")

    im = pg.image_blocks[idx]
    _push_undo(state)
    updates: dict[str, Any] = {}
    if crop_box is not None:
        updates["crop_box"] = BBox(
            x0=max(0.0, min(0.9, crop_box.x0)),
            y0=max(0.0, min(0.9, crop_box.y0)),
            x1=max(0.1, min(1.0, crop_box.x1)),
            y1=max(0.1, min(1.0, crop_box.y1)),
        )
    if rotation_deg is not None:
        updates["rotation_deg"] = float(rotation_deg) % 360.0
    pg.image_blocks[idx] = im.model_copy(update=updates)
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="image",
        element_id=image_id,
        reason=f"Updated crop/rotation on image '{image_id}'.",
        machine=machine,
    )


def trace_image_to_vectors(
    state: "ActiveProjectState",
    page_index: int,
    image_id: str,
    *,
    enable: bool = True,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Optionally trace embedded image outlines into vector strokes while keeping original raster separate."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx = next((i for i, im in enumerate(pg.image_blocks) if im.image_id == image_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message=f"Image '{image_id}' not found.")

    im = pg.image_blocks[idx]
    _push_undo(state)
    if not enable:
        pg.image_blocks[idx] = im.model_copy(update={"trace_enabled": False})
        pg.sync_flat_strokes()
        return _sync_state_after_edit(
            state,
            doc,
            page_index=page_index,
            kind="image",
            element_id=image_id,
            reason=f"Disabled vector trace on image '{image_id}'.",
            machine=machine,
        )

    raw = im.get_image_bytes()
    if not raw and im.image_path and Path(im.image_path).exists():
        raw = Path(im.image_path).read_bytes()
    if not raw:
        return DocumentEditResult(ok=False, message="No image data available to trace.")

    arr = np.frombuffer(raw, dtype=np.uint8)
    gray = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    if gray is None:
        return DocumentEditResult(ok=False, message="Failed to decode image for vector tracing.")

    h, w = gray.shape[:2]
    edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 60, 160)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    traced: list[VectorStroke] = []
    ox, oy = im.bbox_mm.x0, im.bbox_mm.y0
    bw, bh = im.bbox_mm.width, im.bbox_mm.height

    for cnt in sorted(contours, key=cv2.contourArea, reverse=True)[:120]:
        if len(cnt) < 3:
            continue
        approx = cv2.approxPolyDP(cnt, 1.5, closed=False)
        pts = [
            Point2D(
                x=ox + (float(p[0][0]) / max(1.0, float(w))) * bw,
                y=oy + (float(p[0][1]) / max(1.0, float(h))) * bh,
            )
            for p in approx
        ]
        cl = clean_stroke(
            VectorStroke(points=pts, is_pen_down=True, is_inferred=True, is_diagram=True, source="diagram"),
            min_distance=0.1,
        )
        if cl is not None:
            traced.append(cl)

    pg.image_blocks[idx] = im.model_copy(update={"trace_enabled": True, "traced_strokes": traced})
    pg.sync_flat_strokes()
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="image",
        element_id=image_id,
        reason=f"Traced {len(traced)} vector contours from image '{image_id}'.",
        machine=machine,
    )


# ---------------------------------------------------------------------------
# PART 9: Page Management, Reordering, Breaks, Layout Settings & Auto Reflow
# ---------------------------------------------------------------------------


def insert_page_relative(
    state: "ActiveProjectState",
    ref_page_index: int,
    *,
    position: Literal["before", "after"] = "after",
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Insert a blank page before or after ref_page_index."""
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    _push_undo(state)
    new_pg = _create_blank_page_from_config(state, doc)
    insert_idx = max(0, min(len(doc.pages), ref_page_index + (1 if position == "after" else 0)))
    doc.pages.insert(insert_idx, new_pg)
    for i, p in enumerate(doc.pages):
        p.page_index = i
    return _sync_state_after_edit(
        state,
        doc,
        page_index=insert_idx,
        kind="",
        element_id="",
        reason=f"Inserted blank Page {insert_idx + 1}.",
        machine=machine,
    )


def delete_page_at_index(
    state: "ActiveProjectState",
    page_index: int,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Delete page_index (preserving at least 1 page)."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid page index.")
    if len(doc.pages) <= 1:
        return DocumentEditResult(ok=False, message="Cannot delete the only remaining page in the document.")
    _push_undo(state)
    doc.pages.pop(page_index)
    for i, p in enumerate(doc.pages):
        p.page_index = i
    target_idx = min(page_index, len(doc.pages) - 1)
    return _sync_state_after_edit(
        state,
        doc,
        page_index=target_idx,
        kind="",
        element_id="",
        reason=f"Deleted Page {page_index + 1}.",
        machine=machine,
    )


def duplicate_page_at_index(
    state: "ActiveProjectState",
    page_index: int,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Duplicate an entire page (with unique IDs on cloned elements) right after page_index."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid page index.")
    _push_undo(state)
    src = doc.pages[page_index]
    cloned = src.model_copy(deep=True)
    cloned.text_blocks = [tb.model_copy(update={"id": f"tb_{uuid.uuid4().hex[:8]}"}) for tb in cloned.text_blocks]
    cloned.table_blocks = [t.model_copy(update={"table_id": f"tbl_{uuid.uuid4().hex[:8]}"}) for t in cloned.table_blocks]
    cloned.diagram_blocks = [d.model_copy(update={"diagram_id": f"diag_{uuid.uuid4().hex[:8]}"}) for d in cloned.diagram_blocks]
    cloned.image_blocks = [im.model_copy(update={"image_id": f"img_{uuid.uuid4().hex[:8]}"}) for im in cloned.image_blocks]
    cloned.separator_blocks = [sp.model_copy(update={"id": f"sep_{uuid.uuid4().hex[:8]}"}) for sp in cloned.separator_blocks]
    cloned.sync_flat_strokes()

    doc.pages.insert(page_index + 1, cloned)
    for i, p in enumerate(doc.pages):
        p.page_index = i
    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index + 1,
        kind="",
        element_id="",
        reason=f"Duplicated Page {page_index + 1} as Page {page_index + 2}.",
        machine=machine,
    )


def reorder_page_index(
    state: "ActiveProjectState",
    src_index: int,
    dest_index: int,
    *,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Move an entire page from src_index to dest_index cleanly."""
    doc = ensure_drawing_document(state)
    if doc is None:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    if not (0 <= src_index < len(doc.pages)) or not (0 <= dest_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="Invalid page reorder index.")
    if src_index == dest_index:
        return DocumentEditResult(ok=False, message="Page is already at that position.")

    _push_undo(state)
    pg = doc.pages.pop(src_index)
    doc.pages.insert(dest_index, pg)
    for i, p in enumerate(doc.pages):
        p.page_index = i
    return _sync_state_after_edit(
        state,
        doc,
        page_index=dest_index,
        kind="",
        element_id="",
        reason=f"Reordered Page {src_index + 1} to Page {dest_index + 1}.",
        machine=machine,
    )


def set_element_page_break(
    state: "ActiveProjectState",
    page_index: int,
    block_id: str,
    *,
    page_break_before: bool = True,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Insert or remove a page break before a text block (pushing subsequent content on next page cleanly)."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No active document page.")
    pg = doc.pages[page_index]
    idx = next((i for i, t in enumerate(pg.text_blocks) if t.id == block_id), -1)
    if idx < 0:
        return DocumentEditResult(ok=False, message="Page breaks can be inserted before a selected text block.")

    _push_undo(state)
    pg.text_blocks[idx] = pg.text_blocks[idx].model_copy(update={"page_break_before": page_break_before})
    if page_break_before and idx > 0:
        # Move this block and everything below it cleanly onto a new page right after page_index
        pivot_y = pg.text_blocks[idx].bbox_mm.y0 - 0.5
        new_pg = _create_blank_page_from_config(state, doc)
        move_tbs = [t for t in pg.text_blocks if t.bbox_mm.y0 >= pivot_y]
        pg.text_blocks = [t for t in pg.text_blocks if t.bbox_mm.y0 < pivot_y]
        shift_y = new_pg.margin_top_mm - (move_tbs[0].bbox_mm.y0 if move_tbs else pivot_y)
        new_pg.text_blocks = [t.translated(0.0, shift_y) for t in move_tbs]

        move_tbls = [t for t in pg.table_blocks if t.bbox_mm.y0 >= pivot_y]
        pg.table_blocks = [t for t in pg.table_blocks if t.bbox_mm.y0 < pivot_y]
        new_pg.table_blocks = [t.translated(0.0, shift_y) for t in move_tbls]

        move_diags = [d for d in pg.diagram_blocks if d.bbox_mm.y0 >= pivot_y]
        pg.diagram_blocks = [d for d in pg.diagram_blocks if d.bbox_mm.y0 < pivot_y]
        new_pg.diagram_blocks = [d.translated(0.0, shift_y) for d in move_diags]

        pg.sync_flat_strokes()
        new_pg.sync_flat_strokes()
        doc.pages.insert(page_index + 1, new_pg)
        for i, p in enumerate(doc.pages):
            p.page_index = i
        return _sync_state_after_edit(
            state,
            doc,
            page_index=page_index + 1,
            kind="text",
            element_id=block_id,
            reason=f"Inserted page break before '{block_id}'.",
            machine=machine,
        )

    return _sync_state_after_edit(
        state,
        doc,
        page_index=page_index,
        kind="text",
        element_id=block_id,
        reason=f"{'Inserted' if page_break_before else 'Removed'} page break flag on '{block_id}'.",
        machine=machine,
    )


def _reflow_pages_in_place(
    state: "ActiveProjectState",
    doc: DrawingDocument,
    *,
    start_page_index: int = 0,
) -> int:
    """Push any elements extending past y_max forward to subsequent pages without splitting tables/diagrams/images."""
    moved_count = 0
    pi = max(0, start_page_index)
    while pi < len(doc.pages):
        pg = doc.pages[pi]
        _, y_min, _, y_max = _page_printable_bounds(pg)
        overflow_tbs = [t for t in pg.text_blocks if t.bbox_mm.y1 > y_max + 0.5]
        overflow_tbls = [t for t in pg.table_blocks if t.bbox_mm.y1 > y_max + 0.5]
        overflow_diags = [d for d in pg.diagram_blocks if d.bbox_mm.y1 > y_max + 0.5]
        overflow_imgs = [im for im in pg.image_blocks if im.bbox_mm.y1 > y_max + 0.5]

        # Never leave a page empty by pushing its single oversized element endlessly
        total_on_page = len(pg.text_blocks) + len(pg.table_blocks) + len(pg.diagram_blocks) + len(pg.image_blocks)
        total_over = len(overflow_tbs) + len(overflow_tbls) + len(overflow_diags) + len(overflow_imgs)
        if total_over == 0 or total_over >= total_on_page and pi + 1 >= len(doc.pages):
            pi += 1
            continue

        if pi + 1 >= len(doc.pages):
            doc.pages.append(_create_blank_page_from_config(state, doc))
        next_pg = doc.pages[pi + 1]
        for i, p in enumerate(doc.pages):
            p.page_index = i

        for tb in overflow_tbs:
            pg.text_blocks.remove(tb)
            slot = _find_non_overlapping_slot(
                next_pg, tb.bbox_mm.width, tb.bbox_mm.height, tb.bbox_mm.x0, None, align_to_ruled=True, allow_minor_margin_overhang=True
            )
            px, py = slot if slot is not None else (next_pg.margin_left_mm, next_pg.margin_top_mm)
            next_pg.text_blocks.append(tb.translated(px - tb.bbox_mm.x0, py - tb.bbox_mm.y0))
            moved_count += 1
        for tbl in overflow_tbls:
            pg.table_blocks.remove(tbl)
            slot = _find_non_overlapping_slot(next_pg, tbl.bbox_mm.width, tbl.bbox_mm.height, None, None)
            px, py = slot if slot is not None else (next_pg.margin_left_mm, next_pg.margin_top_mm)
            next_pg.table_blocks.append(tbl.translated(px - tbl.bbox_mm.x0, py - tbl.bbox_mm.y0))
            moved_count += 1
        for db in overflow_diags:
            pg.diagram_blocks.remove(db)
            slot = _find_non_overlapping_slot(next_pg, db.bbox_mm.width, db.bbox_mm.height, None, None)
            px, py = slot if slot is not None else (next_pg.margin_left_mm, next_pg.margin_top_mm)
            next_pg.diagram_blocks.append(db.translated(px - db.bbox_mm.x0, py - db.bbox_mm.y0))
            moved_count += 1
        for im in overflow_imgs:
            pg.image_blocks.remove(im)
            slot = _find_non_overlapping_slot(next_pg, im.bbox_mm.width, im.bbox_mm.height, None, None)
            px, py = slot if slot is not None else (next_pg.margin_left_mm, next_pg.margin_top_mm)
            next_pg.image_blocks.append(im.translated(px - im.bbox_mm.x0, py - im.bbox_mm.y0))
            moved_count += 1

        pg.sync_flat_strokes()
        next_pg.sync_flat_strokes()
        pi += 1
    return moved_count


def reflow_document_pages(
    state: "ActiveProjectState",
    *,
    start_page_index: int = 0,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Reflow overflowing blocks cleanly across pages while keeping tables/diagrams/images intact."""
    doc = ensure_drawing_document(state)
    if doc is None or not doc.pages:
        return DocumentEditResult(ok=False, message="No active document loaded.")
    _push_undo(state)
    moved = _reflow_pages_in_place(state, doc, start_page_index=start_page_index)
    return _sync_state_after_edit(
        state,
        doc,
        page_index=state.selected_page_index,
        kind=state.selected_element_kind,
        element_id=state.selected_element_id,
        reason=f"Reflowed document pagination ({moved} overflowing block(s) relocated).",
        machine=machine,
    )


def apply_editor_page_layout(
    state: "ActiveProjectState",
    *,
    preset: str | None = None,
    width_mm: float | None = None,
    height_mm: float | None = None,
    orientation: Literal["portrait", "landscape"] | None = None,
    margins_mm: tuple[float, float, float, float] | None = None,
    paper_type: Literal["ruled", "unruled"] | None = None,
    columns: int | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Update active PageConfig & DrawingPage geometry/columns directly from the Layout toolbar."""
    doc = ensure_drawing_document(state)
    if doc is None or not doc.pages:
        return DocumentEditResult(ok=False, message="No active document loaded.")

    _push_undo(state)
    pc = state.page_config
    updates: dict[str, Any] = {}
    if preset is not None:
        updates["preset"] = preset
    if width_mm is not None:
        updates["page_width_mm"] = width_mm
    if height_mm is not None:
        updates["page_height_mm"] = height_mm
    if orientation is not None:
        updates["orientation"] = orientation
    if margins_mm is not None:
        updates["margin_left_mm"] = margins_mm[0]
        updates["margin_top_mm"] = margins_mm[1]
        updates["margin_right_mm"] = margins_mm[2]
        updates["margin_bottom_mm"] = margins_mm[3]
    if paper_type is not None:
        updates["paper_type"] = paper_type

    if updates:
        if preset is not None and width_mm is None and height_mm is None:
            from core.handwriting.page_config import PAPER_PRESETS

            dims = PAPER_PRESETS.get(preset)
            if dims is not None:
                updates["page_width_mm"] = dims[0]
                updates["page_height_mm"] = dims[1]
        state.page_config = pc.model_copy(update=updates)

    eff_w, eff_h = state.page_config.effective_dimensions()
    rules = state.page_config.ruled_baseline_positions() if state.page_config.paper_type == "ruled" else []

    for pg in doc.pages:
        pg.width_mm = eff_w
        pg.height_mm = eff_h
        pg.margin_left_mm = state.page_config.margin_left_mm
        pg.margin_top_mm = state.page_config.margin_top_mm
        pg.margin_right_mm = state.page_config.margin_right_mm
        pg.margin_bottom_mm = state.page_config.margin_bottom_mm
        pg.paper_type = state.page_config.paper_type
        pg.ruled_baselines_mm = list(rules)
        if columns is not None:
            pg.columns = max(1, min(3, int(columns)))
        pg.sync_flat_strokes()

    _reflow_pages_in_place(state, doc, start_page_index=0)
    return _sync_state_after_edit(
        state,
        doc,
        page_index=state.selected_page_index,
        kind=state.selected_element_kind,
        element_id=state.selected_element_id,
        reason="Updated page layout & pagination.",
        machine=machine,
    )


# ---------------------------------------------------------------------------
# PART 11: Document-Wide Find & Replace with Incremental Regeneration
# ---------------------------------------------------------------------------


def find_in_document(
    state: "ActiveProjectState",
    query: str,
    *,
    case_sensitive: bool = False,
) -> list[DocumentMatch]:
    """Search across all text blocks, table cells, and semantic diagram labels."""
    doc = ensure_drawing_document(state)
    if doc is None or not query:
        return []

    needle = query if case_sensitive else query.lower()
    diag_map = {d.id: d for d in state.detected_diagrams}
    matches: list[DocumentMatch] = []

    def _scan(text: str, page_idx: int, kind: Literal["text", "table_cell", "diagram_label"], eid: str, sub_id: str) -> None:
        hay = text if case_sensitive else text.lower()
        start = 0
        while True:
            pos = hay.find(needle, start)
            if pos < 0:
                break
            end = pos + len(needle)
            ctx_lo = max(0, pos - 18)
            ctx_hi = min(len(text), end + 18)
            matches.append(
                DocumentMatch(
                    page_index=page_idx,
                    kind=kind,
                    element_id=eid,
                    sub_id=sub_id,
                    start=pos,
                    end=end,
                    matched_text=text[pos:end],
                    context=text[ctx_lo:ctx_hi],
                )
            )
            start = end

    for pg in doc.pages:
        for tb in pg.text_blocks:
            _scan(tb.text, pg.page_index, "text", tb.id, "")
        for tbl in getattr(pg, "table_blocks", []):
            for cell in tbl.cells:
                if cell.text:
                    _scan(cell.text, pg.page_index, "table_cell", tbl.table_id, f"{cell.row}:{cell.col}")
        for db in pg.diagram_blocks:
            det = diag_map.get(db.diagram_id)
            if det is not None:
                for lbl in det.active_labels():
                    _scan(lbl.text, pg.page_index, "diagram_label", db.diagram_id, lbl.id)
    return matches


def _replace_str_span(text: str, start: int, end: int, repl: str) -> str:
    return text[:start] + repl + text[end:]


def replace_single_match(
    state: "ActiveProjectState",
    match: DocumentMatch,
    replacement: str,
    *,
    synthesizer: HandwritingSynthesizer | None = None,
    vectorizer: DiagramVectorizer | None = None,
    machine: MachineProfile | None = None,
) -> DocumentEditResult:
    """Replace one match inside text block, table cell, or diagram label & regenerate its strokes."""
    doc = ensure_drawing_document(state)
    if doc is None or not (0 <= match.page_index < len(doc.pages)):
        return DocumentEditResult(ok=False, message="No matching page found.")
    pg = doc.pages[match.page_index]

    if match.kind == "text":
        tb = next((t for t in pg.text_blocks if t.id == match.element_id), None)
        if tb is None:
            return DocumentEditResult(ok=False, message="Matched text block no longer exists.")
        new_txt = _replace_str_span(tb.text, match.start, match.end, replacement)
        return edit_text_block_with_format(
            state,
            match.page_index,
            tb.id,
            new_txt,
            synthesizer=synthesizer,
            machine=machine,
        )
    if match.kind == "table_cell":
        tbl = next((t for t in pg.table_blocks if t.table_id == match.element_id), None)
        if tbl is None or ":" not in match.sub_id:
            return DocumentEditResult(ok=False, message="Matched table cell no longer exists.")
        r_s, c_s = match.sub_id.split(":", 1)
        row_i, col_i = int(r_s), int(c_s)
        cell = next((c for c in tbl.cells if c.row == row_i and c.col == col_i), None)
        if cell is None:
            return DocumentEditResult(ok=False, message="Matched table cell missing.")
        new_txt = _replace_str_span(cell.text, match.start, match.end, replacement)
        return edit_single_table_cell(
            state,
            match.page_index,
            tbl.table_id,
            row_i,
            col_i,
            new_txt,
            synthesizer=synthesizer,
            machine=machine,
        )
    if match.kind == "diagram_label":
        det = next((d for d in state.detected_diagrams if d.id == match.element_id), None)
        lbl = next((l for l in det.labels if l.id == match.sub_id), None) if det else None
        if lbl is None:
            return DocumentEditResult(ok=False, message="Matched diagram label no longer exists.")
        new_txt = _replace_str_span(lbl.text, match.start, match.end, replacement)
        return edit_diagram_label_inline(
            state,
            match.page_index,
            match.element_id,
            match.sub_id,
            new_txt,
            vectorizer=vectorizer,
            machine=machine,
        )
    return DocumentEditResult(ok=False, message="Unsupported match kind.")


def replace_all_in_document(
    state: "ActiveProjectState",
    query: str,
    replacement: str,
    *,
    case_sensitive: bool = False,
    synthesizer: HandwritingSynthesizer | None = None,
    vectorizer: DiagramVectorizer | None = None,
    machine: MachineProfile | None = None,
) -> tuple[DocumentEditResult, int]:
    """Replace all occurrences document-wide in ONE atomic Undo step regenerating only touched elements."""
    doc = ensure_drawing_document(state)
    if doc is None or not query:
        return DocumentEditResult(ok=False, message="No active document or empty query."), 0

    import re

    flags = 0 if case_sensitive else re.IGNORECASE
    pattern = re.compile(re.escape(query), flags)
    synth = synthesizer or HandwritingSynthesizer()
    tbl_synth = TableSynthesizer(synth)
    vec = vectorizer or DiagramVectorizer()
    profile, cfg = _active_profile_and_cfg(state)
    diag_map = {d.id: d for d in state.detected_diagrams}

    # Check if anything matches before pushing undo
    matches = find_in_document(state, query, case_sensitive=case_sensitive)
    if not matches:
        return DocumentEditResult(ok=False, message=f"No occurrences of '{query}' found."), 0

    _push_undo(state)
    total_replaced = 0

    for pg in doc.pages:
        rules = pg.ruled_baselines_mm if pg.paper_type == "ruled" else None
        for idx, tb in enumerate(pg.text_blocks):
            new_txt, n = pattern.subn(replacement, tb.text)
            if n > 0 and new_txt.strip():
                ox = max(pg.margin_left_mm, tb.bbox_mm.x0)
                oy = max(pg.margin_top_mm, tb.bbox_mm.y0)
                avail_w = _usable_block_width(pg, ox)
                strokes, bbox, _ = synth.synthesize_semantic_block(
                    new_txt,
                    origin_x_mm=ox,
                    origin_y_mm=oy,
                    max_width_mm=avail_w,
                    block_kind=tb.block_kind,
                    formatting=tb.formatting,
                    profile=profile,
                    config=cfg,
                    ruled_baselines_mm=rules,
                )
                pg.text_blocks[idx] = tb.model_copy(
                    update={"text": new_txt, "strokes": strokes, "bbox_mm": bbox}
                )
                total_replaced += n

        for t_idx, tbl in enumerate(pg.table_blocks):
            cur_tbl = tbl
            for cell in list(tbl.cells):
                if cell.text:
                    new_ct, n = pattern.subn(replacement, cell.text)
                    if n > 0:
                        cur_tbl = tbl_synth.rebuild_single_cell_handwriting(
                            cur_tbl,
                            row=cell.row,
                            col=cell.col,
                            new_text=new_ct,
                            profile=profile,
                            config=cfg,
                        )
                        total_replaced += n
            pg.table_blocks[t_idx] = cur_tbl

        for b_idx, db in enumerate(pg.diagram_blocks):
            det = diag_map.get(db.diagram_id)
            if det is None:
                continue
            changed_diag = False
            for lbl in det.labels:
                if not lbl.deleted and lbl.text:
                    new_lt, n = pattern.subn(replacement, lbl.text)
                    if n > 0:
                        lbl.text = new_lt
                        lbl.source = "manual"
                        total_replaced += n
                        changed_diag = True
            if changed_diag:
                pg.diagram_blocks[b_idx] = _revectorize_block_from_semantic(state, pg, b_idx, det, vectorizer=vec)

        pg.sync_flat_strokes()

    _reflow_pages_in_place(state, doc, start_page_index=0)
    res = _sync_state_after_edit(
        state,
        doc,
        page_index=state.selected_page_index,
        kind=state.selected_element_kind,
        element_id=state.selected_element_id,
        reason=f"Replaced {total_replaced} occurrence(s) of '{query}' with '{replacement}'.",
        machine=machine,
    )
    return res, total_replaced
