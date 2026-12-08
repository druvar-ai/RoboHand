"""Domain-specific exception hierarchy for HandWrite Studio."""

from __future__ import annotations


class HandWriteError(Exception):
    """Base exception for all HandWrite Studio domain errors."""

    def __init__(self, message: str, *, details: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def __str__(self) -> str:
        if self.details:
            return f"{self.message} ({self.details})"
        return self.message


class ValidationError(HandWriteError):
    """Raised when input data, configuration, or parameters fail validation."""


class SecurityError(HandWriteError):
    """Raised on security policy violations (e.g., path traversal, disallowed extension)."""


class PathTraversalError(SecurityError):
    """Raised when a path escapes its permitted root directory."""


class FileSizeLimitError(SecurityError):
    """Raised when an input file exceeds the configured maximum size."""


class DocumentProcessingError(HandWriteError):
    """Raised when reading, parsing, or validating an input document fails."""


class OCRUnavailableError(DocumentProcessingError):
    """Raised when OCR is required (scanned PDF or image) but Tesseract is unavailable."""


class ImageProcessingError(HandWriteError):
    """Raised when loading, preprocessing, or analyzing a handwriting image fails."""


class RedInkRemovalError(HandWriteError):
    """Raised when red ink detection or removal encounters an unrecoverable error."""


class SegmentationError(HandWriteError):
    """Raised when character, word, or stroke segmentation fails."""


class SynthesisError(HandWriteError):
    """Raised when handwriting trajectory synthesis or layout fails."""


class MachineConfigError(HandWriteError):
    """Raised when machine profile or calibration settings are invalid or unsafe."""


class GCodeGenerationError(HandWriteError):
    """Raised when generating G-code fails."""


class GCodeValidationError(HandWriteError):
    """Raised when generated or loaded G-code violates safety or bounds checks."""


class DatabaseError(HandWriteError):
    """Raised when a database operation or migration fails."""


class ProjectError(HandWriteError):
    """Raised when creating, saving, or loading a project fails."""
