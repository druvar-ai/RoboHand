"""Unicode validation, unsupported character detection, and paragraph segmentation."""

from __future__ import annotations

import unicodedata

from core.document.models import TextValidationIssue

# Characters directly representable by the stroke synthesis engine
SUPPORTED_PUNCTUATION = set(".,;:!?'-–—\"()[]{}/\\@#$%&*+=_<>~`^|")

# Safe optional visual equivalents for common typographic characters
TYPOGRAPHIC_SUGGESTIONS: dict[str, str] = {
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "--",
    "\u2026": "...",
    "\u00a0": " ",
    "\u2022": "*",
}


def normalize_unicode_preserve_text(text: str) -> str:
    """Normalize line endings and Unicode NFC without silently stripping characters."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", normalized)


def is_supported_character(ch: str) -> bool:
    """Check whether a character has native or fallback handwriting trajectory support."""
    if ch in {"\n", "\t", " ", "\f"}:
        return True
    if ch.isascii() and (ch.isalnum() or ch in SUPPORTED_PUNCTUATION):
        return True
    if ch in TYPOGRAPHIC_SUGGESTIONS:
        return True
    return False


def validate_text_characters(text: str) -> list[TextValidationIssue]:
    """Inspect every character and report control characters or unsupported symbols."""
    issues: list[TextValidationIssue] = []
    line = 1
    col = 1
    for idx, ch in enumerate(text):
        if ch == "\n":
            line += 1
            col = 1
            continue
        if ch == "\f":
            col += 1
            continue

        cat = unicodedata.category(ch)
        if cat.startswith("C") and ch not in {"\t"}:
            issues.append(
                TextValidationIssue(
                    severity="WARNING",
                    index=idx,
                    line=line,
                    column=col,
                    character=repr(ch),
                    codepoint=f"U+{ord(ch):04X}",
                    message=f"Control or invisible Unicode character ({cat}) at line {line}, col {col}.",
                )
            )
        elif not is_supported_character(ch):
            suggestion = None
            # Attempt NFKD ASCII decomposition check (e.g. accented Latin characters)
            decomposed = "".join(
                c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)
            )
            if decomposed and decomposed.isascii():
                suggestion = decomposed
            issues.append(
                TextValidationIssue(
                    severity="WARNING",
                    index=idx,
                    line=line,
                    column=col,
                    character=ch,
                    codepoint=f"U+{ord(ch):04X}",
                    message=(
                        f"Character '{ch}' (U+{ord(ch):04X}) lacks a dedicated handwriting glyph "
                        f"and requires user review or transliteration."
                    ),
                    suggested_replacement=suggestion,
                )
            )
        col += 1
    return issues


def segment_pages_and_paragraphs(text: str) -> tuple[list[str], list[list[str]]]:
    """Split text by explicit form-feed page breaks and preserve paragraphs per page."""
    raw_pages = text.split("\f")
    page_texts: list[str] = []
    page_paragraphs: list[list[str]] = []

    for page_raw in raw_pages:
        cleaned = page_raw.strip("\n")
        if not cleaned and len(raw_pages) > 1:
            continue
        page_texts.append(cleaned)
        paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
        if not paragraphs and cleaned.strip():
            paragraphs = [cleaned.strip()]
        page_paragraphs.append(paragraphs)

    if not page_texts:
        page_texts = [""]
        page_paragraphs = [[]]
    return page_texts, page_paragraphs
