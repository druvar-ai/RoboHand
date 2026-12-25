"""Application configuration and directory management for HandWrite Studio."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from core.security import atomic_write_text


def default_workspace_root() -> Path:
    """Return the writable runtime root directory (supports PyInstaller frozen bundles and source runs)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def bundled_resources_root() -> Path:
    """Return the directory containing bundled read-only assets (profiles, docs, checkpoints)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS).resolve()
    return Path(__file__).resolve().parent.parent


class AppConfig(BaseModel):
    """Typed, validated configuration for HandWrite Studio."""

    app_name: str = "HandWrite Studio"
    app_version: str = "1.0.0"

    workspace_root: Path = Field(default_factory=default_workspace_root)
    theme: Literal["light_green", "light", "dark"] = "light_green"
    random_seed: int = Field(default=42, ge=0, le=2**31 - 1)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Security and resource limits
    max_upload_bytes: int = Field(default=50 * 1024 * 1024, ge=1024, le=500 * 1024 * 1024)
    max_image_pixels: int = Field(default=40_000_000, ge=10_000, le=200_000_000)
    max_document_chars: int = Field(default=500_000, ge=100, le=5_000_000)

    # OCR and ML options (local-only / offline-cached after initial model setup)
    tesseract_cmd: str | None = None
    enable_ml_refinement: bool = True
    handwriting_ocr_model: str = "microsoft/trocr-base-handwritten"
    handwriting_ocr_cache_dir: str | None = None

    # Editor autosave & crash recovery
    autosave_enabled: bool = True
    autosave_interval_sec: int = Field(default=30, ge=5, le=600)

    # Directory overrides (relative to workspace_root by default)
    projects_dir_name: str = "projects"
    profiles_dir_name: str = "profiles"
    logs_dir_name: str = "logs"
    ml_checkpoints_rel: str = "ml/checkpoints"
    database_filename: str = "handwrite_studio.db"

    @field_validator("workspace_root", mode="before")
    @classmethod
    def _coerce_path(cls, value: str | Path) -> Path:
        return Path(value).resolve()

    @property
    def projects_dir(self) -> Path:
        return self.workspace_root / self.projects_dir_name

    @property
    def profiles_dir(self) -> Path:
        return self.workspace_root / self.profiles_dir_name

    @property
    def machines_dir(self) -> Path:
        return self.profiles_dir / "machines"

    @property
    def handwriting_profiles_dir(self) -> Path:
        return self.profiles_dir / "handwriting"

    @property
    def logs_dir(self) -> Path:
        return self.workspace_root / self.logs_dir_name

    @property
    def checkpoints_dir(self) -> Path:
        return self.workspace_root / self.ml_checkpoints_rel

    @property
    def db_path(self) -> Path:
        return self.workspace_root / "database" / self.database_filename

    @property
    def config_file_path(self) -> Path:
        return self.workspace_root / "app_config.json"

    def ensure_directories(self) -> None:
        """Create required local directories if missing."""
        for directory in (
            self.projects_dir,
            self.profiles_dir,
            self.machines_dir,
            self.handwriting_profiles_dir,
            self.logs_dir,
            self.checkpoints_dir,
            self.db_path.parent,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def save(self) -> Path:
        """Persist non-path-sensitive settings cleanly."""
        self.ensure_directories()
        payload = self.model_dump(mode="json")
        return atomic_write_text(self.config_file_path, json.dumps(payload, indent=2))

    @classmethod
    def load_or_default(cls, workspace_root: Path | None = None) -> "AppConfig":
        """Load configuration from disk if present, otherwise return validated defaults."""
        root = (workspace_root or default_workspace_root()).resolve()
        candidate = root / "app_config.json"
        if candidate.exists():
            try:
                raw = json.loads(candidate.read_text(encoding="utf-8"))
                raw["workspace_root"] = str(root)
                cfg = cls.model_validate(raw)
                cfg.ensure_directories()
                return cfg
            except Exception:
                pass
        cfg = cls(workspace_root=root)
        cfg.ensure_directories()
        return cfg
