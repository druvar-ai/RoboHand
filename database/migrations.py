"""Versioned SQLite database schema migrations."""

from __future__ import annotations

import logging
from typing import Callable

from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.orm import Session

from core.exceptions import DatabaseError
from database.base import Base, create_session_factory
from database.models import SchemaMigrationRecord

logger = logging.getLogger(__name__)

MigrationFn = Callable[[Engine], None]


def _migration_v1_initial_schema(engine: Engine) -> None:
    """Create initial tables from SQLAlchemy metadata."""
    Base.metadata.create_all(bind=engine)


def _migration_v2_indexes_and_integrity(engine: Engine) -> None:
    """Ensure helpful composite indexes exist for job history and logs."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_writing_jobs_created_at "
                "ON writing_jobs (created_at DESC)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS idx_job_logs_job_created "
                "ON job_logs (job_id, created_at ASC)"
            )
        )


def _migration_v3_page_settings_persistence(engine: Engine) -> None:
    """Add page_config_json column to projects table for page/ruled/scale persistence."""
    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(projects)")).fetchall()}
        if "page_config_json" not in cols:
            conn.execute(
                text("ALTER TABLE projects ADD COLUMN page_config_json TEXT NOT NULL DEFAULT '{}'")
            )


def _migration_v4_multi_sample_and_styles(engine: Engine) -> None:
    """Safely upgrade handwriting_profiles for multi-sample learning and add samples & saved styles tables."""
    with engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(handwriting_profiles)")).fetchall()}
        additions = [
            ("profile_version", "INTEGER NOT NULL DEFAULT 1"),
            ("samples_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("connection_patterns_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("feature_distributions_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("coverage_json", "TEXT NOT NULL DEFAULT '{}'"),
        ]
        for col_name, col_def in additions:
            if col_name not in cols:
                conn.execute(text(f"ALTER TABLE handwriting_profiles ADD COLUMN {col_name} {col_def}"))

    for tbl in ("handwriting_samples", "saved_handwriting_styles"):
        if tbl in Base.metadata.tables:
            Base.metadata.tables[tbl].create(bind=engine, checkfirst=True)


def _migration_v5_diagram_library(engine: Engine) -> None:
    """Create reusable diagram_library table preserving full structured vector diagrams."""
    if "diagram_library" in Base.metadata.tables:
        Base.metadata.tables["diagram_library"].create(bind=engine, checkfirst=True)


MIGRATIONS: list[tuple[int, str, MigrationFn]] = [
    (1, "initial_schema", _migration_v1_initial_schema),
    (2, "indexes_and_integrity", _migration_v2_indexes_and_integrity),
    (3, "page_settings_persistence", _migration_v3_page_settings_persistence),
    (4, "multi_sample_and_styles", _migration_v4_multi_sample_and_styles),
    (5, "diagram_library", _migration_v5_diagram_library),
]


def run_migrations(engine: Engine) -> int:
    """Apply pending schema migrations inside transactions and return current version."""
    try:
        inspector = inspect(engine)
        if not inspector.has_table("schema_migrations"):
            Base.metadata.tables["schema_migrations"].create(bind=engine, checkfirst=True)

        session_factory = create_session_factory(engine)
        with session_factory() as session:
            applied = set(session.scalars(select(SchemaMigrationRecord.version)).all())

        current_version = max(applied, default=0)
        for version, name, fn in MIGRATIONS:
            if version in applied:
                continue
            logger.info("Applying database migration v%d: %s", version, name)
            fn(engine)
            with session_factory() as session:
                session.add(SchemaMigrationRecord(version=version, name=name))
                session.commit()
            current_version = version

        return current_version
    except Exception as exc:
        raise DatabaseError(f"Failed running database migrations: {exc}") from exc


def get_schema_version(engine: Engine) -> int:
    """Return highest applied schema migration version."""
    inspector = inspect(engine)
    if not inspector.has_table("schema_migrations"):
        return 0
    factory = create_session_factory(engine)
    with factory() as session:
        applied = list(session.scalars(select(SchemaMigrationRecord.version)).all())
        return max(applied, default=0)
