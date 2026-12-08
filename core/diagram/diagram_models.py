"""Pydantic data models for detected diagrams, components, inclusion controls, and DrawingDocument."""

from __future__ import annotations

import base64
import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from core.geometry.strokes import DocumentTrajectories, PageTrajectories, Point2D, VectorStroke


class BBox(BaseModel):
    """Axis-aligned 2D bounding box in page points or normalized/pixel diagram coordinates."""

    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x0 + self.x1) * 0.5, (self.y0 + self.y1) * 0.5)

    def intersects(self, other: "BBox") -> bool:
        return not (self.x1 < other.x0 or other.x1 < self.x0 or self.y1 < other.y0 or other.y1 < self.y0)

    def contains_point(self, x: float, y: float, margin: float = 0.0) -> bool:
        return (self.x0 - margin <= x <= self.x1 + margin) and (self.y0 - margin <= y <= self.y1 + margin)

    def contains_bbox(self, inner: "BBox", tol: float = 4.0) -> bool:
        return (
            inner.x0 >= self.x0 - tol
            and inner.y0 >= self.y0 - tol
            and inner.x1 <= self.x1 + tol
            and inner.y1 <= self.y1 + tol
        )


ShapeKind = Literal[
    "rectangle",
    "rounded_rectangle",
    "circle",
    "ellipse",
    "diamond",
    "container",
    "polygon",
]

DiagramType = Literal[
    "block_diagram",
    "flowchart",
    "architecture_diagram",
    "network_diagram",
    "box_and_arrow",
    "process_diagram",
    "technical_diagram",
    "ambiguous",
]

InclusionChoice = Literal["include", "exclude_reserve_space", "exclude_reflow"]


class DiagramShape(BaseModel):
    """Detected geometric shape inside a diagram (normalized 0..1 coordinates within diagram)."""

    id: str
    kind: ShapeKind
    bbox: BBox
    corner_radius_ratio: float = Field(default=0.14, ge=0.0, le=0.5)
    is_container: bool = False
    parent_id: str | None = None
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    deleted: bool = False


class DiagramConnector(BaseModel):
    """Detected connecting line or arrow between shapes/labels (normalized 0..1 coordinates)."""

    id: str
    kind: Literal["line", "arrow", "double_arrow"] = "line"
    points: list[Point2D] = Field(default_factory=list)
    has_start_arrow: bool = False
    has_end_arrow: bool = False
    source_shape_id: str | None = None
    target_shape_id: str | None = None
    label: str = ""
    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    deleted: bool = False


class DiagramLabel(BaseModel):
    """Text label associated with a shape, connector, or standalone diagram zone."""

    id: str
    text: str
    bbox: BBox  # Normalized 0..1 within diagram
    shape_id: str | None = None
    connector_id: str | None = None
    is_caption: bool = False
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    source: Literal["pdf_text", "ocr", "manual", "manual_placeholder"] = "ocr"
    deleted: bool = False


class DiagramValidationIssue(BaseModel):
    """Quality check warning or error on a detected/reconstructed diagram."""

    severity: Literal["INFO", "WARNING", "ERROR"] = "WARNING"
    code: str
    message: str


class DetectedDiagram(BaseModel):
    """Complete representation of a detected diagram from a PDF or image."""

    id: str
    page_number: int = Field(ge=1)
    page_bbox_pt: BBox
    page_width_pt: float = Field(default=595.0, gt=0.0)
    page_height_pt: float = Field(default=842.0, gt=0.0)
    source_kind: Literal["vector", "embedded_image", "hybrid", "raster_fallback", "manual_region"]
    diagram_type: DiagramType = "block_diagram"
    caption: str = ""

    shapes: list[DiagramShape] = Field(default_factory=list)
    connectors: list[DiagramConnector] = Field(default_factory=list)
    labels: list[DiagramLabel] = Field(default_factory=list)

    confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    ocr_available: bool = False
    issues: list[DiagramValidationIssue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    # User decision & placement overrides
    inclusion_choice: InclusionChoice = "include"
    scale: float = Field(default=1.0, gt=0.1, le=3.0)
    offset_x_mm: float = 0.0
    offset_y_mm: float = 0.0
    rotation_deg: float = Field(default=0.0, ge=-180.0, le=180.0)
    drawing_style: Literal["precise", "natural_hand_drawn", "expressive_hand_drawn"] = "natural_hand_drawn"
    diagram_seed: int = Field(default=42, ge=0)
    render_fill_mode: Literal["outline_only"] = "outline_only"
    original_placement: tuple[float, float, float, float] | None = None
    library_asset_id: str | None = None

    # Base64 PNG previews for UI thumbnail and original-vs-reconstructed comparison
    thumbnail_b64: str = ""
    crop_b64: str = ""
    crop_width_px: int = 0
    crop_height_px: int = 0

    def active_shapes(self) -> list[DiagramShape]:
        return [s for s in self.shapes if not s.deleted]

    def active_connectors(self) -> list[DiagramConnector]:
        return [c for c in self.connectors if not c.deleted]

    def active_labels(self) -> list[DiagramLabel]:
        return [l for l in self.labels if not l.deleted]

    def summary_labels(self) -> list[str]:
        return [l.text for l in self.active_labels() if l.text.strip()]

    def set_crop_png_bytes(self, crop_bytes: bytes, thumb_bytes: bytes, width_px: int, height_px: int) -> None:
        self.crop_b64 = base64.b64encode(crop_bytes).decode("ascii")
        self.thumbnail_b64 = base64.b64encode(thumb_bytes).decode("ascii")
        self.crop_width_px = width_px
        self.crop_height_px = height_px

    def get_crop_png_bytes(self) -> bytes:
        return base64.b64decode(self.crop_b64) if self.crop_b64 else b""

    def get_thumbnail_png_bytes(self) -> bytes:
        return base64.b64decode(self.thumbnail_b64) if self.thumbnail_b64 else b""


class TableCell(BaseModel):
    """Structured extracted table cell with position, span, alignment, and text."""

    row: int = Field(ge=0)
    col: int = Field(ge=0)
    row_span: int = Field(default=1, ge=1)
    col_span: int = Field(default=1, ge=1)
    bbox_pt: BBox
    text: str = ""
    confidence: float = Field(default=0.95, ge=0.0, le=1.0)
    alignment: Literal["left", "center", "right"] = "left"
    is_header: bool = False
    padding_mm: float = Field(default=1.8, ge=0.4, le=8.0)
    offset_x_mm: float = 0.0
    offset_y_mm: float = 0.0


class ExtractedTable(BaseModel):
    """Structured table extracted from PDF vector/text geometry, DOCX, or OCR image."""

    id: str = Field(default_factory=lambda: f"tbl_{uuid.uuid4().hex[:8]}")
    page_number: int = Field(default=1, ge=1)
    title: str = ""
    bbox_pt: BBox
    rows_count: int = Field(ge=1)
    cols_count: int = Field(ge=1)
    col_widths_ratio: list[float] = Field(default_factory=list)
    row_heights_ratio: list[float] = Field(default_factory=list)
    horizontal_borders_pt: list[float] = Field(default_factory=list)
    vertical_borders_pt: list[float] = Field(default_factory=list)
    cells: list[TableCell] = Field(default_factory=list)
    source_kind: Literal["pdf_vector", "pdf_text", "docx", "ocr_raster"] = "pdf_vector"
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)
    warnings: list[str] = Field(default_factory=list)


class DocumentContentBlock(BaseModel):
    """Ordered block on a document page preserving text/table/diagram reading sequence."""

    block_type: Literal["text", "table", "diagram"]
    block_kind: Literal["paragraph", "numbered_list", "heading", "table", "diagram"] = "paragraph"
    page_number: int = Field(ge=1)
    y_order: float = 0.0
    text: str = ""
    diagram_id: str | None = None
    table_id: str | None = None


def compute_strokes_bbox(strokes: list[VectorStroke], fallback: BBox | None = None) -> BBox:
    """Compute tight bounding box around all points in strokes."""
    pts = [p for s in strokes for p in s.points]
    if not pts:
        return fallback.model_copy() if fallback is not None else BBox(x0=0.0, y0=0.0, x1=0.0, y1=0.0)
    return BBox(
        x0=min(p.x for p in pts),
        y0=min(p.y for p in pts),
        x1=max(p.x for p in pts),
        y1=max(p.y for p in pts),
    )


def translate_strokes(strokes: list[VectorStroke], dx_mm: float, dy_mm: float) -> list[VectorStroke]:
    """Return copies of strokes with every coordinate shifted by (dx_mm, dy_mm)."""
    if abs(dx_mm) < 1e-9 and abs(dy_mm) < 1e-9:
        return [s.model_copy(deep=True) for s in strokes]
    return [
        s.model_copy(
            update={"points": [Point2D(x=p.x + dx_mm, y=p.y + dy_mm) for p in s.points]}
        )
        for s in strokes
    ]


def scale_strokes(
    strokes: list[VectorStroke],
    origin_x: float,
    origin_y: float,
    scale_x: float,
    scale_y: float,
) -> list[VectorStroke]:
    """Scale every stroke point about (origin_x, origin_y)."""
    return [
        s.model_copy(
            update={
                "points": [
                    Point2D(
                        x=origin_x + (p.x - origin_x) * scale_x,
                        y=origin_y + (p.y - origin_y) * scale_y,
                    )
                    for p in s.points
                ]
            }
        )
        for s in strokes
    ]


class DrawingTextBlock(BaseModel):
    """Text block placed in page millimeter coordinates."""

    id: str = Field(default_factory=lambda: f"tb_{uuid.uuid4().hex[:10]}")
    block_kind: Literal["paragraph", "numbered_list", "heading"] = "paragraph"
    text: str
    bbox_mm: BBox
    strokes: list[VectorStroke] = Field(default_factory=list)

    def translated(self, dx_mm: float, dy_mm: float) -> "DrawingTextBlock":
        """Return a new DrawingTextBlock with all vector strokes and bbox shifted by (dx_mm, dy_mm)."""
        new_strokes = translate_strokes(self.strokes, dx_mm, dy_mm)
        new_bbox = BBox(
            x0=self.bbox_mm.x0 + dx_mm,
            y0=self.bbox_mm.y0 + dy_mm,
            x1=self.bbox_mm.x1 + dx_mm,
            y1=self.bbox_mm.y1 + dy_mm,
        )
        return self.model_copy(update={"strokes": new_strokes, "bbox_mm": new_bbox})

    def recompute_bbox(self) -> BBox:
        return compute_strokes_bbox(self.strokes, fallback=self.bbox_mm)


class DrawingDiagramBlock(BaseModel):
    """Vectorized diagram placed in page millimeter coordinates."""

    diagram_id: str
    diagram_type: DiagramType
    bbox_mm: BBox
    shape_strokes: list[VectorStroke] = Field(default_factory=list)
    connector_strokes: list[VectorStroke] = Field(default_factory=list)
    label_strokes: list[VectorStroke] = Field(default_factory=list)
    library_asset_id: str | None = None

    def all_strokes(self) -> list[VectorStroke]:
        return [*self.shape_strokes, *self.connector_strokes, *self.label_strokes]

    def translated(self, dx_mm: float, dy_mm: float) -> "DrawingDiagramBlock":
        """Return a copy with shapes, connectors, arrowheads, labels, and bbox shifted by (dx_mm, dy_mm)."""
        return self.model_copy(
            update={
                "bbox_mm": BBox(
                    x0=self.bbox_mm.x0 + dx_mm,
                    y0=self.bbox_mm.y0 + dy_mm,
                    x1=self.bbox_mm.x1 + dx_mm,
                    y1=self.bbox_mm.y1 + dy_mm,
                ),
                "shape_strokes": translate_strokes(self.shape_strokes, dx_mm, dy_mm),
                "connector_strokes": translate_strokes(self.connector_strokes, dx_mm, dy_mm),
                "label_strokes": translate_strokes(self.label_strokes, dx_mm, dy_mm),
            }
        )

    def resized_proportionally(self, new_width_mm: float) -> "DrawingDiagramBlock":
        """Proportionally resize all diagram strokes and bbox about top-left corner."""
        old_w = max(1e-3, self.bbox_mm.width)
        old_h = max(1e-3, self.bbox_mm.height)
        ratio = max(0.05, new_width_mm / old_w)
        new_h = old_h * ratio
        ox, oy = self.bbox_mm.x0, self.bbox_mm.y0
        return self.model_copy(
            update={
                "bbox_mm": BBox(x0=ox, y0=oy, x1=ox + new_width_mm, y1=oy + new_h),
                "shape_strokes": scale_strokes(self.shape_strokes, ox, oy, ratio, ratio),
                "connector_strokes": scale_strokes(self.connector_strokes, ox, oy, ratio, ratio),
                "label_strokes": scale_strokes(self.label_strokes, ox, oy, ratio, ratio),
            }
        )


class DrawingTableCell(BaseModel):
    """Handwritten table cell with boundary box in mm and fitted cell handwriting strokes."""

    row: int = Field(ge=0)
    col: int = Field(ge=0)
    row_span: int = Field(default=1, ge=1)
    col_span: int = Field(default=1, ge=1)
    bbox_mm: BBox
    text: str = ""
    alignment: Literal["left", "center", "right"] = "left"
    is_header: bool = False
    padding_mm: float = Field(default=1.8, ge=0.4, le=8.0)
    offset_x_mm: float = 0.0
    offset_y_mm: float = 0.0
    strokes: list[VectorStroke] = Field(default_factory=list)


class DrawingTableBlock(BaseModel):
    """Structured handwritten table block with outline-only borders and cell handwriting strokes."""

    table_id: str
    title: str = ""
    bbox_mm: BBox
    rows_count: int = Field(ge=1)
    cols_count: int = Field(ge=1)
    col_widths_mm: list[float] = Field(default_factory=list)
    row_heights_mm: list[float] = Field(default_factory=list)
    cell_padding_mm: float = Field(default=1.8, ge=0.4, le=8.0)
    border_style: Literal["outline_hand_drawn", "outline_precise"] = "outline_hand_drawn"
    geometry_locked: bool = False
    cells: list[DrawingTableCell] = Field(default_factory=list)
    border_strokes: list[VectorStroke] = Field(default_factory=list)

    def all_cell_strokes(self) -> list[VectorStroke]:
        return [s for c in self.cells for s in c.strokes]

    def all_strokes(self) -> list[VectorStroke]:
        return [*self.all_cell_strokes(), *self.border_strokes]

    def translated(self, dx_mm: float, dy_mm: float) -> "DrawingTableBlock":
        """Move entire table, all cells, borders, and cell handwriting strokes together."""
        new_cells = [
            c.model_copy(
                update={
                    "bbox_mm": BBox(
                        x0=c.bbox_mm.x0 + dx_mm,
                        y0=c.bbox_mm.y0 + dy_mm,
                        x1=c.bbox_mm.x1 + dx_mm,
                        y1=c.bbox_mm.y1 + dy_mm,
                    ),
                    "strokes": translate_strokes(c.strokes, dx_mm, dy_mm),
                }
            )
            for c in self.cells
        ]
        return self.model_copy(
            update={
                "bbox_mm": BBox(
                    x0=self.bbox_mm.x0 + dx_mm,
                    y0=self.bbox_mm.y0 + dy_mm,
                    x1=self.bbox_mm.x1 + dx_mm,
                    y1=self.bbox_mm.y1 + dy_mm,
                ),
                "cells": new_cells,
                "border_strokes": translate_strokes(self.border_strokes, dx_mm, dy_mm),
            }
        )


class ReservedBlankRegion(BaseModel):
    """Blank space reserved when a diagram is excluded with reserve-space enabled."""

    diagram_id: str
    bbox_mm: BBox
    reason: str = "Excluded diagram (space reserved)"


class DrawingPage(BaseModel):
    """Unified page model containing handwriting, diagrams, and reserved blank regions."""

    page_index: int = Field(ge=0)
    width_mm: float = Field(gt=0.0)
    height_mm: float = Field(gt=0.0)
    margin_left_mm: float = Field(ge=0.0)
    margin_top_mm: float = Field(ge=0.0)
    margin_right_mm: float = Field(ge=0.0)
    margin_bottom_mm: float = Field(ge=0.0)
    text_blocks: list[DrawingTextBlock] = Field(default_factory=list)
    table_blocks: list[DrawingTableBlock] = Field(default_factory=list)
    diagram_blocks: list[DrawingDiagramBlock] = Field(default_factory=list)
    reserved_regions: list[ReservedBlankRegion] = Field(default_factory=list)
    handwriting_strokes: list[VectorStroke] = Field(default_factory=list)
    diagram_strokes: list[VectorStroke] = Field(default_factory=list)
    ruled_baselines_mm: list[float] = Field(default_factory=list)
    paper_type: Literal["ruled", "unruled"] = "unruled"
    draw_ruled_lines: bool = False
    text_content: str = ""

    def all_strokes(self) -> list[VectorStroke]:
        tbl_borders = [s for tbl in self.table_blocks for s in tbl.border_strokes]
        return [*self.handwriting_strokes, *tbl_borders, *self.diagram_strokes]

    def sync_flat_strokes(self) -> None:
        """Synchronize flattened handwriting_strokes, diagram_strokes, and text_content from blocks."""
        self.handwriting_strokes = [s for tb in self.text_blocks for s in tb.strokes] + [
            s for tbl in self.table_blocks for s in tbl.all_cell_strokes()
        ]
        diag_list: list[VectorStroke] = []
        if self.paper_type == "ruled" and self.draw_ruled_lines and self.ruled_baselines_mm:
            x_min = self.margin_left_mm
            x_max = max(x_min + 1.0, self.width_mm - self.margin_right_mm)
            for ry in self.ruled_baselines_mm:
                diag_list.append(
                    VectorStroke(
                        points=[Point2D(x=x_min, y=ry), Point2D(x=x_max, y=ry)],
                        is_pen_down=True,
                        is_inferred=False,
                        is_diagram=True,
                        source="diagram",
                    )
                )
        for db in self.diagram_blocks:
            diag_list.extend(db.all_strokes())
        self.diagram_strokes = diag_list
        if self.text_blocks:
            self.text_content = "\n".join(tb.text for tb in self.text_blocks if tb.text.strip())


class DrawingDocument(BaseModel):
    """Unified drawing representation passed to path planning, preview, and G-code generation."""

    pages: list[DrawingPage] = Field(default_factory=list)
    seed: int = 42
    profile_name: str = "Default"
    ml_used: bool = False
    warnings: list[str] = Field(default_factory=list)
    quality_report: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_document_trajectories(
        cls,
        traj: DocumentTrajectories,
        *,
        draw_ruled_lines: bool = False,
    ) -> "DrawingDocument":
        """Build an authoritative editable DrawingDocument from synthesized DocumentTrajectories."""
        drawing_pages: list[DrawingPage] = []
        for pg in traj.pages:
            hw_only = [s for s in pg.strokes if not getattr(s, "is_diagram", False)]
            text_blocks: list[DrawingTextBlock] = []
            if getattr(pg, "text_blocks_data", None):
                for idx_b, meta in enumerate(pg.text_blocks_data):
                    s0 = int(meta.get("start_idx", 0))
                    s1 = int(meta.get("end_idx", len(pg.strokes)))
                    b_strokes = [
                        s.model_copy(deep=True)
                        for s in pg.strokes[max(0, s0) : max(0, s1)]
                        if not getattr(s, "is_diagram", False)
                    ]
                    if b_strokes:
                        text_blocks.append(
                            DrawingTextBlock(
                                id=str(meta.get("id") or f"tb_p{pg.page_index}_{idx_b}"),
                                text=str(meta.get("text", "")),
                                bbox_mm=compute_strokes_bbox(b_strokes),
                                strokes=b_strokes,
                            )
                        )
            elif hw_only:
                text_blocks.append(
                    DrawingTextBlock(
                        id=f"tb_p{pg.page_index}_0",
                        text=pg.text_content,
                        bbox_mm=compute_strokes_bbox(hw_only),
                        strokes=[s.model_copy(deep=True) for s in hw_only],
                    )
                )

            reserved = [
                ReservedBlankRegion(
                    diagram_id=f"res_{pg.page_index}_{i}",
                    bbox_mm=BBox(x0=rx0, y0=ry0, x1=rx0 + rw, y1=ry0 + rh),
                )
                for i, (rx0, ry0, rw, rh) in enumerate(pg.reserved_regions_mm or [])
            ]
            dpage = DrawingPage(
                page_index=pg.page_index,
                width_mm=pg.width_mm,
                height_mm=pg.height_mm,
                margin_left_mm=pg.margin_left_mm,
                margin_top_mm=pg.margin_top_mm,
                margin_right_mm=pg.margin_right_mm,
                margin_bottom_mm=pg.margin_bottom_mm,
                text_blocks=text_blocks,
                diagram_blocks=[],
                reserved_regions=reserved,
                handwriting_strokes=[s for tb in text_blocks for s in tb.strokes],
                diagram_strokes=[s.model_copy(deep=True) for s in pg.strokes if getattr(s, "is_diagram", False)],
                ruled_baselines_mm=list(pg.ruled_baselines_mm),
                paper_type=pg.paper_type,
                draw_ruled_lines=draw_ruled_lines,
                text_content=pg.text_content,
            )
            drawing_pages.append(dpage)

        return cls(
            pages=drawing_pages,
            seed=traj.seed,
            profile_name=traj.profile_name,
            ml_used=traj.ml_used,
            warnings=list(traj.warnings),
            quality_report=dict(traj.quality_report or {}),
        )

    def to_document_trajectories(self) -> DocumentTrajectories:
        """Convert unified DrawingDocument to PageTrajectories for Preview and GCodeGenerator."""
        traj_pages: list[PageTrajectories] = []
        for pg in self.pages:
            reserved = [
                (r.bbox_mm.x0, r.bbox_mm.y0, r.bbox_mm.width, r.bbox_mm.height)
                for r in pg.reserved_regions
            ]
            blocks_meta: list[dict[str, Any]] = []
            offset = 0
            for tb in pg.text_blocks:
                cnt = len(tb.strokes)
                blocks_meta.append(
                    {
                        "id": tb.id,
                        "text": tb.text,
                        "start_idx": offset,
                        "end_idx": offset + cnt,
                    }
                )
                offset += cnt
            traj_pages.append(
                PageTrajectories(
                    page_index=pg.page_index,
                    width_mm=pg.width_mm,
                    height_mm=pg.height_mm,
                    margin_left_mm=pg.margin_left_mm,
                    margin_top_mm=pg.margin_top_mm,
                    margin_right_mm=pg.margin_right_mm,
                    margin_bottom_mm=pg.margin_bottom_mm,
                    strokes=pg.all_strokes(),
                    reserved_regions_mm=reserved,
                    ruled_baselines_mm=list(pg.ruled_baselines_mm),
                    paper_type=pg.paper_type,
                    text_content=pg.text_content,
                    text_blocks_data=blocks_meta,
                )
            )
        return DocumentTrajectories(
            pages=traj_pages,
            seed=self.seed,
            profile_name=self.profile_name,
            ml_used=self.ml_used,
            warnings=list(self.warnings),
            quality_report=dict(self.quality_report or {}),
        )
