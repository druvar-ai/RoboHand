"""SQLAlchemy ORM models for HandWrite Studio."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database.base import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class SchemaMigrationRecord(Base):
    """Tracks applied database schema migration versions."""

    __tablename__ = "schema_migrations"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class ProjectRecord(Base):
    """Represents a user workspace project saved locally."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    project_dir: Mapped[str] = mapped_column(String(512), nullable=False, unique=True)
    active_profile_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("handwriting_profiles.id", ondelete="SET NULL"), nullable=True
    )
    active_machine_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("machine_profiles.id", ondelete="SET NULL"), nullable=True
    )
    settings_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    page_config_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    documents: Mapped[list["DocumentRecord"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )
    writing_jobs: Mapped[list["WritingJobRecord"]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class DocumentRecord(Base):
    """Stores metadata and file references for imported or edited text documents."""

    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    source_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    text_file_path: Mapped[str] = mapped_column(String(512), nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    project: Mapped["ProjectRecord"] = relationship(back_populates="documents")


class HandwritingProfileRecord(Base):
    """Stores metadata and feature summary for a learned handwriting profile."""

    __tablename__ = "handwriting_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    profile_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    sample_image_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    cleaned_image_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    profile_json_path: Mapped[str] = mapped_column(String(512), nullable=False)
    features_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    samples_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    connection_patterns_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    feature_distributions_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    coverage_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    template_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    overall_confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    templates: Mapped[list["CharacterTemplateRecord"]] = relationship(
        back_populates="profile", cascade="all, delete-orphan"
    )
    sample_records: Mapped[list["HandwritingSampleRecord"]] = relationship(
        back_populates="profile", cascade="all, delete-orphan"
    )


class HandwritingSampleRecord(Base):
    """Stores individual source/processed sample image metadata for a multi-sample profile."""

    __tablename__ = "handwriting_samples"
    __table_args__ = (
        UniqueConstraint("profile_id", "sample_id", name="uq_profile_sample_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("handwriting_profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sample_id: Mapped[str] = mapped_column(String(64), nullable=False)
    original_path: Mapped[str] = mapped_column(String(512), nullable=False)
    processed_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    transcript: Mapped[str] = mapped_column(Text, default="", nullable=False)
    rotation_deg: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    crop_rect_json: Mapped[str] = mapped_column(Text, default="null", nullable=False)
    include_in_aggregation: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    quality_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    blur_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    features_json: Mapped[str] = mapped_column(Text, default="null", nullable=False)
    warnings_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    profile: Mapped["HandwritingProfileRecord"] = relationship(back_populates="sample_records")


class CharacterTemplateRecord(Base):
    """Stores an individual extracted or synthesized character template vector reference."""

    __tablename__ = "character_templates"
    __table_args__ = (
        UniqueConstraint("profile_id", "character", "variant_index", name="uq_profile_char_variant"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("handwriting_profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    character: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    variant_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    stroke_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    width_norm: Mapped[float] = mapped_column(Float, default=0.5, nullable=False)
    height_norm: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.5, nullable=False)
    is_inferred: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    strokes_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    profile: Mapped["HandwritingProfileRecord"] = relationship(back_populates="templates")


class MachineProfileRecord(Base):
    """Stores machine geometry, Z-pen positions, speed limits, and calibration flag."""

    __tablename__ = "machine_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False, unique=True)
    model_name: Mapped[str] = mapped_column(String(128), default="Anycubic Kobra 2 Neo", nullable=False)
    profile_json_path: Mapped[str] = mapped_column(String(512), nullable=False)
    is_calibrated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    config_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    calibrations: Mapped[list["CalibrationRecord"]] = relationship(
        back_populates="machine", cascade="all, delete-orphan"
    )


class CalibrationRecord(Base):
    """Stores historical calibration measurements and verification notes."""

    __tablename__ = "calibration_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    machine_id: Mapped[int] = mapped_column(
        ForeignKey("machine_profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    operation_name: Mapped[str] = mapped_column(String(100), nullable=False)
    origin_x_mm: Mapped[float] = mapped_column(Float, nullable=False)
    origin_y_mm: Mapped[float] = mapped_column(Float, nullable=False)
    z_pen_up_mm: Mapped[float] = mapped_column(Float, nullable=False)
    z_pen_down_mm: Mapped[float] = mapped_column(Float, nullable=False)
    paper_thickness_mm: Mapped[float] = mapped_column(Float, default=0.1, nullable=False)
    verified_by_user: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    measurements_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    machine: Mapped["MachineProfileRecord"] = relationship(back_populates="calibrations")


class WritingJobRecord(Base):
    """Represents a generated G-code print/plot job and its reproducibility metadata."""

    __tablename__ = "writing_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="CREATED", nullable=False)
    document_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    handwriting_profile_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    machine_profile_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    calibration_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    trajectories_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    gcode_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    validation_report_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    generation_settings_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    estimated_duration_s: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    total_path_length_mm: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    pen_lifts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    project: Mapped[Optional["ProjectRecord"]] = relationship(back_populates="writing_jobs")
    logs: Mapped[list["JobLogRecord"]] = relationship(
        back_populates="job", cascade="all, delete-orphan"
    )


class JobLogRecord(Base):
    """Per-job audit and generation log entries."""

    __tablename__ = "job_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(
        ForeignKey("writing_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    level: Mapped[str] = mapped_column(String(16), default="INFO", nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    job: Mapped["WritingJobRecord"] = relationship(back_populates="logs")


class AppSettingRecord(Base):
    """Key-value store for persistent application settings."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )


class SavedStylePresetRecord(Base):
    """Stores reusable user-saved Handwriting Style & Humanization presets."""

    __tablename__ = "saved_handwriting_styles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    humanization_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )


class DiagramLibraryRecord(Base):
    """Reusable structured vector diagram asset stored in the Diagram Library (D section)."""

    __tablename__ = "diagram_library"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    diagram_uid: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    source_document: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    source_page: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    diagram_type: Mapped[str] = mapped_column(String(64), default="block_diagram", nullable=False)
    component_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    text_extraction_complete: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    diagram_json: Mapped[str] = mapped_column(Text, nullable=False)
    thumbnail_b64: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )
