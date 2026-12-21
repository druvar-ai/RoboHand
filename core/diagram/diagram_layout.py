"""Unified document layout engine combining text blocks, diagrams, and reserved blank regions."""

from __future__ import annotations

import logging

from core.diagram.diagram_models import (
    BBox,
    DetectedDiagram,
    DocumentContentBlock,
    DrawingDiagramBlock,
    DrawingDocument,
    DrawingPage,
    DrawingTableBlock,
    DrawingTextBlock,
    ExtractedTable,
    ReservedBlankRegion,
    compute_strokes_bbox,
)
from core.diagram.diagram_vectorizer import DiagramVectorizer
from core.document.models import ExtractedDocument
from core.exceptions import SynthesisError
from core.geometry.strokes import VectorStroke
from core.handwriting.profile import HandwritingProfile
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.handwriting.table_synthesizer import TableSynthesizer

logger = logging.getLogger(__name__)


class DocumentLayoutEngine:
    """Lays out interleaved text, tables, diagrams, and reserved blank spaces into a DrawingDocument."""

    def __init__(
        self,
        synthesizer: HandwritingSynthesizer,
        vectorizer: DiagramVectorizer | None = None,
        table_synth: TableSynthesizer | None = None,
    ) -> None:
        self.synthesizer = synthesizer
        self.vectorizer = vectorizer or DiagramVectorizer()
        self.table_synth = table_synth or TableSynthesizer(synthesizer)

    def build_drawing_document(
        self,
        *,
        document: ExtractedDocument | None = None,
        text_fallback: str = "",
        diagrams: list[DetectedDiagram] | None = None,
        profile: HandwritingProfile | None = None,
        config: SynthesisConfig | None = None,
    ) -> DrawingDocument:
        """Compile text + diagram inclusion decisions into a unified DrawingDocument."""
        cfg = config or SynthesisConfig()
        active_profile = profile or HandwritingProfile(name="Default Parametric Style")
        pw, ph = cfg.effective_page_dimensions()
        x_min, y_min, x_max, y_max = cfg.usable_writing_box()
        usable_w = x_max - x_min
        usable_h = y_max - y_min

        # Collect ordered blocks across document pages, or fall back to plain text + trailing diagrams
        diag_map: dict[str, DetectedDiagram] = {}
        for d in diagrams or (document.all_diagrams() if document else []):
            diag_map[d.id] = d
        table_map: dict[str, ExtractedTable] = {
            t.id: t for t in (document.all_tables() if document else [])
        }

        ordered_blocks = self._collect_blocks(document, text_fallback, diag_map)
        if not ordered_blocks:
            raise SynthesisError("Cannot build layout from empty document and no included diagrams.")

        drawing_pages: list[DrawingPage] = []
        warnings: list[str] = []
        ml_used_any = False
        last_quality_report: dict = {}

        cur_text_blocks: list[DrawingTextBlock] = []
        cur_table_blocks: list[DrawingTableBlock] = []
        cur_diag_blocks: list[DrawingDiagramBlock] = []
        cur_reserved: list[ReservedBlankRegion] = []
        cur_hw_strokes: list[VectorStroke] = []
        cur_diag_strokes: list[VectorStroke] = []
        cur_page_text: list[str] = []
        cursor_y = y_min
        ruled_baselines: list[float] = []
        if cfg.paper_type == "ruled":
            ry = max(y_min + 2.0, cfg.first_baseline_mm + cfg.baseline_alignment_offset_mm)
            while ry <= y_max - 1.5:
                ruled_baselines.append(round(ry, 3))
                ry += cfg.rule_spacing_mm

        def _flush_page() -> None:
            nonlocal cur_text_blocks, cur_table_blocks, cur_diag_blocks, cur_reserved
            nonlocal cur_hw_strokes, cur_diag_strokes, cur_page_text, cursor_y
            page_diag_strokes = list(cur_diag_strokes)
            if cfg.paper_type == "ruled" and cfg.draw_ruled_lines and ruled_baselines:
                from core.geometry.strokes import Point2D

                guides = [
                    VectorStroke(
                        points=[Point2D(x=x_min, y=ry), Point2D(x=x_max, y=ry)],
                        is_pen_down=True,
                        is_inferred=False,
                        is_diagram=True,
                        source="diagram",
                    )
                    for ry in ruled_baselines
                ]
                page_diag_strokes = [*guides, *page_diag_strokes]
            drawing_pages.append(
                DrawingPage(
                    page_index=len(drawing_pages),
                    width_mm=pw,
                    height_mm=ph,
                    margin_left_mm=cfg.margin_left_mm,
                    margin_top_mm=cfg.margin_top_mm,
                    margin_right_mm=cfg.margin_right_mm,
                    margin_bottom_mm=cfg.margin_bottom_mm,
                    text_blocks=cur_text_blocks,
                    table_blocks=cur_table_blocks,
                    diagram_blocks=cur_diag_blocks,
                    reserved_regions=cur_reserved,
                    handwriting_strokes=cur_hw_strokes,
                    diagram_strokes=page_diag_strokes,
                    ruled_baselines_mm=list(ruled_baselines),
                    paper_type=cfg.paper_type,
                    draw_ruled_lines=cfg.draw_ruled_lines,
                    text_content="\n".join(cur_page_text),
                )
            )
            cur_text_blocks = []
            cur_table_blocks = []
            cur_diag_blocks = []
            cur_reserved = []
            cur_hw_strokes = []
            cur_diag_strokes = []
            cur_page_text = []
            cursor_y = y_min

        prev_src_page = ordered_blocks[0].page_number if ordered_blocks else 1

        for blk in ordered_blocks:
            # Preserve explicit PDF page breaks when user requested no pure reflow or start of new page
            if blk.page_number > prev_src_page and (cur_hw_strokes or cur_diag_strokes or cur_reserved):
                # Only force source page break if no exclude_reflow removed a diagram before this
                if not any(d.inclusion_choice == "exclude_reflow" for d in diag_map.values()):
                    _flush_page()
            prev_src_page = blk.page_number

            if blk.block_type == "table" and blk.table_id and blk.table_id in table_map:
                et = table_map[blk.table_id]
                # Synthesize structured outline-only table with cell-fitted handwriting
                rem_h = max(25.0, y_max - cursor_y)
                if rem_h < 36.0 and (cur_hw_strokes or cur_diag_strokes or cur_reserved):
                    _flush_page()
                    rem_h = usable_h
                tbl_block = self.table_synth.synthesize_extracted_table(
                    et,
                    origin_x_mm=x_min,
                    origin_y_mm=cursor_y,
                    max_width_mm=usable_w,
                    max_height_mm=min(usable_h * 0.88, rem_h),
                    profile=active_profile,
                    config=cfg,
                )
                # If table height exceeds remaining room on partially filled page, move cleanly to next page
                if tbl_block.bbox_mm.y1 > y_max and (cur_hw_strokes or cur_diag_strokes or cur_reserved):
                    _flush_page()
                    tbl_block = self.table_synth.synthesize_extracted_table(
                        et,
                        origin_x_mm=x_min,
                        origin_y_mm=cursor_y,
                        max_width_mm=usable_w,
                        max_height_mm=usable_h * 0.92,
                        profile=active_profile,
                        config=cfg,
                    )
                cur_table_blocks.append(tbl_block)
                cur_hw_strokes.extend(tbl_block.all_cell_strokes())
                if blk.text.strip():
                    cur_page_text.append(blk.text.strip())
                cursor_y = min(y_max, tbl_block.bbox_mm.y1 + cfg.paragraph_spacing_mm)
                continue

            if blk.block_type in {"text", "table"}:
                txt = blk.text.strip()
                if not txt:
                    continue
                # Synthesize this block using existing HandwritingSynthesizer with remaining height awareness
                # Snap first_baseline_mm on ruled paper to the next available ruled line >= cursor_y
                block_first_baseline = cfg.first_baseline_mm
                if cfg.paper_type == "ruled" and ruled_baselines:
                    avail_lines = [ry for ry in ruled_baselines if ry >= cursor_y + max(2.0, cfg.writing_size_mm * 0.5)]
                    if not avail_lines:
                        _flush_page()
                        avail_lines = list(ruled_baselines)
                    block_first_baseline = avail_lines[0] - cfg.baseline_alignment_offset_mm

                sub_cfg = cfg.model_copy(
                    update={
                        "margin_top_mm": cursor_y,
                        "first_baseline_mm": block_first_baseline,
                        "max_writing_height_mm": max(15.0, y_max - cursor_y),
                        "draw_ruled_lines": False,
                    }
                )
                # If remaining vertical space on current page is too small for even 1 line, flush first
                if (y_max - cursor_y) < (cfg.writing_size_mm * 1.5):
                    _flush_page()
                    sub_cfg = cfg.model_copy(update={"margin_top_mm": cursor_y})

                sub_traj = self.synthesizer.synthesize(txt, profile=active_profile, config=sub_cfg)
                if sub_traj.ml_used:
                    ml_used_any = True
                if sub_traj.quality_report:
                    last_quality_report = dict(sub_traj.quality_report)
                for w_msg in sub_traj.warnings:
                    if w_msg not in warnings:
                        warnings.append(w_msg)

                txt_kind = blk.block_kind if blk.block_kind in {"paragraph", "numbered_list", "heading"} else "paragraph"
                for pg_idx, pg in enumerate(sub_traj.pages):
                    if pg_idx > 0:
                        _flush_page()
                    if pg.strokes:
                        cur_hw_strokes.extend(pg.strokes)
                        if pg.text_blocks_data:
                            for idx_b, b_meta in enumerate(pg.text_blocks_data):
                                s0 = int(b_meta.get("start_idx", 0))
                                s1 = int(b_meta.get("end_idx", len(pg.strokes)))
                                b_strokes = pg.strokes[max(0, s0) : max(0, s1)]
                                if b_strokes:
                                    cur_text_blocks.append(
                                        DrawingTextBlock(
                                            block_kind=txt_kind,  # type: ignore[arg-type]
                                            text=str(b_meta.get("text", "")),
                                            bbox_mm=compute_strokes_bbox(b_strokes),
                                            anchor_x_mm=b_meta.get("anchor_x_mm"),
                                            anchor_y_mm=b_meta.get("anchor_y_mm"),
                                            strokes=b_strokes,
                                        )
                                    )
                        else:
                            cur_text_blocks.append(
                                DrawingTextBlock(
                                    block_kind=txt_kind,  # type: ignore[arg-type]
                                    text=pg.text_content,
                                    bbox_mm=compute_strokes_bbox(pg.strokes),
                                    anchor_x_mm=margin_l,
                                    anchor_y_mm=max(margin_t, cursor_y - cfg.writing_size_mm),
                                    strokes=pg.strokes,
                                )
                            )
                        cur_page_text.append(pg.text_content)
                        max_y = max(p.y for s in pg.strokes for p in s.points)
                        cursor_y = max_y + cfg.paragraph_spacing_mm + cfg.writing_size_mm * 0.5
                    else:
                        cursor_y += cfg.line_spacing_mm

            elif blk.block_type == "diagram" and blk.diagram_id:
                diag = diag_map.get(blk.diagram_id)
                if diag is None:
                    continue

                if diag.inclusion_choice == "exclude_reflow":
                    # Behavior C: omit diagram completely and reflow remaining content
                    continue

                # Compute proportional target mm dimensions inside usable_w x usable_h
                aspect = diag.page_bbox_pt.height / max(1.0, diag.page_bbox_pt.width)
                base_w_mm = min(usable_w * 0.96, max(45.0, diag.page_bbox_pt.width * 0.28))
                scaled_w_mm = min(usable_w, base_w_mm * diag.scale)
                scaled_h_mm = scaled_w_mm * aspect
                if scaled_h_mm > usable_h * 0.85:
                    scaled_h_mm = usable_h * 0.85
                    scaled_w_mm = scaled_h_mm / max(0.1, aspect)

                # If insufficient space remains on current page, move complete diagram to next page
                if cursor_y + scaled_h_mm > y_max and (cur_hw_strokes or cur_diag_strokes or cur_reserved):
                    _flush_page()

                diag_x0 = x_min + max(0.0, (usable_w - scaled_w_mm) * 0.5)
                diag_y0 = cursor_y
                # Clamp effective origin inside usable paper margins while honoring manual drag offset
                clamped_ox = max(x_min, min(x_max - scaled_w_mm, diag_x0 + diag.offset_x_mm))
                clamped_oy = max(y_min, min(y_max - scaled_h_mm, diag_y0 + diag.offset_y_mm))
                effective_offset_x = clamped_ox - diag_x0
                effective_offset_y = clamped_oy - diag_y0

                if diag.inclusion_choice == "exclude_reserve_space":
                    # Behavior B: leave blank reserved space, advance cursor_y
                    cur_reserved.append(
                        ReservedBlankRegion(
                            diagram_id=diag.id,
                            bbox_mm=BBox(
                                x0=clamped_ox,
                                y0=clamped_oy,
                                x1=clamped_ox + scaled_w_mm,
                                y1=clamped_oy + scaled_h_mm,
                            ),
                        )
                    )
                    cursor_y = clamped_oy + scaled_h_mm + cfg.paragraph_spacing_mm
                    continue

                # Behavior A: Include diagram -> vectorize shapes, connectors, and handwritten labels
                # Pass neutral offset copy with single scale factor to avoid double-scaling
                place_diag = diag.model_copy(
                    update={
                        "scale": 1.0,
                        "offset_x_mm": effective_offset_x,
                        "offset_y_mm": effective_offset_y,
                    }
                )
                diag_block = self.vectorizer.vectorize_diagram(
                    place_diag,
                    origin_x_mm=diag_x0,
                    origin_y_mm=diag_y0,
                    target_width_mm=scaled_w_mm,
                    target_height_mm=scaled_h_mm,
                    profile=active_profile,
                    seed=diag.diagram_seed if diag.diagram_seed != 42 else cfg.seed,
                )
                # Clamp all diagram strokes safely inside writing box
                clamped_block = self._clamp_diagram_block(diag_block, x_min, y_min, x_max, y_max)
                cur_diag_blocks.append(clamped_block)
                cur_diag_strokes.extend(clamped_block.all_strokes())
                cursor_y = min(y_max, clamped_oy + scaled_h_mm + cfg.paragraph_spacing_mm)

        if cur_hw_strokes or cur_table_blocks or cur_diag_strokes or cur_reserved or not drawing_pages:
            _flush_page()

        return DrawingDocument(
            pages=drawing_pages,
            seed=cfg.seed,
            profile_name=active_profile.name,
            ml_used=ml_used_any,
            warnings=warnings,
            quality_report=last_quality_report,
        )

    def _collect_blocks(
        self,
        document: ExtractedDocument | None,
        text_fallback: str,
        diag_map: dict[str, DetectedDiagram],
    ) -> list[DocumentContentBlock]:
        if document is not None:
            ordered: list[DocumentContentBlock] = []
            for pg in document.pages:
                if pg.content_blocks:
                    ordered.extend(pg.content_blocks)
                else:
                    if pg.text.strip():
                        ordered.append(
                            DocumentContentBlock(
                                block_type="text",
                                page_number=pg.page_number,
                                y_order=0.0,
                                text=pg.text,
                            )
                        )
                    for d in pg.diagrams:
                        ordered.append(
                            DocumentContentBlock(
                                block_type="diagram",
                                page_number=pg.page_number,
                                y_order=d.page_bbox_pt.y0,
                                diagram_id=d.id,
                            )
                        )
            if ordered:
                return ordered

        blocks: list[DocumentContentBlock] = []
        if text_fallback.strip():
            blocks.append(
                DocumentContentBlock(
                    block_type="text",
                    page_number=1,
                    y_order=0.0,
                    text=text_fallback,
                )
            )
        for d in diag_map.values():
            blocks.append(
                DocumentContentBlock(
                    block_type="diagram",
                    page_number=d.page_number,
                    y_order=d.page_bbox_pt.y0,
                    diagram_id=d.id,
                )
            )
        return blocks

    def _clamp_diagram_block(
        self,
        block: DrawingDiagramBlock,
        x_min: float,
        y_min: float,
        x_max: float,
        y_max: float,
    ) -> DrawingDiagramBlock:
        def _clamp_list(strokes: list[VectorStroke]) -> list[VectorStroke]:
            out: list[VectorStroke] = []
            for s in strokes:
                pts = [
                    s.points[i].model_copy(
                        update={
                            "x": max(x_min, min(x_max, s.points[i].x)),
                            "y": max(y_min, min(y_max, s.points[i].y)),
                        }
                    )
                    for i in range(len(s.points))
                ]
                if len(pts) >= 2:
                    out.append(s.model_copy(update={"points": pts}))
            return out

        return block.model_copy(
            update={
                "shape_strokes": _clamp_list(block.shape_strokes),
                "connector_strokes": _clamp_list(block.connector_strokes),
                "label_strokes": _clamp_list(block.label_strokes),
            }
        )
