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
    pause_command: Literal["SEPARATE_FILES", "M0", "M25"] = "SEPARATE_FILES"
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
) -> list[tuple[float, float, list[int]]]:
    """Group strokes into atomic elements (lines/diagrams) so words or boxes are never sliced at pass splits.

    Returns sorted list of `(min_y, max_y, stroke_indices)` partitioning `0..len(strokes)-1` cleanly.
    """
    if not strokes:
        return []

    diag_buckets: dict[int, list[int]] = {}
    free_strokes: list[tuple[float, float, int]] = []

    for idx, st in enumerate(strokes):
        _, sy0, _, sy1 = st.bounding_box()
        assigned_diag = False
        if getattr(st, "is_diagram", False) and diagram_boxes_mm:
            sx0, _, sx1, _ = st.bounding_box()
            cx, cy = (sx0 + sx1) * 0.5, (sy0 + sy1) * 0.5
            for d_idx, (dx0, dy0, dx1, dy1) in enumerate(diagram_boxes_mm):
                if (dx0 - 2.0 <= cx <= dx1 + 2.0) and (dy0 - 2.0 <= cy <= dy1 + 2.0):
                    diag_buckets.setdefault(d_idx, []).append(idx)
                    assigned_diag = True
                    break
        if not assigned_diag:
            free_strokes.append((sy0, sy1, idx))

    groups: list[tuple[float, float, list[int]]] = []

    # Diagram blocks stay whole unless taller than a full printer travel span (handled cleanly if needed)
    for d_idx, idxs in diag_buckets.items():
        ys0 = [strokes[i].bounding_box()[1] for i in idxs]
        ys1 = [strokes[i].bounding_box()[3] for i in idxs]
        groups.append((min(ys0), max(ys1), idxs))

    # Cluster nearby handwriting/free strokes belonging to the same visual row (within 2.2mm center Y)
    free_strokes.sort(key=lambda item: (item[0] + item[1]) * 0.5)
    for sy0, sy1, idx in free_strokes:
        cy = (sy0 + sy1) * 0.5
        if groups and not getattr(strokes[groups[-1][2][0]], "is_diagram", False):
            prev_min, prev_max, prev_idxs = groups[-1]
            prev_cy = (prev_min + prev_max) * 0.5
            if abs(cy - prev_cy) <= 2.2 and (max(prev_max, sy1) - min(prev_min, sy0)) <= 18.0:
                prev_idxs.append(idx)
                groups[-1] = (min(prev_min, sy0), max(prev_max, sy1), prev_idxs)
                continue
        groups.append((sy0, sy1, [idx]))

    groups.sort(key=lambda g: (g[0], g[1]))
    return groups


def _shift_stroke_y(
    stroke: VectorStroke,
    offset_y_mm: float,
    max_y_mm: float | None = None,
) -> VectorStroke:
    def _clamp_y(y_val: float) -> float:
        shifted = round(y_val - offset_y_mm, 4)
        if max_y_mm is not None:
            shifted = max(0.0, min(round(max_y_mm, 4), shifted))
        return shifted

    return VectorStroke(
        points=[Point2D(x=p.x, y=_clamp_y(p.y)) for p in stroke.points],
        is_pen_down=stroke.is_pen_down,
        is_inferred=stroke.is_inferred,
        is_diagram=stroke.is_diagram,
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
    pause_cmd: Literal["SEPARATE_FILES", "M0", "M25"] = (
        machine.pause_command if machine.pause_firmware_verified else "SEPARATE_FILES"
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

        # Single pass case: keep exact coordinates cleanly bounded within usable origin
        if not needs_mp:
            local_ox = max(ux0, min(machine.origin_x_mm + machine.paper_start_x_mm, ux1 - min(pw, span_x)))
            local_oy = max(uy0, min(machine.origin_y_mm + machine.paper_start_y_mm, uy1 - min(ph, span_y)))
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
        diag_boxes = (diagram_boxes_by_page or {}).get(page.page_index, [])
        groups = _group_atomic_elements(page.strokes, diag_boxes)

        # If a single diagram element is taller than `span_y - 4.0`, split its sub-strokes individually
        expanded_groups: list[tuple[float, float, list[int]]] = []
        for gmin, gmax, idxs in groups:
            if (gmax - gmin) > (span_y - 4.0) and len(idxs) > 1:
                for i in idxs:
                    _, sy0, _, sy1 = page.strokes[i].bounding_box()
                    expanded_groups.append((sy0, sy1, [i]))
            else:
                expanded_groups.append((gmin, gmax, idxs))
        expanded_groups.sort(key=lambda g: (g[0], g[1]))

        # Partition groups strictly across passes without splitting inside an element or duplicating paths
        page_passes_raw: list[tuple[float, float, list[int]]] = []
        win_start = 0.0
        remaining_groups = list(expanded_groups)

        # Keep Pass 1 aligned to upper plate edge + calibrated top_edge_alignment_y_mm
        win_limit = min(ph, span_y - max(0.0, machine.top_edge_alignment_y_mm))

        while remaining_groups or not page_passes_raw:
            pass_end = min(ph, win_start + span_y)
            if not page_passes_raw:
                pass_end = min(ph, win_limit)

            chosen_idxs: list[int] = []
            next_remaining: list[tuple[float, float, list[int]]] = []
            next_start_candidate: float | None = None

            for gmin, gmax, idxs in remaining_groups:
                if gmax <= pass_end - 0.01 and gmin >= win_start - 0.01:
                    chosen_idxs.extend(idxs)
                elif pass_end >= ph - 0.05 and gmax <= ph + 0.5:
                    chosen_idxs.extend(idxs)
                else:
                    next_remaining.append((gmin, gmax, idxs))
                    if next_start_candidate is None:
                        next_start_candidate = gmin

            actual_end = pass_end
            if chosen_idxs:
                max_drawn_y = max(page.strokes[i].bounding_box()[3] for i in chosen_idxs)
                actual_end = min(pass_end, max(win_start + 10.0, max_drawn_y + 2.0))

            page_passes_raw.append((win_start, min(ph, win_start + span_y), chosen_idxs))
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
            # Snap final pass cleanly so lower notebook edge sits inside calibrated travel
            if ph - win_start <= span_y:
                win_start = max(
                    0.0,
                    min(win_start, ph - span_y + machine.bottom_edge_alignment_y_mm),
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
        # Fit pass X origin strictly inside [ux0, ux1] so valid handwriting stays in bounds
        fit_ox = max(
            ux0 - machine.pen_offset_x_mm,
            min(machine.origin_x_mm + machine.paper_start_x_mm, ux1 - min(pw, span_x) - machine.pen_offset_x_mm),
        )
        fit_oy = uy0 - machine.pen_offset_y_mm

        for p_idx, (w_start, w_end, idxs) in enumerate(page_passes_raw):
            local_h = round(max(10.0, min(span_y, w_end - w_start)), 3)
            shifted_strokes = [
                _shift_stroke_y(page.strokes[i], w_start, max_y_mm=local_h)
                for i in sorted(idxs)
            ]
            # Keep ruled baselines appearing in this pass shifted to local coordinates too
            local_rules = [
                round(ry - w_start, 3)
                for ry in page.ruled_baselines_mm
                if w_start <= ry <= w_start + local_h
            ]
            local_pg = PageTrajectories(
                page_index=page.page_index,
                width_mm=pw,
                height_mm=round(local_h, 3),
                margin_left_mm=page.margin_left_mm,
                margin_top_mm=max(0.0, page.margin_top_mm - w_start),
                margin_right_mm=page.margin_right_mm,
                margin_bottom_mm=max(0.0, page.margin_bottom_mm - (ph - (w_start + local_h))),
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
                    doc_y_end_mm=round(w_start + local_h, 2),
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
