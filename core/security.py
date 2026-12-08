"""Security, safe file handling, path traversal protection, and atomic persistence."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Iterable

from core.exceptions import (
    FileSizeLimitError,
    PathTraversalError,
    SecurityError,
    ValidationError,
)

_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_filename(name: str, fallback: str = "file") -> str:
    """Return a filesystem-safe filename without directory components."""
    raw = Path(name).name.strip()
    cleaned = _FILENAME_SAFE_RE.sub("_", raw).strip("._")
    if not cleaned:
        cleaned = fallback
    stem = Path(cleaned).stem.upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned[:180]


def resolve_safe_path(base_dir: Path, target_path: str | Path) -> Path:
    """Resolve `target_path` inside `base_dir` and reject any traversal outside it."""
    base_resolved = base_dir.resolve()
    candidate = Path(target_path)
    if not candidate.is_absolute():
        resolved = (base_resolved / candidate).resolve()
    else:
        resolved = candidate.resolve()

    try:
        resolved.relative_to(base_resolved)
    except ValueError as exc:
        raise PathTraversalError(
            f"Path '{target_path}' escapes base directory '{base_resolved}'."
        ) from exc
    return resolved


def validate_existing_file(
    path: str | Path,
    *,
    allowed_extensions: Iterable[str] | None = None,
    max_bytes: int | None = None,
) -> Path:
    """Validate that a file exists, is a regular file, has an allowed extension, and fits size limits."""
    file_path = Path(path).resolve()
    if not file_path.exists():
        raise ValidationError(f"File does not exist: {file_path}")
    if not file_path.is_file():
        raise ValidationError(f"Path is not a regular file: {file_path}")

    if allowed_extensions is not None:
        normalized = {ext.lower() if ext.startswith(".") else f".{ext.lower()}" for ext in allowed_extensions}
        ext = file_path.suffix.lower()
        if ext not in normalized:
            raise SecurityError(
                f"Unsupported or disallowed file extension '{ext}'. Allowed: {sorted(normalized)}"
            )

    size = file_path.stat().st_size
    if size == 0:
        raise ValidationError(f"File is empty: {file_path}")
    if max_bytes is not None and size > max_bytes:
        raise FileSizeLimitError(
            f"File '{file_path.name}' ({size} bytes) exceeds limit of {max_bytes} bytes."
        )
    return file_path


def atomic_write_bytes(target_path: Path, data: bytes) -> Path:
    """Atomically write bytes to `target_path` using a temporary file in the same directory."""
    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".tmp_",
        suffix=".part",
        dir=str(target_path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target_path


def atomic_write_text(target_path: Path, content: str, encoding: str = "utf-8") -> Path:
    """Atomically write UTF-8 text to `target_path`."""
    return atomic_write_bytes(target_path, content.encode(encoding))


def compute_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest for a file."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()
