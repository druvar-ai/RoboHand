"""Handwritten structured table synthesis (outline-only grid borders + cell-fitted handwriting)."""

from __future__ import annotations

import math
import random

from core.diagram.diagram_models import (
    BBox,
    DrawingTableBlock,
    DrawingTableCell,
    ExtractedTable,
    TableCell,
)
from core.diagram.diagram_vectorizer import _humanize_outline_stroke, optimize_stroke_order
from core.geometry.curves import clean_stroke
from core.geometry.strokes import Point2D, VectorStroke
from core.geometry.transforms import transform_stroke
from core.handwriting.profile import HandwritingProfile
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig


def _measure_word_advance(word: str, profile: HandwritingProfile, char_spacing_scale: float) -> float:
    adv = 0.0
    for ch in word:
        tpls = profile.get_templates_for_char(ch)
        adv += tpls[0].advance_width * char_spacing_scale
    return adv


def _wrap_text_to_width_mm(
    text: str,
    max_width_mm: float,
    font_h_mm: float,
    profile: HandwritingProfile,
    char_spacing_scale: float,
) -> list[str]:
    raw_lines = text.splitlines() if "\n" in text else [text]
    space_w = font_h_mm * 0.42
    lines: list[str] = []

    for raw in raw_lines:
        clean = " ".join(raw.split())
        if not clean:
            continue
        words = clean.split(" ")
        cur_words: list[str] = []
        cur_w = 0.0

        for word in words:
            ww = _measure_word_advance(word, profile, char_spacing_scale) * font_h_mm
            add_w = ww if not cur_words else (space_w + ww)
            if cur_words and (cur_w + add_w) > max_width_mm:
                lines.append(" ".join(cur_words))
                cur_words = [word]
                cur_w = ww
            else:
                cur_words.append(word)
                cur_w += add_w
        if cur_words:
            lines.append(" ".join(cur_words))
    return lines


class TableSynthesizer:
    """Renders structured tables as outline-only pen borders with fitted cell handwriting strokes."""

    def __init__(self, handwriting_synth: HandwritingSynthesizer | None = None) -> None:
        self.handwriting_synth = handwriting_synth or HandwritingSynthesizer()

    def synthesize_extracted_table(
        self,
        table: ExtractedTable,
        *,
        origin_x_mm: float,
        origin_y_mm: float,
        max_width_mm: float,
        max_height_mm: float,
        profile: HandwritingProfile,
        config: SynthesisConfig,
    ) -> DrawingTableBlock:
        """Synthesize an ExtractedTable into page millimeter DrawingTableBlock cleanly."""
        target_w = max(40.0, min(max_width_mm, max(max_width_mm * 0.96, table.bbox_pt.width * 0.34)))
        ratios = list(table.col_widths_ratio or [])
        if len(ratios) != table.cols_count or sum(ratios) <= 0:
            ratios = [1.0 / max(1, table.cols_count)] * max(1, table.cols_count)
        r_sum = sum(ratios)
        col_widths_mm = [round(target_w * (r / r_sum), 2) for r in ratios]
        col_widths_mm = [max(14.0, w) for w in col_widths_mm]
        scale_down = target_w / max(1.0, sum(col_widths_mm))
        col_widths_mm = [round(w * scale_down, 2) for w in col_widths_mm]

        cell_pad = 1.6
        base_font = max(2.6, min(4.2, config.writing_size_mm * 0.72))
        line_step = base_font * 1.48

        # Compute minimum required row heights based on wrapped lines in each cell
        row_heights_mm = [round(base_font * 2.1, 2) for _ in range(table.rows_count)]
        for cell in table.cells:
            c_w = sum(col_widths_mm[cell.col : cell.col + cell.col_span])
            inner_w = max(8.0, c_w - 2.0 * cell.padding_mm)
            wrapped = _wrap_text_to_width_mm(
                cell.text,
                inner_w,
                base_font,
                profile,
                config.humanization.letter_spacing_pct / 100.0,
            )
            needed_h = max(base_font * 2.1, len(wrapped) * line_step + 2.0 * cell.padding_mm)
            per_row_h = needed_h / max(1, cell.row_span)
            for rr in range(cell.row, min(table.rows_count, cell.row + cell.row_span)):
                row_heights_mm[rr] = max(row_heights_mm[rr], round(per_row_h, 2))

        total_h = sum(row_heights_mm)
        if total_h > max_height_mm and total_h > 10.0:
            compress = max(0.55, max_height_mm / total_h)
            row_heights_mm = [round(max(5.5, rh * compress), 2) for rh in row_heights_mm]

        seed_table = DrawingTableBlock(
            table_id=table.id,
            title=table.title,
            bbox_mm=BBox(
                x0=origin_x_mm,
                y0=origin_y_mm,
                x1=origin_x_mm + sum(col_widths_mm),
                y1=origin_y_mm + sum(row_heights_mm),
            ),
            rows_count=table.rows_count,
            cols_count=table.cols_count,
            col_widths_mm=col_widths_mm,
            row_heights_mm=row_heights_mm,
            cell_padding_mm=cell_pad,
            border_style="outline_hand_drawn",
            geometry_locked=False,
            cells=[],
            border_strokes=[],
        )

        # Map cells onto concrete bbox_mm coordinates and synthesize strokes
        xs = [origin_x_mm]
        for w in col_widths_mm:
            xs.append(xs[-1] + w)
        ys = [origin_y_mm]
        for h in row_heights_mm:
            ys.append(ys[-1] + h)

        seed_cells: list[DrawingTableCell] = []
        for cell in table.cells:
            c0, c1 = cell.col, min(table.cols_count, cell.col + cell.col_span)
            r0, r1 = cell.row, min(table.rows_count, cell.row + cell.row_span)
            cb = BBox(x0=xs[c0], y0=ys[r0], x1=xs[c1], y1=ys[r1])
            seed_cells.append(
                DrawingTableCell(
                    row=cell.row,
                    col=cell.col,
                    row_span=cell.row_span,
                    col_span=cell.col_span,
                    bbox_mm=cb,
                    text=cell.text,
                    alignment=cell.alignment,
                    is_header=cell.is_header,
                    padding_mm=cell.padding_mm,
                    offset_x_mm=cell.offset_x_mm,
                    offset_y_mm=cell.offset_y_mm,
                )
            )
        seed_table = seed_table.model_copy(update={"cells": seed_cells})
        return self.rebuild_table_geometry_and_strokes(
            seed_table,
            profile=profile,
            config=config,
        )

    def rebuild_table_geometry_and_strokes(
        self,
        table: DrawingTableBlock,
        *,
        profile: HandwritingProfile,
        config: SynthesisConfig,
    ) -> DrawingTableBlock:
        """Rebuild outline-only H/V border strokes and fit cell handwriting strictly inside cell boundaries."""
        ox, oy = table.bbox_mm.x0, table.bbox_mm.y0
        col_ws = [max(10.0, float(w)) for w in table.col_widths_mm]
        row_hs = [max(5.5, float(h)) for h in table.row_heights_mm]
        xs = [ox]
        for w in col_ws:
            xs.append(xs[-1] + w)
        ys = [oy]
        for h in row_hs:
            ys.append(ys[-1] + h)

        # Track merged-cell interiors so borders skip merged internal dividers
        occupied: dict[tuple[int, int], DrawingTableCell] = {}
        for cell in table.cells:
            for rr in range(cell.row, min(table.rows_count, cell.row + cell.row_span)):
                for cc in range(cell.col, min(table.cols_count, cell.col + cell.col_span)):
                    occupied[(rr, cc)] = cell

        rng = random.Random(config.seed + 71)
        outline_style = "precise" if table.border_style == "outline_precise" else "natural_hand_drawn"

        raw_borders: list[VectorStroke] = []
        # 1. Outer border lines (drawn cleanly end-to-end)
        # Top, Bottom, Left, Right horizontal/vertical lines
        raw_borders.append(VectorStroke(points=[Point2D(x=xs[0], y=ys[0]), Point2D(x=xs[-1], y=ys[0])], is_pen_down=True, is_diagram=True, source="diagram"))
        raw_borders.append(VectorStroke(points=[Point2D(x=xs[0], y=ys[-1]), Point2D(x=xs[-1], y=ys[-1])], is_pen_down=True, is_diagram=True, source="diagram"))
        raw_borders.append(VectorStroke(points=[Point2D(x=xs[0], y=ys[0]), Point2D(x=xs[0], y=ys[-1])], is_pen_down=True, is_diagram=True, source="diagram"))
        raw_borders.append(VectorStroke(points=[Point2D(x=xs[-1], y=ys[0]), Point2D(x=xs[-1], y=ys[-1])], is_pen_down=True, is_diagram=True, source="diagram"))

        # 2. Internal horizontal borders (splitting across merged cells only if boundary separates distinct cells)
        for r in range(1, table.rows_count):
            seg_start_x: float | None = None
            for c in range(table.cols_count):
                above = occupied.get((r - 1, c))
                below = occupied.get((r, c))
                need_line = (above is None or below is None or above is not below)
                if need_line and seg_start_x is None:
                    seg_start_x = xs[c]
                elif not need_line and seg_start_x is not None:
                    raw_borders.append(
                        VectorStroke(
                            points=[Point2D(x=seg_start_x, y=ys[r]), Point2D(x=xs[c], y=ys[r])],
                            is_pen_down=True,
                            is_diagram=True,
                            source="diagram",
                        )
                    )
                    seg_start_x = None
            if seg_start_x is not None:
                raw_borders.append(
                    VectorStroke(
                        points=[Point2D(x=seg_start_x, y=ys[r]), Point2D(x=xs[-1], y=ys[r])],
                        is_pen_down=True,
                        is_diagram=True,
                        source="diagram",
                    )
                )

        # 3. Internal vertical borders
        for c in range(1, table.cols_count):
            seg_start_y: float | None = None
            for r in range(table.rows_count):
                left_c = occupied.get((r, c - 1))
                right_c = occupied.get((r, c))
                need_line = (left_c is None or right_c is None or left_c is not right_c)
                if need_line and seg_start_y is None:
                    seg_start_y = ys[r]
                elif not need_line and seg_start_y is not None:
                    raw_borders.append(
                        VectorStroke(
                            points=[Point2D(x=xs[c], y=seg_start_y), Point2D(x=xs[c], y=ys[r])],
                            is_pen_down=True,
                            is_diagram=True,
                            source="diagram",
                        )
                    )
                    seg_start_y = None
            if seg_start_y is not None:
                raw_borders.append(
                    VectorStroke(
                        points=[Point2D(x=xs[c], y=seg_start_y), Point2D(x=xs[c], y=ys[-1])],
                        is_pen_down=True,
                        is_diagram=True,
                        source="diagram",
                    )
                )

        styled_borders = [
            _humanize_outline_stroke(st, style=outline_style, rng=rng)
            for st in raw_borders
        ]
        border_strokes = optimize_stroke_order(styled_borders)

        # 4. Fit handwritten cell text inside each cell using learned HandwritingProfile
        new_cells: list[DrawingTableCell] = []
        for cell in table.cells:
            c0 = max(0, min(table.cols_count - 1, cell.col))
            c1 = max(c0 + 1, min(table.cols_count, cell.col + cell.col_span))
            r0 = max(0, min(table.rows_count - 1, cell.row))
            r1 = max(r0 + 1, min(table.rows_count, cell.row + cell.row_span))
            cb = BBox(x0=xs[c0], y0=ys[r0], x1=xs[c1], y1=ys[r1])
            pad = max(0.8, cell.padding_mm or table.cell_padding_mm)

            strokes = self._synthesize_cell_handwriting(
                text=cell.text,
                cell_box=cb,
                padding_mm=pad,
                alignment=cell.alignment,
                offset_x_mm=cell.offset_x_mm,
                offset_y_mm=cell.offset_y_mm,
                profile=profile,
                config=config,
                rng=rng,
                is_header=cell.is_header,
            )
            new_cells.append(
                cell.model_copy(
                    update={
                        "bbox_mm": cb,
                        "strokes": strokes,
                    }
                )
            )

        return table.model_copy(
            update={
                "bbox_mm": BBox(x0=xs[0], y0=ys[0], x1=xs[-1], y1=ys[-1]),
                "col_widths_mm": col_ws,
                "row_heights_mm": row_hs,
                "cells": new_cells,
                "border_strokes": border_strokes,
            }
        )

    def _synthesize_cell_handwriting(
        self,
        *,
        text: str,
        cell_box: BBox,
        padding_mm: float,
        alignment: str,
        offset_x_mm: float,
        offset_y_mm: float,
        profile: HandwritingProfile,
        config: SynthesisConfig,
        rng: random.Random,
        is_header: bool,
    ) -> list[VectorStroke]:
        clean = text.strip()
        if not clean:
            return []

        ix0 = cell_box.x0 + padding_mm
        iy0 = cell_box.y0 + padding_mm
        ix1 = max(ix0 + 4.0, cell_box.x1 - padding_mm)
        iy1 = max(iy0 + 3.0, cell_box.y1 - padding_mm)
        inner_w = ix1 - ix0
        inner_h = iy1 - iy0

        hum = config.humanization
        letter_scale = hum.letter_spacing_pct / 100.0
        slant = profile.features.slant_angle_deg * 0.65 + hum.slant_adjustment_deg

        # Iteratively shrink font size smoothly if wrapped text overflows cell height
        font_h = max(2.2, min(4.2, config.writing_size_mm * (0.76 if is_header else 0.72)))
        lines: list[str] = []
        for _ in range(8):
            lines = _wrap_text_to_width_mm(clean, inner_w, font_h, profile, letter_scale)
            line_step = font_h * 1.42
            req_h = max(font_h, len(lines) * line_step)
            if req_h <= inner_h + 0.2 or font_h <= 1.7:
                break
            font_h = max(1.65, font_h * 0.85)

        line_step = font_h * 1.38
        max_lines = max(1, int(math.floor((inner_h + 0.3) / max(1.5, line_step))))
        lines = lines[:max_lines]

        total_text_h = len(lines) * line_step
        start_baseline = iy0 + font_h * 0.88 + max(0.0, (inner_h - total_text_h) * 0.35) + offset_y_mm

        out_strokes: list[VectorStroke] = []
        for l_idx, line_str in enumerate(lines):
            base_y = min(iy1 - 0.3, start_baseline + l_idx * line_step)
            line_w = (
                _measure_word_advance(line_str.replace(" ", ""), profile, letter_scale) * font_h
                + line_str.count(" ") * font_h * 0.42
            )
            if alignment == "center":
                cursor_x = ix0 + max(0.0, (inner_w - line_w) * 0.5) + offset_x_mm
            elif alignment == "right":
                cursor_x = ix0 + max(0.0, inner_w - line_w) + offset_x_mm
            else:
                cursor_x = ix0 + offset_x_mm

            for ch in line_str:
                if ch == " ":
                    cursor_x += font_h * 0.42
                    continue
                tpl = rng.choice(profile.get_templates_for_char(ch))
                use_slant = 0.0 if tpl.source == "extracted" else slant
                st_src = "extracted" if tpl.source == "extracted" else "parametric_fallback"
                for st in tpl.strokes:
                    ts = transform_stroke(
                        st,
                        scale_x=font_h,
                        scale_y=font_h,
                        slant_deg=use_slant,
                        translate_x=cursor_x,
                        translate_y=base_y + rng.uniform(-0.08, 0.08),
                    )
                    # Strictly clamp strokes inside cell borders (never cross cell dividers)
                    pts = [
                        Point2D(
                            x=max(cell_box.x0 + 0.35, min(cell_box.x1 - 0.35, pt.x)),
                            y=max(cell_box.y0 + 0.35, min(cell_box.y1 - 0.35, pt.y)),
                        )
                        for pt in ts.points
                    ]
                    cleaned = clean_stroke(
                        VectorStroke(points=pts, is_pen_down=True, is_inferred=True, is_diagram=False, source=st_src),
                        min_distance=0.02,
                    )
                    if cleaned is not None:
                        out_strokes.append(cleaned)
                cursor_x += tpl.advance_width * letter_scale * font_h

        return out_strokes

    def rebuild_single_cell_handwriting(
        self,
        table: DrawingTableBlock,
        *,
        row: int,
        col: int,
        new_text: str,
        profile: HandwritingProfile,
        config: SynthesisConfig,
    ) -> DrawingTableBlock:
        """Incrementally regenerate handwriting strokes for ONE cell without altering borders or sibling cells."""
        rng = random.Random(config.seed + 71 + row * 17 + col)
        new_cells: list[DrawingTableCell] = []
        target_found = False
        for cell in table.cells:
            if cell.row == row and cell.col == col:
                target_found = True
                pad = max(0.8, cell.padding_mm or table.cell_padding_mm)
                strokes = self._synthesize_cell_handwriting(
                    text=new_text,
                    cell_box=cell.bbox_mm,
                    padding_mm=pad,
                    alignment=cell.alignment,
                    offset_x_mm=cell.offset_x_mm,
                    offset_y_mm=cell.offset_y_mm,
                    profile=profile,
                    config=config,
                    rng=rng,
                    is_header=cell.is_header,
                )
                new_cells.append(cell.model_copy(update={"text": new_text, "strokes": strokes}))
            else:
                new_cells.append(cell)
        if not target_found:
            return table
        return table.model_copy(update={"cells": new_cells})

    def merge_cells(
        self,
        table: DrawingTableBlock,
        *,
        r0: int,
        c0: int,
        r1: int,
        c1: int,
        profile: HandwritingProfile,
        config: SynthesisConfig,
    ) -> DrawingTableBlock:
        """Merge rectangular cell range [r0..r1, c0..c1] into one spanned cell and rebuild borders & strokes."""
        r_lo, r_hi = max(0, min(r0, r1)), min(table.rows_count - 1, max(r0, r1))
        c_lo, c_hi = max(0, min(c0, c1)), min(table.cols_count - 1, max(c0, c1))
        if r_lo == r_hi and c_lo == c_hi:
            return table

        merged_texts: list[str] = []
        remaining: list[DrawingTableCell] = []
        anchor_cell: DrawingTableCell | None = None
        for cell in table.cells:
            in_range = (
                r_lo <= cell.row <= r_hi
                and c_lo <= cell.col <= c_hi
            )
            if in_range:
                if cell.text.strip():
                    merged_texts.append(cell.text.strip())
                if cell.row == r_lo and cell.col == c_lo:
                    anchor_cell = cell
            else:
                remaining.append(cell)

        if anchor_cell is None:
            ox, oy = table.bbox_mm.x0, table.bbox_mm.y0
            anchor_cell = DrawingTableCell(
                row=r_lo,
                col=c_lo,
                bbox_mm=BBox(x0=ox, y0=oy, x1=ox + 20.0, y1=oy + 8.0),
                padding_mm=table.cell_padding_mm,
            )

        merged_cell = anchor_cell.model_copy(
            update={
                "row": r_lo,
                "col": c_lo,
                "row_span": (r_hi - r_lo) + 1,
                "col_span": (c_hi - c_lo) + 1,
                "text": " ".join(merged_texts),
            }
        )
        remaining.append(merged_cell)
        updated = table.model_copy(update={"cells": remaining})
        return self.rebuild_table_geometry_and_strokes(updated, profile=profile, config=config)

    def split_cell(
        self,
        table: DrawingTableBlock,
        *,
        row: int,
        col: int,
        profile: HandwritingProfile,
        config: SynthesisConfig,
    ) -> DrawingTableBlock:
        """Split a merged cell at (row, col) back into 1x1 grid cells preserving anchor text."""
        target = next((c for c in table.cells if c.row == row and c.col == col), None)
        if target is None or (target.row_span <= 1 and target.col_span <= 1):
            return table

        new_cells: list[DrawingTableCell] = [c for c in table.cells if not (c.row == row and c.col == col)]
        for rr in range(target.row, min(table.rows_count, target.row + target.row_span)):
            for cc in range(target.col, min(table.cols_count, target.col + target.col_span)):
                txt = target.text if (rr == target.row and cc == target.col) else ""
                new_cells.append(
                    DrawingTableCell(
                        row=rr,
                        col=cc,
                        row_span=1,
                        col_span=1,
                        bbox_mm=target.bbox_mm.model_copy(),
                        text=txt,
                        alignment=target.alignment,
                        is_header=target.is_header and rr == target.row,
                        padding_mm=target.padding_mm,
                    )
                )
        updated = table.model_copy(update={"cells": new_cells})
        return self.rebuild_table_geometry_and_strokes(updated, profile=profile, config=config)
