"""Targeted diff-based synchronization between editable document text and DrawingDocument.

Guarantees that deleting, modifying, inserting, or replacing text in the Text Editor
updates the corresponding handwritten TextBlockElements in place:
- Unchanged lines keep their EXACT existing TextBlockElement, stable ID, strokes,
  curve points, position, and style metadata (ZERO unnecessary regeneration).
- Deleted lines are removed completely (never remain visible or exported).
- Replaced/partially-edited lines regenerate ONLY the affected block(s), preserving
  the stable ID on 1-to-1 edits.
- Inserted lines synthesize ONLY the new line(s) in exact reading order.
- Updates are transactional: pushes one undo snapshot and rolls back on failure.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any

from core.diagram.diagram_models import DrawingDocument, DrawingPage, DrawingTextBlock
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig

if TYPE_CHECKING:
    from core.document.editor_session import ActiveProjectState

logger = logging.getLogger(__name__)


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def reconcile_extracted_document_text(extracted_doc: Any, edited_text: str) -> Any:
    """Return a copy of ``extracted_doc`` whose prose text matches ``edited_text``.

    Guarantees that edits/deletions made in TextEditorPage or DocumentImportPage
    replace original imported ``content_blocks`` and ``pg.text`` so stale imported
    text can never reappear during downstream handwriting layout generation.
    Diagram and table blocks are preserved.
    """
    from core.diagram.diagram_models import DocumentContentBlock

    norm = _normalize_newlines(edited_text)
    doc = extracted_doc.model_copy(deep=True)
    if not doc.pages:
        doc.full_text = norm
        doc.paragraphs = [p.strip() for p in norm.split("\n\n") if p.strip()]
        doc.char_count = len(norm)
        return doc

    segments = norm.split("\f")
    if len(segments) == len(doc.pages):
        for pg, seg in zip(doc.pages, segments):
            seg_clean = seg.strip("\n")
            pg.text = seg_clean
            paras = [p.strip() for p in seg_clean.split("\n\n") if p.strip()]
            pg.paragraphs = paras if paras else ([seg_clean.strip()] if seg_clean.strip() else [])

            non_text_blocks = [b for b in pg.content_blocks if b.block_type != "text"]
            new_blocks: list[DocumentContentBlock] = []
            if seg_clean.strip():
                new_blocks.append(
                    DocumentContentBlock(
                        block_type="text",
                        block_kind="paragraph",
                        page_number=pg.page_number,
                        y_order=0.0,
                        text=seg_clean,
                    )
                )
            new_blocks.extend(non_text_blocks)
            # Keep original relative ordering when non-text blocks sit below text
            pg.content_blocks = new_blocks
    else:
        # Single-stream or altered page-break count: put all edited prose into page 1
        # and clear stale prose from remaining pages while preserving diagrams/tables.
        for idx, pg in enumerate(doc.pages):
            non_text_blocks = [b for b in pg.content_blocks if b.block_type != "text"]
            if idx == 0:
                seg_clean = norm.strip("\n")
                pg.text = seg_clean
                paras = [p.strip() for p in seg_clean.split("\n\n") if p.strip()]
                pg.paragraphs = paras if paras else ([seg_clean.strip()] if seg_clean.strip() else [])
                new_blocks: list[DocumentContentBlock] = []
                if seg_clean.strip():
                    new_blocks.append(
                        DocumentContentBlock(
                            block_type="text",
                            block_kind="paragraph",
                            page_number=pg.page_number,
                            y_order=0.0,
                            text=seg_clean,
                        )
                    )
                new_blocks.extend(non_text_blocks)
                pg.content_blocks = new_blocks
            else:
                pg.text = ""
                pg.paragraphs = []
                pg.content_blocks = non_text_blocks

    doc.full_text = norm
    doc.paragraphs = [p for pg in doc.pages for p in pg.paragraphs]
    doc.char_count = len(norm)
    return doc


@dataclass(frozen=True)
class TextSyncResult:
    """Summary of one targeted text -> DrawingDocument synchronization."""

    ok: bool
    changed: bool
    deleted_count: int = 0
    replaced_count: int = 0
    inserted_count: int = 0
    preserved_count: int = 0
    message: str = ""


def _split_non_empty_lines(text: str) -> list[str]:
    return [ln for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if ln.strip()]


def _synthesize_single_line_block(
    text: str,
    *,
    block_id: str,
    page: DrawingPage,
    y_cursor: float,
    synthesizer: HandwritingSynthesizer,
    synth_cfg: SynthesisConfig,
    profile: Any,
    x_origin: float | None = None,
) -> DrawingTextBlock | None:
    """Synthesize a single text line into a DrawingTextBlock placed at ``y_cursor``."""
    if not text.strip():
        return None
    line_cfg = synth_cfg.model_copy(
        update={
            "page_width_mm": page.width_mm,
            "page_height_mm": page.height_mm,
            "margin_left_mm": page.margin_left_mm,
            "margin_top_mm": page.margin_top_mm,
            "margin_right_mm": page.margin_right_mm,
            "margin_bottom_mm": page.margin_bottom_mm,
        }
    )
    traj = synthesizer.synthesize(text, profile=profile, config=line_cfg)
    if not traj.pages or not traj.pages[0].strokes:
        return None
    strokes = traj.pages[0].strokes
    tmp_doc = DrawingDocument.from_document_trajectories(traj)
    if not tmp_doc.pages or not tmp_doc.pages[0].text_blocks:
        return None
    tb = tmp_doc.pages[0].text_blocks[0].model_copy(deep=True)
    tb.id = block_id
    tb.text = text
    tb.strokes = strokes
    target_x = x_origin if x_origin is not None else page.margin_left_mm
    dx = target_x - tb.bbox_mm.x0
    dy = y_cursor - tb.bbox_mm.y0
    return tb.translated(dx, dy)


def _sync_page_blocks(
    page: DrawingPage,
    old_blocks: list[DrawingTextBlock],
    new_lines: list[str],
    *,
    synthesizer: HandwritingSynthesizer,
    synth_cfg: SynthesisConfig,
    profile: Any,
    line_gap_mm: float = 2.5,
) -> tuple[list[DrawingTextBlock], int, int, int, int]:
    """Diff ``old_blocks`` against ``new_lines`` and rebuild ONLY affected blocks."""
    old_texts = [tb.text for tb in old_blocks]
    matcher = SequenceMatcher(a=old_texts, b=new_lines, autojunk=False)
    opcodes = matcher.get_opcodes()

    new_blocks: list[DrawingTextBlock] = []
    deleted_cnt = 0
    replaced_cnt = 0
    inserted_cnt = 0
    preserved_cnt = 0

    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            for oi in range(i1, i2):
                new_blocks.append(old_blocks[oi])
                preserved_cnt += 1
        elif tag == "delete":
            deleted_cnt += (i2 - i1)
        elif tag == "replace":
            old_slice = old_blocks[i1:i2]
            new_slice = new_lines[j1:j2]
            # Preserve stable ID & position for 1-to-1 overlapping pairs
            shared = min(len(old_slice), len(new_slice))
            for k in range(shared):
                old_tb = old_slice[k]
                y_pos = old_tb.bbox_mm.y0
                built = _synthesize_single_line_block(
                    new_slice[k],
                    block_id=old_tb.id,
                    page=page,
                    y_cursor=y_pos,
                    synthesizer=synthesizer,
                    synth_cfg=synth_cfg,
                    profile=profile,
                    x_origin=old_tb.bbox_mm.x0,
                )
                if built is not None:
                    new_blocks.append(built)
                replaced_cnt += 1
            if len(new_slice) > shared:
                y_cur = (
                    new_blocks[-1].bbox_mm.y1 + line_gap_mm
                    if new_blocks
                    else page.margin_top_mm
                )
                for txt in new_slice[shared:]:
                    built = _synthesize_single_line_block(
                        txt,
                        block_id=f"sync_{uuid.uuid4().hex[:8]}",
                        page=page,
                        y_cursor=y_cur,
                        synthesizer=synthesizer,
                        synth_cfg=synth_cfg,
                        profile=profile,
                    )
                    if built is not None:
                        new_blocks.append(built)
                        y_cur = built.bbox_mm.y1 + line_gap_mm
                    inserted_cnt += 1
            elif len(old_slice) > shared:
                deleted_cnt += (len(old_slice) - shared)
        elif tag == "insert":
            y_cur = (
                new_blocks[-1].bbox_mm.y1 + line_gap_mm
                if new_blocks
                else page.margin_top_mm
            )
            for txt in new_lines[j1:j2]:
                built = _synthesize_single_line_block(
                    txt,
                    block_id=f"sync_{uuid.uuid4().hex[:8]}",
                    page=page,
                    y_cursor=y_cur,
                    synthesizer=synthesizer,
                    synth_cfg=synth_cfg,
                    profile=profile,
                )
                if built is not None:
                    new_blocks.append(built)
                    y_cur = built.bbox_mm.y1 + line_gap_mm
                inserted_cnt += 1

    return new_blocks, deleted_cnt, replaced_cnt, inserted_cnt, preserved_cnt


def sync_document_text_to_drawing(
    state: "ActiveProjectState",
    new_text: str,
    *,
    synthesizer: HandwritingSynthesizer | None = None,
    record_undo: bool = True,
) -> TextSyncResult:
    """Synchronize edited ``new_text`` into ``state.drawing_document`` & ``state.trajectories``.

    If ``state.drawing_document`` does not exist yet (document has not been converted to
    handwriting yet), updates ``state.document_text`` only and returns ``changed=False``.
    """
    from core.document.editor_session import _push_undo

    norm_new = new_text.replace("\r\n", "\n").replace("\r", "\n")
    doc = state.drawing_document
    if doc is None or not doc.pages:
        state.document_text = norm_new
        state.dirty = True
        return TextSyncResult(ok=True, changed=False, message="Source text updated (not yet synthesized).")

    synth = synthesizer or HandwritingSynthesizer()
    synth_cfg = SynthesisConfig.from_page_config(state.page_config, base=state.synthesis_config)
    profile = state.active_profile

    # Fast check: compare existing block texts against new lines
    raw_pages_txt = norm_new.split("\f")
    if len(raw_pages_txt) == 1 and len(doc.pages) > 1:
        # Single-stream text without form-feeds: map lines across all pages sequentially
        existing_all = [tb.text for pg in doc.pages for tb in pg.text_blocks]
        new_all = _split_non_empty_lines(norm_new)
        if existing_all == new_all:
            state.document_text = norm_new
            return TextSyncResult(
                ok=True,
                changed=False,
                preserved_count=len(existing_all),
                message="No text changes to synchronize.",
            )
    else:
        same = len(raw_pages_txt) == len(doc.pages) and all(
            [tb.text for tb in pg.text_blocks] == _split_non_empty_lines(pt)
            for pg, pt in zip(doc.pages, raw_pages_txt)
        )
        if same:
            state.document_text = norm_new
            return TextSyncResult(
                ok=True,
                changed=False,
                preserved_count=sum(len(pg.text_blocks) for pg in doc.pages),
                message="No text changes to synchronize.",
            )

    try:
        # Build updated block lists transactionally before mutating live pages
        planned: list[tuple[int, list[DrawingTextBlock]]] = []
        tot_del = tot_rep = tot_ins = tot_pres = 0

        if len(raw_pages_txt) == 1 and len(doc.pages) > 1:
            # Flatten across pages when user edited text without form-feed page breaks
            all_old = [tb for pg in doc.pages for tb in pg.text_blocks]
            new_all_lines = _split_non_empty_lines(norm_new)
            rebuilt_all, tot_del, tot_rep, tot_ins, tot_pres = _sync_page_blocks(
                doc.pages[0],
                all_old,
                new_all_lines,
                synthesizer=synth,
                synth_cfg=synth_cfg,
                profile=profile,
            )
            # Re-distribute preserved/updated blocks back to their original pages where possible
            old_page_of_id = {tb.id: pg.page_index for pg in doc.pages for tb in pg.text_blocks}
            buckets: dict[int, list[DrawingTextBlock]] = {i: [] for i in range(len(doc.pages))}
            last_pi = 0
            for tb in rebuilt_all:
                pi = old_page_of_id.get(tb.id, last_pi)
                if pi < last_pi:
                    pi = last_pi
                buckets[pi].append(tb)
                last_pi = pi
            for i in range(len(doc.pages)):
                planned.append((i, buckets[i]))
        else:
            for i, pg in enumerate(doc.pages):
                pg_lines = _split_non_empty_lines(raw_pages_txt[i]) if i < len(raw_pages_txt) else []
                rebuilt, d_c, r_c, i_c, p_c = _sync_page_blocks(
                    pg,
                    pg.text_blocks,
                    pg_lines,
                    synthesizer=synth,
                    synth_cfg=synth_cfg,
                    profile=profile,
                )
                planned.append((i, rebuilt))
                tot_del += d_c
                tot_rep += r_c
                tot_ins += i_c
                tot_pres += p_c

        if (tot_del + tot_rep + tot_ins) == 0:
            state.document_text = norm_new
            return TextSyncResult(
                ok=True,
                changed=False,
                preserved_count=tot_pres,
                message="No text changes to synchronize.",
            )

        if record_undo:
            _push_undo(state)

        for i, rebuilt_blocks in planned:
            pg = doc.pages[i]
            pg.text_blocks = rebuilt_blocks
            pg.sync_flat_strokes()

        # Clear stale selection if the selected text block was deleted
        if state.selected_element_kind == "text" and state.selected_element_id:
            all_ids = {tb.id for pg in doc.pages for tb in pg.text_blocks}
            if state.selected_element_id not in all_ids:
                state.selected_element_kind = ""
                state.selected_element_id = ""

        state.document_text = norm_new
        state.trajectories = doc.to_document_trajectories()
        state.dirty = True
        state.mark_gcode_outdated(
            f"Text editor synchronized ({tot_del} deleted, {tot_rep} updated, {tot_ins} inserted)."
        )
        return TextSyncResult(
            ok=True,
            changed=True,
            deleted_count=tot_del,
            replaced_count=tot_rep,
            inserted_count=tot_ins,
            preserved_count=tot_pres,
            message=f"Synchronized: {tot_del} deleted, {tot_rep} updated, {tot_ins} inserted, {tot_pres} preserved.",
        )
    except Exception as exc:
        logger.exception("Failed to synchronize edited text to DrawingDocument: %s", exc)
        return TextSyncResult(
            ok=False,
            changed=False,
            message=f"Synchronization failed (previous valid layout retained): {exc}",
        )
