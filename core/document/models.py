"""Data models for imported and validated text documents."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from core.diagram.diagram_models import DetectedDiagram, DocumentContentBlock, ExtractedTable


class TextValidationIssue(BaseModel):
    """Represents a Unicode or unsupported-character issue detected in text."""

    severity: Literal["WARNING", "ERROR"] = "WARNING"
    index: int = Field(ge=0)
    line: int = Field(ge=1)
    column: int = Field(ge=1)
    character: str
    codepoint: str
    message: str
    suggested_replacement: str | None = None


class SourceFileInfo(BaseModel):
    """Tracks provenance and page span of each imported source file in order."""

    source_index: int = Field(ge=1)
    filename: str
    source_path: str
    page_count: int = Field(ge=0)
    start_page_number: int = Field(ge=1)
    end_page_number: int = Field(ge=1)


class DocumentPage(BaseModel):
    """Single logical page of extracted text with preserved paragraphs and detected diagrams."""

    page_number: int = Field(ge=1)
    text: str
    paragraphs: list[str] = Field(default_factory=list)
    diagrams: list[DetectedDiagram] = Field(default_factory=list)
    tables: list[ExtractedTable] = Field(default_factory=list)
    content_blocks: list[DocumentContentBlock] = Field(default_factory=list)
    used_ocr: bool = False
    source_filename: str | None = None
    source_path: str | None = None
    source_page_number: int | None = None
    extraction_method: Literal["digital", "handwriting_ocr", "mixed", "empty", "ocr_failed"] = "digital"
    ocr_status: Literal["not_needed", "ok", "needs_review", "failed", "cancelled"] = "not_needed"
    ocr_confidence: float | None = None
    ocr_error: str | None = None
    requires_manual_review: bool = False
    ocr_line_count: int = 0
    ocr_lines: list[dict] = Field(default_factory=list)


class ExtractedDocument(BaseModel):
    """Result of loading, extracting, and validating an input document."""

    title: str
    source_type: Literal["txt", "pdf", "docx", "image", "manual"]
    source_path: str | None = None
    source_files: list[SourceFileInfo] = Field(default_factory=list)
    full_text: str
    pages: list[DocumentPage] = Field(default_factory=list)
    paragraphs: list[str] = Field(default_factory=list)
    issues: list[TextValidationIssue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    char_count: int = 0
    unsupported_chars: list[str] = Field(default_factory=list)

    def all_diagrams(self) -> list[DetectedDiagram]:
        return [d for pg in self.pages for d in pg.diagrams]

    def all_tables(self) -> list[ExtractedTable]:
        return [t for pg in self.pages for t in pg.tables]

    def total_diagram_count(self) -> int:
        return sum(len(pg.diagrams) for pg in self.pages)

    def digital_pages(self) -> list[DocumentPage]:
        return [pg for pg in self.pages if pg.extraction_method == "digital"]

    def ocr_pages(self) -> list[DocumentPage]:
        return [pg for pg in self.pages if pg.extraction_method in {"handwriting_ocr", "mixed"}]

    def pages_requiring_review(self) -> list[DocumentPage]:
        return [pg for pg in self.pages if pg.requires_manual_review]

    def failed_ocr_pages(self) -> list[DocumentPage]:
        return [pg for pg in self.pages if pg.ocr_status == "failed" or pg.extraction_method == "ocr_failed"]
