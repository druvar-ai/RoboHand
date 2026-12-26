"""Shared trajectory generation and validation helpers for HandWrite Studio UI pages."""

from __future__ import annotations

from app.container import ServiceContainer
from core.diagram.diagram_models import DrawingDocument
from core.document.text_sync import reconcile_extracted_document_text
from core.geometry.strokes import DocumentTrajectories
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig


def build_synthesis_config_from_state(container: ServiceContainer) -> SynthesisConfig:
    """Create a SynthesisConfig synchronized with ActiveProjectState.page_config."""
    st = container.active_state
    cfg = SynthesisConfig.from_page_config(st.page_config, base=st.synthesis_config)
    st.synthesis_config = cfg
    st.gcode_config.orientation = st.page_config.orientation
    st.gcode_config.book_thickness_mm = st.page_config.book_thickness_mm
    st.gcode_config.page_turn_thickness_delta_mm = st.page_config.page_turn_thickness_delta_mm
    st.gcode_config.per_page_thickness_mm = dict(st.page_config.per_page_thickness_mm)
    return cfg


def check_printer_bed_warning(
    container: ServiceContainer,
    page_config: PageConfig,
    *,
    include_calibration_notice: bool = True,
) -> str:
    """Return an informative fit/repositioning notice comparing configured sheet to printer travel."""
    machine = container.active_state.active_machine
    if machine is None:
        return ""
    pw, ph = page_config.effective_dimensions()
    usable_x0, usable_y0, usable_x1, usable_y1 = machine.effective_usable_bounds()
    bed_w = usable_x1 - usable_x0
    bed_h = usable_y1 - usable_y0
    needs_mp, pass_cnt, mp_msg = machine.requires_multipass(pw, ph, page_config.orientation)
    cal_status = (
        ""
        if (machine.is_calibrated or not include_calibration_notice)
        else "Machine calibration incomplete (using nominal bounds). "
    )
    if needs_mp:
        return (
            f"{cal_status}Notebook ({pw:.1f} × {ph:.1f} mm) exceeds single-pass Y travel ({bed_h:.1f} mm). "
            f"Multi-pass enabled: {pass_cnt} Y-axis passes with repositioning pause."
        )
    if pw > bed_w + 0.1 or ph > bed_h + 0.1:
        return (
            f"{cal_status}Paper ({pw:.1f} × {ph:.1f} mm) exceeds active usable bed travel ({bed_w:.1f} × {bed_h:.1f} mm)."
        )
    return cal_status.strip()


def generate_trajectories_sync(
    container: ServiceContainer,
    *,
    text_override: str | None = None,
) -> tuple[DrawingDocument | None, DocumentTrajectories]:
    """Synthesize vector handwriting (and unified diagram layout if diagrams exist)."""
    st = container.active_state
    text = text_override if text_override is not None else st.document_text
    if text_override is not None:
        st.document_text = text_override
    cfg = build_synthesis_config_from_state(container)
    profile = st.active_profile
    extracted_doc = st.extracted_document
    diagrams = st.detected_diagrams

    norm_text = text.replace("\r\n", "\n").replace("\r", "\n")
    has_tables = bool(extracted_doc is not None and extracted_doc.all_tables())
    has_structured_doc = extracted_doc is not None and (
        has_tables or any(pg.content_blocks for pg in extracted_doc.pages)
    )

    if extracted_doc is not None:
        norm_extracted = extracted_doc.full_text.replace("\r\n", "\n").replace("\r", "\n")
        if norm_extracted != norm_text:
            # User edited/deleted text relative to the original imported document.
            # Reconcile prose strictly from the committed text so stale imported
            # content_blocks or pg.text can NEVER reappear during generation.
            extracted_doc = reconcile_extracted_document_text(extracted_doc, norm_text)
            st.extracted_document = extracted_doc

    if not norm_text.strip() and not diagrams and not has_tables:
        empty_traj = DocumentTrajectories(pages=[], seed=cfg.seed)
        empty_doc = DrawingDocument(pages=[], seed=cfg.seed, profile_name=profile.name if profile else "Default")
        st.mark_gcode_outdated("Document text cleared.")
        return empty_doc, empty_traj

    if diagrams or has_tables or (has_structured_doc and extracted_doc is not None and extracted_doc.full_text.replace("\r\n", "\n").replace("\r", "\n") == norm_text):
        drawing_doc = container.layout_engine.build_drawing_document(
            document=extracted_doc,
            text_fallback=norm_text,
            diagrams=diagrams,
            profile=profile,
            config=cfg,
        )
        traj = drawing_doc.to_document_trajectories()
    else:
        traj = container.synthesizer.synthesize(norm_text, profile=profile, config=cfg)
        drawing_doc = DrawingDocument.from_document_trajectories(
            traj,
            draw_ruled_lines=cfg.draw_ruled_lines,
        )

    st.generated_text_revision = int(getattr(st, "_text_revision", 0))
    st.mark_gcode_outdated("Handwriting or layout regenerated.")
    return drawing_doc, traj


def estimate_expected_pages(text: str, page_config: PageConfig) -> int:
    """Roughly estimate page count before full vector synthesis for confirmation dialog."""
    uw, uh = page_config.usable_writing_area()
    eff_w_char = max(1.5, page_config.scaled_writing_size_mm() * 0.62)
    chars_per_line = max(8, int(uw / eff_w_char))
    if page_config.paper_type == "ruled":
        lines_per_page = max(1, len(page_config.ruled_baseline_positions()))
    else:
        lines_per_page = max(1, int(uh / max(4.0, page_config.unruled_line_spacing_mm)))

    total_lines = 0
    for para in text.splitlines() or [""]:
        if not para.strip():
            total_lines += 1
        else:
            total_lines += max(1, (len(para) + chars_per_line - 1) // chars_per_line)
    return max(1, (total_lines + lines_per_page - 1) // lines_per_page)
