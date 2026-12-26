"""Multi-pass notebook Y-axis partitioning, coordinate transformation, and checkpoint planner."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from core.geometry.strokes import DocumentTrajectories, PageTrajectories, Point2D, VectorStroke
from core.printer.machine_profile import MachineProfile

DEFAULT_REPOSITION_MESSAGE = "Y-axis writing region completed. Reposition your notebook."

DEFAULT_REPOSITION_INSTRUCTIONS: list[str] = [
    "1. Move the notebook upward.",
    "2. Align the lower plate edge with the lower notebook edge.",
    "3. Secure the notebook.",
    "4. Verify alignment marks.",
    "5. Press Resume when ready.",
]


class RepositionCheckpoint(BaseModel):
    """Pause checkpoint displayed between physical notebook repositioning passes."""

    after_pass_number: int = Field(ge=1)
    before_pass_number: int = Field(ge=2)
    title: str = DEFAULT_REPOSITION_MESSAGE
    instructions: list[str] = Field(default_factory=lambda: list(DEFAULT_REPOSITION_INSTRUCTIONS))
    settling_delay_s: float = Field(default=2.0, ge=0.0, le=30.0)
    auto_resume: bool = False  # Always False: user must explicitly confirm Resume
    pause_command: Literal["SINGLE_FILE", "M0", "M25", "SEPARATE_FILES"] = "SINGLE_FILE"
    recommended_shift_y_mm: float = 0.0
    registration_mark_y_mm: float = 0.0


class PassSegmentPlan(BaseModel):
    """One executable printer pass covering a bounded sub-region of a physical notebook page."""

    page_index: int = Field(ge=0)
    pass_index: int = Field(ge=0)
    total_passes_on_page: int = Field(ge=1)
    doc_y_start_mm: float = Field(ge=0.0)
    doc_y_end_mm: float = Field(gt=0.0)
    overlap_band_mm: tuple[float, float] = (0.0, 0.0)
    paper_to_plate_shift_y_mm: float = 0.0
    local_origin_x_mm: float
    local_origin_y_mm: float
    registration_marks_mm: list[tuple[float, float]] = Field(default_factory=list)
    original_stroke_indices: list[int] = Field(default_factory=list)
    local_page: PageTrajectories


class MultiPassDocumentPlan(BaseModel):
    """Complete multi-pass execution plan across all pages of a DocumentTrajectories."""

    requires_multipass: bool = False
    passes: list[PassSegmentPlan] = Field(default_factory=list)
    checkpoints: list[RepositionCheckpoint] = Field(default_factory=list)
    usable_travel_x_mm: float = 200.0
    usable_travel_y_mm: float = 200.0
    total_source_strokes: int = 0
    total_planned_strokes: int = 0
    warnings: list[str] = Field(default_factory=list)


def _group_atomic_elements(
    strokes: list[VectorStroke],
    diagram_boxes_mm: list[tuple[float, float, float, float]] | None = None,
    *,
    axis: Literal["x", "y"] = "y",
) -> list[tuple[float, float, list[int]]]:
    """Group strokes into atomic elements (lines/diagrams) so words or boxes are never sliced at pass splits.

    Returns sorted list of `(min_coord, max_coord, stroke_indices)` partitioning `0..len(strokes)-1` cleanly.
    """
    if not strokes:
        return []

    diag_buckets: dict[int, list[int]] = {}
    word_buckets: dict[str, list[int]] = {}
    free_strokes: list[tuple[float, float, int]] = []

    for idx, st in enumerate(strokes):
        sx0, sy0, sx1, sy1 = st.bounding_box()
        assigned_diag = False
        if getattr(st, "is_diagram", False) and diagram_boxes_mm:
            cx, cy = (sx0 + sx1) * 0.5, (sy0 + sy1) * 0.5
            for d_idx, (dx0, dy0, dx1, dy1) in enumerate(diagram_boxes_mm):
                if (dx0 - 2.0 <= cx <= dx1 + 2.0) and (dy0 - 2.0 <= cy <= dy1 + 2.0):
                    diag_buckets.setdefault(d_idx, []).append(idx)
                    assigned_diag = True
                    break
        if assigned_diag:
            continue
        wid = None if getattr(st, "is_diagram", False) else getattr(st, "word_id", None)
        if wid is not None:
            word_buckets.setdefault(str(wid), []).append(idx)
        else:
            c0, c1 = (sx0, sx1) if axis == "x" else (sy0, sy1)
            free_strokes.append((c0, c1, idx))

    groups: list[tuple[float, float, list[int]]] = []

    # Diagram blocks stay whole unless taller than a full printer travel span (handled cleanly if needed)
    for d_idx, idxs in diag_buckets.items():
        if axis == "x":
            cs0 = [strokes[i].bounding_box()[0] for i in idxs]
            cs1 = [strokes[i].bounding_box()[2] for i in idxs]
        else:
            cs0 = [strokes[i].bounding_box()[1] for i in idxs]
            cs1 = [strokes[i].bounding_box()[3] for i in idxs]
        groups.append((min(cs0), max(cs1), idxs))

    # Keep every stroke sharing a source word_id together atomically so dots/crossbars/descenders
    # (e.g. inside 'significance') can NEVER be split across pass boundaries.
    for _wid, idxs in word_buckets.items():
        if axis == "x":
            cs0 = [strokes[i].bounding_box()[0] for i in idxs]
            cs1 = [strokes[i].bounding_box()[2] for i in idxs]
        else:
            cs0 = [strokes[i].bounding_box()[1] for i in idxs]
            cs1 = [strokes[i].bounding_box()[3] for i in idxs]
        groups.append((min(cs0), max(cs1), idxs))

    # Cluster nearby handwriting/free strokes belonging to the same visual row (within 2.2mm center)
    free_strokes.sort(key=lambda item: (item[0] + item[1]) * 0.5)
    for c0, c1, idx in free_strokes:
        center = (c0 + c1) * 0.5
        if groups and not getattr(strokes[groups[-1][2][0]], "is_diagram", False):
            prev_min, prev_max, prev_idxs = groups[-1]
            prev_center = (prev_min + prev_max) * 0.5
            if abs(center - prev_center) <= 2.2 and (max(prev_max, c1) - min(prev_min, c0)) <= 18.0:
                prev_idxs.append(idx)
                groups[-1] = (min(prev_min, c0), max(prev_max, c1), prev_idxs)
                continue
        groups.append((c0, c1, [idx]))

    groups.sort(key=lambda g: (g[0], g[1]))
    return groups


def _shift_stroke_axis(
    stroke: VectorStroke,
    offset_mm: float,
    *,
    axis: Literal["x", "y"] = "y",
    max_coord_mm: float | None = None,
) -> VectorStroke:
    def _clamp(val: float) -> float:
        shifted = round(val - offset_mm, 4)
        if max_coord_mm is not None:
            shifted = max(0.0, min(round(max_coord_mm, 4), shifted))
        return shifted

    return VectorStroke(
        points=[
            Point2D(x=_clamp(p.x), y=p.y) if axis == "x" else Point2D(x=p.x, y=_clamp(p.y))
            for p in stroke.points
        ],
        is_pen_down=stroke.is_pen_down,
        is_inferred=stroke.is_inferred,
        is_diagram=stroke.is_diagram,
        word_id=stroke.word_id,
        source=stroke.source,
    )


def build_multipass_plan(
    trajectories: DocumentTrajectories,
    machine: MachineProfile,
    *,
    orientation: Literal["portrait", "landscape"] = "portrait",
    diagram_boxes_by_page: dict[int, list[tuple[float, float, float, float]]] | None = None,
) -> MultiPassDocumentPlan:
    """Partition multi-page notebook trajectories into safe printer passes with exact coordinate transforms."""
    ux0, uy0, ux1, uy1 = machine.effective_usable_bounds()
    span_x = max(10.0, ux1 - ux0)
    span_y = max(10.0, uy1 - uy0)

    overlap_cfg = min(float(machine.multipass_overlap_mm), span_y * 0.25)
    pause_cmd: Literal["SINGLE_FILE", "M0", "M25", "SEPARATE_FILES"] = (
        machine.pause_command
        if (machine.pause_firmware_verified and machine.pause_command in {"M0", "M25"})
        else "SINGLE_FILE"
    )

    all_passes: list[PassSegmentPlan] = []
    checkpoints: list[RepositionCheckpoint] = []
    warnings: list[str] = []
    any_multipass = False
    total_src_strokes = 0
    total_planned_strokes = 0

    for page in trajectories.pages:
        total_src_strokes += len(page.strokes)
        pw, ph = page.width_mm, page.height_mm
        needs_mp, _, mp_msg = machine.requires_multipass(pw, ph, orientation)

        # Single pass case: keep exact physical pen-bed coordinates cleanly
        if not needs_mp:
            local_ox = machine.origin_x_mm + machine.paper_start_x_mm
            local_oy = machine.origin_y_mm + machine.paper_start_y_mm
            p_plan = PassSegmentPlan(
                page_index=page.page_index,
                pass_index=0,
                total_passes_on_page=1,
                doc_y_start_mm=0.0,
                doc_y_end_mm=ph,
                overlap_band_mm=(0.0, 0.0),
                paper_to_plate_shift_y_mm=0.0,
                local_origin_x_mm=round(local_ox, 2),
                local_origin_y_mm=round(local_oy, 2),
                registration_marks_mm=[],
                original_stroke_indices=list(range(len(page.strokes))),
                local_page=page.model_copy(deep=True),
            )
            all_passes.append(p_plan)
            total_planned_strokes += len(page.strokes)
            continue

        any_multipass = True
        slice_axis: Literal["x", "y"] = "x" if orientation == "landscape" else "y"
        axis_len = pw if slice_axis == "x" else ph
        cross_len = ph if slice_axis == "x" else pw
        diag_boxes = (diagram_boxes_by_page or {}).get(page.page_index, [])
        groups = _group_atomic_elements(page.strokes, diag_boxes, axis=slice_axis)

        # If a single diagram element is taller than `span_y - 4.0`, split its sub-strokes individually
        expanded_groups: list[tuple[float, float, list[int]]] = []
        for gmin, gmax, idxs in groups:
            if (gmax - gmin) > (span_y - 4.0) and len(idxs) > 1:
                for i in idxs:
                    bb = page.strokes[i].bounding_box()
                    c0, c1 = (bb[0], bb[2]) if slice_axis == "x" else (bb[1], bb[3])
                    expanded_groups.append((c0, c1, [i]))
            else:
                expanded_groups.append((gmin, gmax, idxs))
        expanded_groups.sort(key=lambda g: (g[0], g[1]))

        # Partition groups strictly across passes without splitting inside an element or duplicating paths
        page_passes_raw: list[tuple[float, float, list[int]]] = []
        win_start = 0.0
        remaining_groups = list(expanded_groups)

        # Keep Pass 1 aligned to upper plate edge + calibrated top_edge_alignment_y_mm
        win_limit = min(axis_len, span_y - max(0.0, machine.top_edge_alignment_y_mm))

        while remaining_groups or not page_passes_raw:
            pass_end = min(axis_len, win_start + span_y)
            if not page_passes_raw:
                pass_end = min(axis_len, win_limit)

            chosen_idxs: list[int] = []
            next_remaining: list[tuple[float, float, list[int]]] = []
            next_start_candidate: float | None = None

            for gmin, gmax, idxs in remaining_groups:
                if gmax <= pass_end - 0.01 and gmin >= win_start - 0.01:
                    chosen_idxs.extend(idxs)
                elif pass_end >= axis_len - 0.05 and gmax <= axis_len + 0.5:
                    chosen_idxs.extend(idxs)
                else:
                    next_remaining.append((gmin, gmax, idxs))
                    if next_start_candidate is None:
                        next_start_candidate = gmin

            actual_end = pass_end
            if chosen_idxs:
                max_drawn = max(
                    (page.strokes[i].bounding_box()[2] if slice_axis == "x" else page.strokes[i].bounding_box()[3])
                    for i in chosen_idxs
                )
                actual_end = min(pass_end, max(win_start + 10.0, max_drawn + 2.0))

            page_passes_raw.append((win_start, min(axis_len, win_start + span_y), chosen_idxs))
            if not next_remaining:
                break

            # Advance window to cover next remaining element completely, honoring overlap + lower-edge alignment
            safe_jump = max(
                actual_end - overlap_cfg,
                win_start + 15.0,
            )
            if next_start_candidate is not None:
                win_start = min(safe_jump, max(0.0, next_start_candidate - 2.0))
            else:
                win_start = safe_jump
            # Snap final pass cleanly so lower edge sits inside calibrated travel
            if axis_len - win_start <= span_y:
                win_start = max(
                    0.0,
                    min(win_start, axis_len - span_y + machine.bottom_edge_alignment_y_mm),
                )
            remaining_groups = next_remaining

            if len(page_passes_raw) >= 12:
                # Safety guard against degenerate infinite loops on tiny travel spans
                leftover_idxs = [i for _, _, gidxs in remaining_groups for i in gidxs]
                if leftover_idxs:
                    page_passes_raw[-1][2].extend(leftover_idxs)
                warnings.append("Pass count reached safety cap (12); remaining strokes appended to final pass.")
                break

        total_p = len(page_passes_raw)
        # Fit pass X/Y origin so transformed nozzle carriage (pen - offset) stays strictly inside [ux0..ux1, uy0..uy1]
        fit_ox = max(
            ux0 + machine.pen_offset_x_mm,
            min(
                machine.origin_x_mm + machine.paper_start_x_mm,
                ux1 - min(cross_len, span_x) + machine.pen_offset_x_mm,
            ),
        )
        fit_oy = uy0 + machine.pen_offset_y_mm

        for p_idx, (w_start, w_end, idxs) in enumerate(page_passes_raw):
            local_span = round(max(10.0, min(span_y, w_end - w_start)), 3)
            shifted_strokes = [
                _shift_stroke_axis(page.strokes[i], w_start, axis=slice_axis, max_coord_mm=local_span)
                for i in sorted(idxs)
            ]
            if slice_axis == "x":
                local_w, local_h = local_span, ph
                local_rules = list(page.ruled_baselines_mm)
                m_left = max(0.0, page.margin_left_mm - w_start)
                m_right = max(0.0, page.margin_right_mm - (pw - (w_start + local_span)))
                m_top = page.margin_top_mm
                m_bottom = page.margin_bottom_mm
            else:
                local_w, local_h = pw, local_span
                local_rules = [
                    round(ry - w_start, 3)
                    for ry in page.ruled_baselines_mm
                    if w_start <= ry <= w_start + local_span
                ]
                m_left = page.margin_left_mm
                m_right = page.margin_right_mm
                m_top = max(0.0, page.margin_top_mm - w_start)
                m_bottom = max(0.0, page.margin_bottom_mm - (ph - (w_start + local_span)))

            local_pg = PageTrajectories(
                page_index=page.page_index,
                width_mm=round(local_w, 3),
                height_mm=round(local_h, 3),
                margin_left_mm=m_left,
                margin_top_mm=m_top,
                margin_right_mm=m_right,
                margin_bottom_mm=m_bottom,
                strokes=shifted_strokes,
                ruled_baselines_mm=local_rules,
                paper_type=page.paper_type,
                text_content=page.text_content,
            )

            ov_band = (
                (round(w_start, 2), round(page_passes_raw[p_idx - 1][1], 2))
                if p_idx > 0
                else (0.0, 0.0)
            )
            reg_y = round(w_end if p_idx < total_p - 1 else w_start, 2)
            reg_marks = [
                (round(max(2.0, page.margin_left_mm * 0.5), 2), reg_y),
                (round(pw - max(2.0, page.margin_right_mm * 0.5), 2), reg_y),
            ]
            shift_y = round(w_start + machine.repositioning_offset_y_mm, 2)

            all_passes.append(
                PassSegmentPlan(
                    page_index=page.page_index,
                    pass_index=p_idx,
                    total_passes_on_page=total_p,
                    doc_y_start_mm=round(w_start, 2),
                    doc_y_end_mm=round(w_start + local_span, 2),
                    overlap_band_mm=ov_band,
                    paper_to_plate_shift_y_mm=shift_y,
                    local_origin_x_mm=round(fit_ox, 2),
                    local_origin_y_mm=round(fit_oy, 2),
                    registration_marks_mm=reg_marks,
                    original_stroke_indices=sorted(idxs),
                    local_page=local_pg,
                )
            )
            total_planned_strokes += len(idxs)

            if p_idx < total_p - 1:
                next_shift = round(page_passes_raw[p_idx + 1][0] + machine.repositioning_offset_y_mm, 2)
                checkpoints.append(
                    RepositionCheckpoint(
                        after_pass_number=p_idx + 1,
                        before_pass_number=p_idx + 2,
                        settling_delay_s=machine.pause_settling_delay_s,
                        auto_resume=False,
                        pause_command=pause_cmd,
                        recommended_shift_y_mm=next_shift,
                        registration_mark_y_mm=reg_y,
                    )
                )

    if total_planned_strokes != total_src_strokes:
        warnings.append(
            f"Pass stroke count mismatch ({total_planned_strokes} planned vs {total_src_strokes} source)."
        )

    return MultiPassDocumentPlan(
        requires_multipass=any_multipass,
        passes=all_passes,
        checkpoints=checkpoints,
        usable_travel_x_mm=round(span_x, 2),
        usable_travel_y_mm=round(span_y, 2),
        total_source_strokes=total_src_strokes,
        total_planned_strokes=total_planned_strokes,
        warnings=warnings,
    )
