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


class DocumentPage(BaseModel):
    """Single logical page of extracted text with preserved paragraphs and detected diagrams."""

    page_number: int = Field(ge=1)
    text: str
    paragraphs: list[str] = Field(default_factory=list)
    diagrams: list[DetectedDiagram] = Field(default_factory=list)
    tables: list[ExtractedTable] = Field(default_factory=list)
    content_blocks: list[DocumentContentBlock] = Field(default_factory=list)
    used_ocr: bool = False


class ExtractedDocument(BaseModel):
    """Result of loading, extracting, and validating an input document."""

    title: str
    source_type: Literal["txt", "pdf", "docx", "image", "manual"]
    source_path: str | None = None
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
