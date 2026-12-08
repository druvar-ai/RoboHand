"""Repository layer for safe transactional database persistence."""

from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from database.base import session_scope
from database.models import (
    AppSettingRecord,
    CalibrationRecord,
    CharacterTemplateRecord,
    DiagramLibraryRecord,
    DocumentRecord,
    HandwritingProfileRecord,
    HandwritingSampleRecord,
    JobLogRecord,
    MachineProfileRecord,
    ProjectRecord,
    SavedStylePresetRecord,
    WritingJobRecord,
)


class DatabaseRepository:
    """Provides CRUD operations across all application entities."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

    # --- Projects ---
    def create_project(
        self,
        name: str,
        project_dir: str,
        description: str = "",
        settings: dict[str, Any] | None = None,
    ) -> ProjectRecord:
        with session_scope(self._factory) as session:
            record = ProjectRecord(
                name=name,
                description=description,
                project_dir=project_dir,
                settings_json=json.dumps(settings or {}),
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            return record

    def list_projects(self) -> list[ProjectRecord]:
        with session_scope(self._factory) as session:
            return list(session.scalars(select(ProjectRecord).order_by(desc(ProjectRecord.updated_at))).all())

    def get_project(self, project_id: int) -> Optional[ProjectRecord]:
        with session_scope(self._factory) as session:
            return session.get(ProjectRecord, project_id)

    def update_project_links(
        self,
        project_id: int,
        *,
        active_profile_id: Optional[int] = None,
        active_machine_id: Optional[int] = None,
        settings: dict[str, Any] | None = None,
        page_config: dict[str, Any] | None = None,
    ) -> Optional[ProjectRecord]:
        with session_scope(self._factory) as session:
            record = session.get(ProjectRecord, project_id)
            if record is None:
                return None
            if active_profile_id is not None:
                record.active_profile_id = active_profile_id
            if active_machine_id is not None:
                record.active_machine_id = active_machine_id
            if settings is not None:
                record.settings_json = json.dumps(settings)
            if page_config is not None:
                record.page_config_json = json.dumps(page_config)
            session.flush()
            session.refresh(record)
            return record

    def delete_project(self, project_id: int) -> bool:
        with session_scope(self._factory) as session:
            record = session.get(ProjectRecord, project_id)
            if record is None:
                return False
            session.delete(record)
            return True

    # --- Documents ---
    def add_document(
        self,
        project_id: int,
        title: str,
        source_type: str,
        text_file_path: str,
        char_count: int,
        page_count: int,
        source_path: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> DocumentRecord:
        with session_scope(self._factory) as session:
            record = DocumentRecord(
                project_id=project_id,
                title=title,
                source_type=source_type,
                source_path=source_path,
                text_file_path=text_file_path,
                char_count=char_count,
                page_count=page_count,
                metadata_json=json.dumps(metadata or {}),
            )
            session.add(record)
            session.flush()
            session.refresh(record)
            return record

    def list_documents(self, project_id: int) -> list[DocumentRecord]:
        with session_scope(self._factory) as session:
            stmt = (
                select(DocumentRecord)
                .where(DocumentRecord.project_id == project_id)
                .order_by(desc(DocumentRecord.updated_at))
            )
            return list(session.scalars(stmt).all())

    # --- Handwriting Profiles & Templates ---
    def upsert_handwriting_profile(
        self,
        name: str,
        profile_json_path: str,
        features: dict[str, Any],
        overall_confidence: float,
        template_count: int,
        description: str = "",
        sample_image_path: str | None = None,
        cleaned_image_path: str | None = None,
        profile_version: int = 2,
        samples: list[dict[str, Any]] | None = None,
        connection_patterns: list[dict[str, Any]] | None = None,
        feature_distributions: dict[str, Any] | None = None,
        coverage_report: dict[str, Any] | None = None,
    ) -> HandwritingProfileRecord:
        with session_scope(self._factory) as session:
            existing = session.scalar(
                select(HandwritingProfileRecord).where(HandwritingProfileRecord.name == name)
            )
            if existing is None:
                record = HandwritingProfileRecord(
                    name=name,
                    description=description,
                    profile_version=profile_version,
                    sample_image_path=sample_image_path,
                    cleaned_image_path=cleaned_image_path,
                    profile_json_path=profile_json_path,
                    features_json=json.dumps(features),
                    samples_json=json.dumps(samples or []),
                    connection_patterns_json=json.dumps(connection_patterns or []),
                    feature_distributions_json=json.dumps(feature_distributions or {}),
                    coverage_json=json.dumps(coverage_report or {}),
                    template_count=template_count,
                    overall_confidence=overall_confidence,
                )
                session.add(record)
            else:
                record = existing
                record.description = description
                record.profile_version = profile_version
                record.sample_image_path = sample_image_path or record.sample_image_path
                record.cleaned_image_path = cleaned_image_path or record.cleaned_image_path
                record.profile_json_path = profile_json_path
                record.features_json = json.dumps(features)
                if samples is not None:
                    record.samples_json = json.dumps(samples)
                if connection_patterns is not None:
                    record.connection_patterns_json = json.dumps(connection_patterns)
                if feature_distributions is not None:
                    record.feature_distributions_json = json.dumps(feature_distributions)
                if coverage_report is not None:
                    record.coverage_json = json.dumps(coverage_report)
                record.template_count = template_count
                record.overall_confidence = overall_confidence
            session.flush()
            session.refresh(record)
            return record

    def replace_profile_samples(
        self,
        profile_id: int,
        samples: list[dict[str, Any]],
    ) -> int:
        with session_scope(self._factory) as session:
            existing = list(
                session.scalars(
                    select(HandwritingSampleRecord).where(
                        HandwritingSampleRecord.profile_id == profile_id
                    )
                ).all()
            )
            for item in existing:
                session.delete(item)
            session.flush()

            for idx, s in enumerate(samples):
                session.add(
                    HandwritingSampleRecord(
                        profile_id=profile_id,
                        sample_id=s["sample_id"],
                        original_path=s["original_path"],
                        processed_path=s.get("processed_path"),
                        transcript=s.get("transcript", ""),
                        rotation_deg=int(s.get("rotation_deg", 0)),
                        crop_rect_json=json.dumps(s.get("crop_rect")),
                        include_in_aggregation=bool(s.get("include_in_aggregation", True)),
                        status=str(s.get("status", "pending")),
                        quality_score=float(s.get("quality_score", 0.0)),
                        blur_score=float(s.get("blur_score", 0.0)),
                        char_count=int(s.get("char_count", 0)),
                        order_index=idx,
                        features_json=json.dumps(s.get("features")),
                        warnings_json=json.dumps(s.get("warnings", [])),
                    )
                )
            return len(samples)

    def list_profile_samples(self, profile_id: int) -> list[HandwritingSampleRecord]:
        with session_scope(self._factory) as session:
            stmt = (
                select(HandwritingSampleRecord)
                .where(HandwritingSampleRecord.profile_id == profile_id)
                .order_by(HandwritingSampleRecord.order_index)
            )
            return list(session.scalars(stmt).all())

    def replace_profile_templates(
        self,
        profile_id: int,
        templates: list[dict[str, Any]],
    ) -> int:
        with session_scope(self._factory) as session:
            existing = list(
                session.scalars(
                    select(CharacterTemplateRecord).where(
                        CharacterTemplateRecord.profile_id == profile_id
                    )
                ).all()
            )
            for item in existing:
                session.delete(item)
            session.flush()

            for tpl in templates:
                session.add(
                    CharacterTemplateRecord(
                        profile_id=profile_id,
                        character=tpl["character"],
                        variant_index=tpl.get("variant_index", 0),
                        stroke_count=tpl.get("stroke_count", 0),
                        width_norm=tpl.get("width_norm", 0.5),
                        height_norm=tpl.get("height_norm", 1.0),
                        confidence=tpl.get("confidence", 0.5),
                        is_inferred=tpl.get("is_inferred", True),
                        strokes_json=json.dumps(tpl["strokes"]),
                    )
                )
            profile = session.get(HandwritingProfileRecord, profile_id)
            if profile is not None:
                profile.template_count = len(templates)
            return len(templates)

    def list_handwriting_profiles(self) -> list[HandwritingProfileRecord]:
        with session_scope(self._factory) as session:
            return list(
                session.scalars(
                    select(HandwritingProfileRecord).order_by(desc(HandwritingProfileRecord.updated_at))
                ).all()
            )

    def get_handwriting_profile(self, profile_id: int) -> Optional[HandwritingProfileRecord]:
        with session_scope(self._factory) as session:
            return session.get(HandwritingProfileRecord, profile_id)

    def delete_handwriting_profile(self, profile_id: int) -> bool:
        with session_scope(self._factory) as session:
            record = session.get(HandwritingProfileRecord, profile_id)
            if record is None:
                return False
            session.delete(record)
            return True

    def list_profile_templates(self, profile_id: int) -> list[CharacterTemplateRecord]:
        with session_scope(self._factory) as session:
            stmt = (
                select(CharacterTemplateRecord)
                .where(CharacterTemplateRecord.profile_id == profile_id)
                .order_by(CharacterTemplateRecord.character, CharacterTemplateRecord.variant_index)
            )
            return list(session.scalars(stmt).all())

    # --- Machine Profiles & Calibrations ---
    def upsert_machine_profile(
        self,
        name: str,
        model_name: str,
        profile_json_path: str,
        config_dict: dict[str, Any],
        is_calibrated: bool = False,
    ) -> MachineProfileRecord:
        with session_scope(self._factory) as session:
            existing = session.scalar(
                select(MachineProfileRecord).where(MachineProfileRecord.name == name)
            )
            if existing is None:
                record = MachineProfileRecord(
                    name=name,
                    model_name=model_name,
                    profile_json_path=profile_json_path,
                    is_calibrated=is_calibrated,
                    config_json=json.dumps(config_dict),
                )
                session.add(record)
            else:
                record = existing
                record.model_name = model_name
                record.profile_json_path = profile_json_path
                record.is_calibrated = is_calibrated
                record.config_json = json.dumps(config_dict)
            session.flush()
            session.refresh(record)
            return record

    def list_machine_profiles(self) -> list[MachineProfileRecord]:
        with session_scope(self._factory) as session:
            return list(session.scalars(select(MachineProfileRecord).order_by(MachineProfileRecord.id)).all())

    def add_calibration_record(
        self,
        machine_id: int,
        operation_name: str,
        origin_x_mm: float,
        origin_y_mm: float,
        z_pen_up_mm: float,
        z_pen_down_mm: float,
        paper_thickness_mm: float,
        verified_by_user: bool,
        notes: str = "",
        measurements: dict[str, Any] | None = None,
    ) -> CalibrationRecord:
        with session_scope(self._factory) as session:
            record = CalibrationRecord(
                machine_id=machine_id,
                operation_name=operation_name,
                origin_x_mm=origin_x_mm,
                origin_y_mm=origin_y_mm,
                z_pen_up_mm=z_pen_up_mm,
                z_pen_down_mm=z_pen_down_mm,
                paper_thickness_mm=paper_thickness_mm,
                verified_by_user=verified_by_user,
                notes=notes,
                measurements_json=json.dumps(measurements or {}),
            )
            session.add(record)
            machine = session.get(MachineProfileRecord, machine_id)
            if machine is not None and verified_by_user:
                machine.is_calibrated = True
            session.flush()
            session.refresh(record)
            return record

    def list_calibration_records(self, machine_id: int) -> list[CalibrationRecord]:
        with session_scope(self._factory) as session:
            stmt = (
                select(CalibrationRecord)
                .where(CalibrationRecord.machine_id == machine_id)
                .order_by(desc(CalibrationRecord.created_at))
            )
            return list(session.scalars(stmt).all())

    # --- Writing Jobs & Logs ---
    def create_writing_job(
        self,
        name: str,
        status: str,
        project_id: Optional[int] = None,
        document_id: Optional[int] = None,
        handwriting_profile_id: Optional[int] = None,
        machine_profile_id: Optional[int] = None,
        calibration_id: Optional[int] = None,
        trajectories_path: Optional[str] = None,
        gcode_path: Optional[str] = None,
        validation_report: dict[str, Any] | None = None,
        generation_settings: dict[str, Any] | None = None,
        page_count: int = 1,
        estimated_duration_s: float = 0.0,
        total_path_length_mm: float = 0.0,
        pen_lifts: int = 0,
    ) -> WritingJobRecord:
        with session_scope(self._factory) as session:
            job = WritingJobRecord(
                project_id=project_id,
                name=name,
                status=status,
                document_id=document_id,
                handwriting_profile_id=handwriting_profile_id,
                machine_profile_id=machine_profile_id,
                calibration_id=calibration_id,
                trajectories_path=trajectories_path,
                gcode_path=gcode_path,
                validation_report_json=json.dumps(validation_report or {}),
                generation_settings_json=json.dumps(generation_settings or {}),
                page_count=page_count,
                estimated_duration_s=estimated_duration_s,
                total_path_length_mm=total_path_length_mm,
                pen_lifts=pen_lifts,
            )
            session.add(job)
            session.flush()
            session.refresh(job)
            return job

    def update_job_status(self, job_id: int, status: str, gcode_path: str | None = None) -> None:
        with session_scope(self._factory) as session:
            job = session.get(WritingJobRecord, job_id)
            if job is not None:
                job.status = status
                if gcode_path is not None:
                    job.gcode_path = gcode_path

    def list_writing_jobs(self, limit: int = 100) -> list[WritingJobRecord]:
        with session_scope(self._factory) as session:
            stmt = select(WritingJobRecord).order_by(desc(WritingJobRecord.created_at)).limit(limit)
            return list(session.scalars(stmt).all())

    def add_job_log(self, job_id: int, message: str, level: str = "INFO") -> JobLogRecord:
        with session_scope(self._factory) as session:
            entry = JobLogRecord(job_id=job_id, level=level, message=message)
            session.add(entry)
            session.flush()
            session.refresh(entry)
            return entry

    def list_job_logs(self, job_id: int) -> list[JobLogRecord]:
        with session_scope(self._factory) as session:
            stmt = (
                select(JobLogRecord)
                .where(JobLogRecord.job_id == job_id)
                .order_by(JobLogRecord.created_at)
            )
            return list(session.scalars(stmt).all())

    # --- App Settings ---
    def set_setting(self, key: str, value: Any) -> None:
        with session_scope(self._factory) as session:
            existing = session.get(AppSettingRecord, key)
            encoded = json.dumps(value)
            if existing is None:
                session.add(AppSettingRecord(key=key, value_json=encoded))
            else:
                existing.value_json = encoded

    def get_setting(self, key: str, default: Any = None) -> Any:
        with session_scope(self._factory) as session:
            record = session.get(AppSettingRecord, key)
            if record is None:
                return default
            return json.loads(record.value_json)

    # --- Saved Custom Handwriting Styles ---
    def save_custom_style(
        self,
        name: str,
        humanization: dict[str, Any],
        description: str = "",
    ) -> SavedStylePresetRecord:
        with session_scope(self._factory) as session:
            existing = session.scalar(
                select(SavedStylePresetRecord).where(SavedStylePresetRecord.name == name)
            )
            encoded = json.dumps(humanization)
            if existing is None:
                rec = SavedStylePresetRecord(
                    name=name,
                    description=description,
                    humanization_json=encoded,
                )
                session.add(rec)
            else:
                rec = existing
                rec.description = description
                rec.humanization_json = encoded
            session.flush()
            session.refresh(rec)
            return rec

    def list_custom_styles(self) -> list[SavedStylePresetRecord]:
        with session_scope(self._factory) as session:
            return list(
                session.scalars(
                    select(SavedStylePresetRecord).order_by(SavedStylePresetRecord.name)
                ).all()
            )

    def get_custom_style(self, name: str) -> Optional[SavedStylePresetRecord]:
        with session_scope(self._factory) as session:
            return session.scalar(
                select(SavedStylePresetRecord).where(SavedStylePresetRecord.name == name)
            )

    def delete_custom_style(self, name: str) -> bool:
        with session_scope(self._factory) as session:
            rec = session.scalar(
                select(SavedStylePresetRecord).where(SavedStylePresetRecord.name == name)
            )
            if rec is None:
                return False
            session.delete(rec)
            return True

    # --- Reusable Diagram Library (D section) ---
    def save_diagram_to_library(
        self,
        diagram,
        *,
        name: str | None = None,
        source_document: str = "",
        diagram_uid: str | None = None,
    ) -> DiagramLibraryRecord:
        import uuid

        uid = diagram_uid or f"dlib_{uuid.uuid4().hex[:10]}"
        comp_cnt = (
            len(diagram.active_shapes())
            + len(diagram.active_connectors())
            + len(diagram.active_labels())
        )
        labels = diagram.active_labels()
        text_complete = bool(labels) and not any(l.source == "manual_placeholder" for l in labels)
        display_name = (
            name.strip()
            if name and name.strip()
            else (diagram.caption.strip()[:72] if getattr(diagram, "caption", "").strip() else f"Diagram ({diagram.id})")
        )
        encoded_json = diagram.model_dump_json()

        with session_scope(self._factory) as session:
            existing = session.scalar(
                select(DiagramLibraryRecord).where(DiagramLibraryRecord.diagram_uid == uid)
            )
            if existing is None:
                rec = DiagramLibraryRecord(
                    diagram_uid=uid,
                    name=display_name,
                    source_document=source_document.strip(),
                    source_page=int(diagram.page_number),
                    diagram_type=str(diagram.diagram_type),
                    component_count=comp_cnt,
                    text_extraction_complete=text_complete,
                    diagram_json=encoded_json,
                    thumbnail_b64=diagram.thumbnail_b64 or "",
                )
                session.add(rec)
            else:
                rec = existing
                rec.name = display_name
                if source_document.strip():
                    rec.source_document = source_document.strip()
                rec.source_page = int(diagram.page_number)
                rec.diagram_type = str(diagram.diagram_type)
                rec.component_count = comp_cnt
                rec.text_extraction_complete = text_complete
                rec.diagram_json = encoded_json
                rec.thumbnail_b64 = diagram.thumbnail_b64 or rec.thumbnail_b64
            session.flush()
            session.refresh(rec)
            return rec

    def list_library_diagrams(
        self,
        *,
        search: str = "",
        source_document: str = "",
    ) -> list[DiagramLibraryRecord]:
        with session_scope(self._factory) as session:
            stmt = select(DiagramLibraryRecord).order_by(desc(DiagramLibraryRecord.updated_at))
            rows = list(session.scalars(stmt).all())
            q = search.strip().lower()
            src_filter = source_document.strip().lower()
            out: list[DiagramLibraryRecord] = []
            for r in rows:
                if src_filter and src_filter != "all" and r.source_document.lower() != src_filter:
                    continue
                if q and (
                    q not in r.name.lower()
                    and q not in r.source_document.lower()
                    and q not in r.diagram_type.lower()
                ):
                    continue
                out.append(r)
            return out

    def get_library_diagram(self, diagram_uid: str) -> Optional[DiagramLibraryRecord]:
        with session_scope(self._factory) as session:
            return session.scalar(
                select(DiagramLibraryRecord).where(DiagramLibraryRecord.diagram_uid == diagram_uid)
            )

    def rename_library_diagram(self, diagram_uid: str, new_name: str) -> Optional[DiagramLibraryRecord]:
        clean = new_name.strip()
        if not clean:
            return None
        with session_scope(self._factory) as session:
            rec = session.scalar(
                select(DiagramLibraryRecord).where(DiagramLibraryRecord.diagram_uid == diagram_uid)
            )
            if rec is None:
                return None
            rec.name = clean
            session.flush()
            session.refresh(rec)
            return rec

    def duplicate_library_diagram(
        self,
        diagram_uid: str,
        *,
        new_name: str | None = None,
    ) -> Optional[DiagramLibraryRecord]:
        import uuid

        src = self.get_library_diagram(diagram_uid)
        if src is None:
            return None
        new_uid = f"dlib_{uuid.uuid4().hex[:10]}"
        dup_name = new_name.strip() if new_name and new_name.strip() else f"{src.name} (Copy)"
        with session_scope(self._factory) as session:
            rec = DiagramLibraryRecord(
                diagram_uid=new_uid,
                name=dup_name,
                source_document=src.source_document,
                source_page=src.source_page,
                diagram_type=src.diagram_type,
                component_count=src.component_count,
                text_extraction_complete=src.text_extraction_complete,
                diagram_json=src.diagram_json,
                thumbnail_b64=src.thumbnail_b64,
            )
            session.add(rec)
            session.flush()
            session.refresh(rec)
            return rec

    def delete_library_diagram(self, diagram_uid: str) -> bool:
        with session_scope(self._factory) as session:
            rec = session.scalar(
                select(DiagramLibraryRecord).where(DiagramLibraryRecord.diagram_uid == diagram_uid)
            )
            if rec is None:
                return False
            session.delete(rec)
            return True
