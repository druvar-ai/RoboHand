"""Unit tests for security controls, atomic file operations, and configuration."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import AppConfig
from core.exceptions import FileSizeLimitError, PathTraversalError, SecurityError
from core.security import (
    atomic_write_text,
    compute_sha256,
    resolve_safe_path,
    sanitize_filename,
    validate_existing_file,
)


@pytest.mark.unit
def test_path_traversal_rejected(tmp_path: Path) -> None:
    base = tmp_path / "projects"
    base.mkdir()
    ok = resolve_safe_path(base, "my_project/file.txt")
    assert ok == (base / "my_project" / "file.txt").resolve()

    with pytest.raises(PathTraversalError):
        resolve_safe_path(base, "../../outside.txt")


@pytest.mark.unit
def test_sanitize_filename_handles_reserved_and_symbols() -> None:
    assert sanitize_filename("CON") == "_CON"
    assert sanitize_filename("../bad:name?.gcode") == "bad_name_.gcode"
    assert sanitize_filename("...") == "file"


@pytest.mark.unit
def test_validate_file_size_and_extension(tmp_path: Path) -> None:
    p = tmp_path / "doc.txt"
    atomic_write_text(p, "hello world")
    assert validate_existing_file(p, allowed_extensions=[".txt"], max_bytes=1024) == p.resolve()

    with pytest.raises(SecurityError):
        validate_existing_file(p, allowed_extensions=[".pdf"])

    with pytest.raises(FileSizeLimitError):
        validate_existing_file(p, max_bytes=3)


@pytest.mark.unit
def test_atomic_write_and_config_roundtrip(tmp_path: Path) -> None:
    cfg = AppConfig(workspace_root=tmp_path, random_seed=777, theme="light")
    saved = cfg.save()
    assert saved.exists()
    loaded = AppConfig.load_or_default(tmp_path)
    assert loaded.random_seed == 777
    assert loaded.theme == "light"
    assert len(compute_sha256(saved)) == 64
