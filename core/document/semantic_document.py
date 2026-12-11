"""Authoritative semantic document model and export utilities synchronized with DrawingDocument."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Literal

import pymupdf
from pydantic import BaseModel, Field

from core.diagram.diagram_models import (
    BBox,
    DetectedDiagram,
    DrawingDiagramBlock,
    DrawingDocument,
    DrawingImageBlock,
    DrawingPage,
    DrawingSeparatorBlock,
    DrawingTableBlock,
    DrawingTextBlock,
    SemanticTextFormat,
    TextBlockKind,
)
from core.handwriting.page_config import PageConfig
from core.security import atomic_write_text


class SemanticElement(BaseModel):
    """Canonical semantic unit in reading order paired 1-to-1 with a DrawingDocument element."""

    element_id: str
    kind: Literal["text", "table", "diagram", "image", "separator", "reserved", "page_break"]
    order_index: int = 0
    page_index: int = 0
    bbox_mm: BBox
    page_break_before: bool = False
    column_index: int = 0

    # Text / heading / list fields
    block_kind: TextBlockKind = "paragraph"
    text: str = ""
    formatting: SemanticTextFormat = Field(default_factory=SemanticTextFormat)

    # Structured references
    table_snapshot: dict[str, Any] = Field(default_factory=dict)
    diagram_id: str | None = None
    diagram_labels: list[str] = Field(default_factory=list)
    image_path: str = ""
    image_caption: str = ""
    trace_enabled: bool = False


class SemanticPage(BaseModel):
    """Authoritative semantic representation of a single page."""

    page_index: int
    width_mm: float
    height_mm: float
    margin_left_mm: float
    margin_top_mm: float
    margin_right_mm: float
    margin_bottom_mm: float
    paper_type: Literal["ruled", "unruled"] = "unruled"
    columns: int = 1
    page_break_before: bool = False
    elements: list[SemanticElement] = Field(default_factory=list)


class SemanticDocument(BaseModel):
    """Canonical Word-style semantic document synchronized with DrawingDocument vector strokes."""

    schema_version: str = "1.0"
    title: str = "Untitled Document"
    profile_id: int | None = None
    profile_name: str = "Default Parametric Style"
    page_config: dict[str, Any] = Field(default_factory=dict)
    pages: list[SemanticPage] = Field(default_factory=list)


def build_semantic_document(
    drawing_doc: DrawingDocument,
    *,
    title: str = "Untitled Document",
    profile_id: int | None = None,
    page_config: PageConfig | None = None,
    detected_diagrams: list[DetectedDiagram] | None = None,
) -> SemanticDocument:
    """Build or synchronize an authoritative SemanticDocument directly from DrawingDocument blocks."""
    diag_map = {d.id: d for d in (detected_diagrams or [])}
    sem_pages: list[SemanticPage] = []

    for pg in drawing_doc.pages:
        elems: list[SemanticElement] = []
        for tb in pg.text_blocks:
            elems.append(
                SemanticElement(
                    element_id=tb.id,
                    kind="text",
                    page_index=pg.page_index,
                    bbox_mm=tb.bbox_mm.model_copy(),
                    page_break_before=tb.page_break_before,
                    column_index=tb.column_index,
                    block_kind=tb.block_kind,
                    text=tb.text,
                    formatting=tb.formatting.model_copy(
                        update={"style_profile_id": tb.formatting.style_profile_id or profile_id}
                    ),
                )
            )
        for tbl in getattr(pg, "table_blocks", []):
            elems.append(
                SemanticElement(
                    element_id=tbl.table_id,
                    kind="table",
                    page_index=pg.page_index,
                    bbox_mm=tbl.bbox_mm.model_copy(),
                    table_snapshot={
                        "title": tbl.title,
                        "rows_count": tbl.rows_count,
                        "cols_count": tbl.cols_count,
                        "cells": [
                            {
                                "row": c.row,
                                "col": c.col,
                                "row_span": c.row_span,
                                "col_span": c.col_span,
                                "text": c.text,
                                "alignment": c.alignment,
                            }
                            for c in tbl.cells
                        ],
                    },
                )
            )
        for db in pg.diagram_blocks:
            det = diag_map.get(db.diagram_id)
            labels = [lbl.text for lbl in det.active_labels() if lbl.text.strip()] if det else []
            elems.append(
                SemanticElement(
                    element_id=db.diagram_id,
                    kind="diagram",
                    page_index=pg.page_index,
                    bbox_mm=db.bbox_mm.model_copy(),
                    diagram_id=db.diagram_id,
                    diagram_labels=labels,
                )
            )
        for img in getattr(pg, "image_blocks", []):
            elems.append(
                SemanticElement(
                    element_id=img.image_id,
                    kind="image",
                    page_index=pg.page_index,
                    bbox_mm=img.bbox_mm.model_copy(),
                    image_path=img.image_path,
                    image_caption=img.caption,
                    trace_enabled=img.trace_enabled,
                )
            )
        for sep in getattr(pg, "separator_blocks", []):
            elems.append(
                SemanticElement(
                    element_id=sep.id,
                    kind="separator",
                    page_index=pg.page_index,
                    bbox_mm=sep.bbox_mm.model_copy(),
                )
            )
        for rr in pg.reserved_regions:
            elems.append(
                SemanticElement(
                    element_id=rr.diagram_id,
                    kind="reserved",
                    page_index=pg.page_index,
                    bbox_mm=rr.bbox_mm.model_copy(),
                    diagram_id=rr.diagram_id,
                )
            )

        elems.sort(key=lambda e: (round(e.bbox_mm.y0, 2), round(e.bbox_mm.x0, 2)))
        for idx, e in enumerate(elems):
            e.order_index = idx

        sem_pages.append(
            SemanticPage(
                page_index=pg.page_index,
                width_mm=pg.width_mm,
                height_mm=pg.height_mm,
                margin_left_mm=pg.margin_left_mm,
                margin_top_mm=pg.margin_top_mm,
                margin_right_mm=pg.margin_right_mm,
                margin_bottom_mm=pg.margin_bottom_mm,
                paper_type=pg.paper_type,
                columns=getattr(pg, "columns", 1),
                page_break_before=getattr(pg, "page_break_before", False),
                elements=elems,
            )
        )

    return SemanticDocument(
        title=title,
        profile_id=profile_id,
        profile_name=drawing_doc.profile_name,
        page_config=page_config.model_dump(mode="json") if page_config else {},
        pages=sem_pages,
    )


def export_semantic_markdown(sem_doc: SemanticDocument) -> str:
    """Export semantic document content to clean Markdown preserving headings, lists, tables, and captions."""
    lines: list[str] = [f"# {sem_doc.title}", ""]
    for pg in sem_doc.pages:
        if pg.page_index > 0:
            lines.extend(["---", ""])
        for el in pg.elements:
            if el.kind == "text":
                txt = el.text.strip()
                if not txt:
                    continue
                if el.formatting.bold and el.block_kind not in {"heading", "subheading"}:
                    txt = f"**{txt}**"
                if el.formatting.italic:
                    txt = f"*{txt}*"
                if el.block_kind == "heading" or el.formatting.heading_level == 1:
                    lines.append(f"# {el.text.strip()}")
                elif el.block_kind == "subheading" or el.formatting.heading_level >= 2:
                    lines.append(f"## {el.text.strip()}")
                elif el.block_kind == "blockquote" or el.formatting.blockquote:
                    lines.append(f"> {txt}")
                elif el.block_kind == "bulleted_list":
                    indent = "  " * el.formatting.list_level
                    lines.append(f"{indent}- {txt}")
                else:
                    lines.append(txt)
                lines.append("")
            elif el.kind == "table":
                snap = el.table_snapshot
                rows = int(snap.get("rows_count", 0))
                cols = int(snap.get("cols_count", 0))
                grid = [[""] * cols for _ in range(rows)]
                for c in snap.get("cells", []):
                    r_i, c_i = int(c["row"]), int(c["col"])
                    if 0 <= r_i < rows and 0 <= c_i < cols:
                        grid[r_i][c_i] = str(c.get("text", "")).replace("\n", " ")
                if rows and cols:
                    lines.append("| " + " | ".join(grid[0]) + " |")
                    lines.append("| " + " | ".join("---" for _ in range(cols)) + " |")
                    for row in grid[1:]:
                        lines.append("| " + " | ".join(row) + " |")
                    lines.append("")
            elif el.kind == "diagram":
                lbls = ", ".join(el.diagram_labels) if el.diagram_labels else "No labels"
                lines.append(f"[Diagram {el.element_id}: {lbls}]")
                lines.append("")
            elif el.kind == "image":
                cap = el.image_caption or Path(el.image_path).name or el.element_id
                lines.append(f"![{cap}]({el.image_path})")
                lines.append("")
            elif el.kind == "separator":
                lines.extend(["---", ""])
    return "\n".join(lines).strip() + "\n"


def export_semantic_plain_text(sem_doc: SemanticDocument) -> str:
    """Export semantic document to clean plain text preserving page breaks and table rows."""
    chunks: list[str] = []
    for pg in sem_doc.pages:
        page_lines: list[str] = []
        for el in pg.elements:
            if el.kind == "text" and el.text.strip():
                page_lines.append(el.text.strip())
            elif el.kind == "table":
                snap = el.table_snapshot
                rows = int(snap.get("rows_count", 0))
                cols = int(snap.get("cols_count", 0))
                grid = [[""] * cols for _ in range(rows)]
                for c in snap.get("cells", []):
                    r_i, c_i = int(c["row"]), int(c["col"])
                    if 0 <= r_i < rows and 0 <= c_i < cols:
                        grid[r_i][c_i] = str(c.get("text", "")).replace("\n", " ")
                for row in grid:
                    page_lines.append("\t".join(row))
            elif el.kind == "diagram" and el.diagram_labels:
                page_lines.append(" | ".join(el.diagram_labels))
        chunks.append("\n\n".join(page_lines))
    return "\f".join(chunks)


def export_drawing_document_pdf(
    drawing_doc: DrawingDocument,
    out_path: Path | str,
) -> Path:
    """Render vectorized handwriting, tables, diagrams, separators, and images to a true multi-page PDF."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    MM_TO_PT = 72.0 / 25.4
    pdf = pymupdf.open()
    try:
        for pg in drawing_doc.pages:
            w_pt = pg.width_mm * MM_TO_PT
            h_pt = pg.height_mm * MM_TO_PT
            page = pdf.new_page(width=w_pt, height=h_pt)

            # Embedded images underneath strokes
            for img in getattr(pg, "image_blocks", []):
                raw = img.get_image_bytes()
                if not raw and img.image_path and Path(img.image_path).exists():
                    raw = Path(img.image_path).read_bytes()
                if raw:
                    rect = pymupdf.Rect(
                        img.bbox_mm.x0 * MM_TO_PT,
                        img.bbox_mm.y0 * MM_TO_PT,
                        img.bbox_mm.x1 * MM_TO_PT,
                        img.bbox_mm.y1 * MM_TO_PT,
                    )
                    try:
                        page.insert_image(rect, stream=raw, keep_proportion=img.maintain_aspect_ratio)
                    except Exception:
                        pass

            shape = page.new_shape()
            # Handwriting strokes
            for st in pg.handwriting_strokes:
                if len(st.points) < 2:
                    continue
                pts = [pymupdf.Point(p.x * MM_TO_PT, p.y * MM_TO_PT) for p in st.points]
                shape.draw_polyline(pts)
            shape.finish(color=(0.10, 0.14, 0.12), width=0.95)
            shape.commit()

            # Table borders & diagrams & separators
            vec_shape = page.new_shape()
            for tbl in getattr(pg, "table_blocks", []):
                for st in tbl.border_strokes:
                    if len(st.points) >= 2:
                        vec_shape.draw_polyline([pymupdf.Point(p.x * MM_TO_PT, p.y * MM_TO_PT) for p in st.points])
            for st in pg.diagram_strokes:
                if len(st.points) >= 2:
                    vec_shape.draw_polyline([pymupdf.Point(p.x * MM_TO_PT, p.y * MM_TO_PT) for p in st.points])
            vec_shape.finish(color=(0.11, 0.34, 0.24), width=0.9)
            vec_shape.commit()

        pdf.save(str(target))
    finally:
        pdf.close()
    return target


def export_semantic_file(
    drawing_doc: DrawingDocument,
    sem_doc: SemanticDocument,
    out_path: Path | str,
    fmt: Literal["markdown", "txt", "json", "pdf"] = "markdown",
) -> Path:
    """Write exported document cleanly using atomic writes for text formats or vector PDF."""
    target = Path(out_path)
    if fmt == "pdf":
        return export_drawing_document_pdf(drawing_doc, target)
    if fmt == "json":
        atomic_write_text(target, sem_doc.model_dump_json(indent=2))
        return target
    if fmt == "txt":
        atomic_write_text(target, export_semantic_plain_text(sem_doc))
        return target
    atomic_write_text(target, export_semantic_markdown(sem_doc))
    return target
