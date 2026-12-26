"""Project lifecycle management for saving and reopening local HandWrite Studio projects."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.diagram.diagram_models import DetectedDiagram, DrawingDocument
from core.document.models import ExtractedDocument
from core.document.semantic_document import SemanticDocument, build_semantic_document
from core.exceptions import ProjectError
from core.gcode.models import GCodeGenerationConfig, GeneratedGCode
from core.geometry.strokes import DocumentTrajectories
from core.handwriting.page_config import PageConfig
from core.handwriting.profile import HandwritingProfile
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile
from core.security import atomic_write_text, resolve_safe_path, sanitize_filename
from database.models import ProjectRecord
from database.repositories import DatabaseRepository

logger = logging.getLogger(__name__)


@dataclass
class ActiveProjectState:
    """In-memory representation of the currently open project and working artifacts."""

    project_id: int | None = None
    name: str = "Unsaved Workspace"
    description: str = ""
    project_dir: Path | None = None

    document_title: str = "Untitled Document"
    document_text: str = ""
    extracted_document: ExtractedDocument | None = None
    detected_diagrams: list[DetectedDiagram] = field(default_factory=list)
    selected_diagram_id: str | None = None
    drawing_document: DrawingDocument | None = None
    semantic_document: SemanticDocument | None = None
    source_sample_path: str | None = None
    cleaned_sample_path: str | None = None

    active_profile_id: int | None = None
    active_profile: HandwritingProfile | None = None
    active_machine_id: int | None = None
    active_machine: MachineProfile | None = None

    synthesis_config: SynthesisConfig = field(default_factory=SynthesisConfig)
    page_config: PageConfig = field(default_factory=PageConfig)
    gcode_config: GCodeGenerationConfig = field(default_factory=GCodeGenerationConfig)

    trajectories: DocumentTrajectories | None = None
    generated_gcode: GeneratedGCode | None = None
    selected_page_index: int = 0
    selected_element_kind: str = ""
    selected_element_id: str = ""
    preview_zoom: float = 1.0
    preview_approved: bool = False
    gcode_outdated: bool = False
    gcode_outdated_reason: str = ""
    _text_revision: int = 0
    generated_text_revision: int = -1
    editor_undo_stack: list[dict[str, Any]] = field(default_factory=list)
    editor_redo_stack: list[dict[str, Any]] = field(default_factory=list)
    dirty: bool = False

    def mark_preview_approved(self, approved: bool = True) -> None:
        """Record whether the user explicitly approved the current handwriting preview."""
        self.preview_approved = bool(approved)

    def mark_gcode_outdated(self, reason: str = "Document geometry modified.") -> None:
        """Invalidate preview approval and previously generated G-code whenever document geometry changes."""
        self.preview_approved = False
        if self.generated_gcode is not None:
            self.gcode_outdated = True
            self.gcode_outdated_reason = reason


class ProjectManager:
    """Handles creating, saving, and reopening projects across SQLite and filesystem."""

    MANIFEST_NAME = "project_manifest.json"

    def __init__(self, projects_root: Path, repo: DatabaseRepository) -> None:
        self.projects_root = Path(projects_root).resolve()
        self.projects_root.mkdir(parents=True, exist_ok=True)
        self.repo = repo

    def create_project(
        self,
        name: str,
        description: str = "",
        *,
        active_machine: MachineProfile | None = None,
        active_machine_id: int | None = None,
    ) -> ActiveProjectState:
        clean_name = name.strip()
        if not clean_name:
            raise ProjectError("Project name cannot be empty.")

        slug = sanitize_filename(clean_name, fallback="project")
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        folder_name = f"{slug}_{ts}"
        project_dir = resolve_safe_path(self.projects_root, folder_name)
        project_dir.mkdir(parents=True, exist_ok=True)
        (project_dir / "samples").mkdir(exist_ok=True)
        (project_dir / "gcode").mkdir(exist_ok=True)

        rec = self.repo.create_project(
            name=clean_name,
            project_dir=str(project_dir),
            description=description,
        )
        if active_machine_id is not None:
            self.repo.update_project_links(rec.id, active_machine_id=active_machine_id)

        state = ActiveProjectState(
            project_id=rec.id,
            name=clean_name,
            description=description,
            project_dir=project_dir,
            active_machine_id=active_machine_id,
            active_machine=active_machine,
        )
        self.save_project(state)
        logger.info("Created project '%s' (id=%d) at %s", clean_name, rec.id, project_dir)
        return state

    def save_project(self, state: ActiveProjectState) -> Path:
        if state.project_dir is None or state.project_id is None:
            raise ProjectError("No active saved project directory; create a project first.")

        pdir = resolve_safe_path(self.projects_root, state.project_dir)
        pdir.mkdir(parents=True, exist_ok=True)

        doc_file = pdir / "document.txt"
        atomic_write_text(doc_file, state.document_text)

        traj_file: str | None = None
        if state.trajectories is not None and state.drawing_document is None:
            t_path = pdir / "trajectories.json"
            atomic_write_text(t_path, state.trajectories.model_dump_json())
            traj_file = str(t_path)

        gcode_file: str | None = None
        if state.generated_gcode is not None:
            g_path = pdir / "gcode" / "latest_output.gcode"
            atomic_write_text(g_path, state.generated_gcode.combined_gcode)
            gcode_file = str(g_path)

        if state.extracted_document is not None:
            atomic_write_text(
                pdir / "extracted_document.json",
                state.extracted_document.model_dump_json(),
            )
        atomic_write_text(
            pdir / "diagrams.json",
            json.dumps([d.model_dump(mode="json") for d in state.detected_diagrams]),
        )
        if state.drawing_document is not None:
            atomic_write_text(
                pdir / "drawing_document.json",
                state.drawing_document.model_dump_json(
                    exclude={"pages": {"__all__": {"handwriting_strokes", "diagram_strokes"}}}
                ),
            )
            state.semantic_document = build_semantic_document(
                state.drawing_document,
                title=state.document_title or state.name,
                profile_id=state.active_profile_id,
                page_config=state.page_config,
                detected_diagrams=state.detected_diagrams,
            )
        if state.semantic_document is not None:
            atomic_write_text(
                pdir / "semantic_document.json",
                state.semantic_document.model_dump_json(),
            )

        manifest: dict[str, Any] = {
            "project_id": state.project_id,
            "name": state.name,
            "description": state.description,
            "document_title": state.document_title,
            "source_sample_path": state.source_sample_path,
            "cleaned_sample_path": state.cleaned_sample_path,
            "active_profile_id": state.active_profile_id,
            "active_machine_id": state.active_machine_id,
            "synthesis_config": state.synthesis_config.model_dump(mode="json"),
            "page_config": state.page_config.model_dump(mode="json"),
            "gcode_config": state.gcode_config.model_dump(mode="json"),
            "trajectories_path": traj_file,
            "gcode_path": gcode_file,
            "selected_page_index": int(state.selected_page_index),
            "selected_element_kind": str(state.selected_element_kind),
            "selected_element_id": str(state.selected_element_id),
            "preview_zoom": float(state.preview_zoom),
            "preview_approved": bool(state.preview_approved),
            "gcode_outdated": bool(state.gcode_outdated),
            "gcode_outdated_reason": str(state.gcode_outdated_reason),
            "text_revision": int(getattr(state, "_text_revision", 0)),
            "generated_text_revision": int(getattr(state, "generated_text_revision", -1)),
            "editor_undo_stack": state.editor_undo_stack[-20:],
            "editor_redo_stack": state.editor_redo_stack[-20:],
            "saved_at": datetime.now(timezone.utc).isoformat(),
        }
        manifest_path = pdir / self.MANIFEST_NAME
        atomic_write_text(manifest_path, json.dumps(manifest, indent=2))

        self.repo.update_project_links(
            state.project_id,
            active_profile_id=state.active_profile_id,
            active_machine_id=state.active_machine_id,
            settings={
                "synthesis_config": manifest["synthesis_config"],
                "gcode_config": manifest["gcode_config"],
            },
            page_config=manifest["page_config"],
        )
        state.dirty = False
        self.clear_autosave()
        logger.info("Saved project '%s' (id=%d)", state.name, state.project_id)
        return manifest_path

    def save_as_project(
        self,
        state: ActiveProjectState,
        new_name: str,
        description: str = "",
    ) -> ActiveProjectState:
        """Clone current active workspace state into a brand-new saved project directory and DB record."""
        clean_name = new_name.strip()
        if not clean_name:
            raise ProjectError("New project name cannot be empty.")
        created = self.create_project(
            clean_name,
            description=description or state.description,
            active_machine=state.active_machine,
            active_machine_id=state.active_machine_id,
        )
        state.project_id = created.project_id
        state.name = created.name
        state.project_dir = created.project_dir
        if description:
            state.description = description
        state.document_title = clean_name
        self.save_project(state)
        return state

    @property
    def autosave_file_path(self) -> Path:
        return self.projects_root / ".autosave" / "recovery_state.json"

    def write_autosave(self, state: ActiveProjectState) -> Path | None:
        """Persist crash-safe autosave snapshot of active document, semantic tree, and settings."""
        if state.drawing_document is None and not state.document_text.strip():
            return None
        if state.drawing_document is not None and state.semantic_document is None:
            state.semantic_document = build_semantic_document(
                state.drawing_document,
                title=state.document_title or state.name,
                profile_id=state.active_profile_id,
                page_config=state.page_config,
                detected_diagrams=state.detected_diagrams,
            )
        payload: dict[str, Any] = {
            "version": 1,
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "project_id": state.project_id,
            "name": state.name,
            "description": state.description,
            "document_title": state.document_title,
            "document_text": state.document_text,
            "active_profile_id": state.active_profile_id,
            "active_machine_id": state.active_machine_id,
            "page_config": state.page_config.model_dump(mode="json"),
            "synthesis_config": state.synthesis_config.model_dump(mode="json"),
            "gcode_config": state.gcode_config.model_dump(mode="json"),
            "drawing_document": (
                state.drawing_document.model_dump(
                    mode="json",
                    exclude={"pages": {"__all__": {"handwriting_strokes", "diagram_strokes"}}},
                )
                if state.drawing_document
                else None
            ),
            "semantic_document": state.semantic_document.model_dump(mode="json") if state.semantic_document else None,
            "detected_diagrams": [d.model_dump(mode="json") for d in state.detected_diagrams],
            "selected_page_index": int(state.selected_page_index),
            "selected_element_kind": str(state.selected_element_kind),
            "selected_element_id": str(state.selected_element_id),
            "preview_approved": bool(state.preview_approved),
            "gcode_outdated": bool(state.gcode_outdated),
            "gcode_outdated_reason": str(state.gcode_outdated_reason),
            "text_revision": int(getattr(state, "_text_revision", 0)),
            "generated_text_revision": int(getattr(state, "generated_text_revision", -1)),
        }
        target = self.autosave_file_path
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, json.dumps(payload))
        return target

    def has_recovery_snapshot(self) -> bool:
        return self.autosave_file_path.exists()

    def clear_autosave(self) -> None:
        try:
            if self.autosave_file_path.exists():
                self.autosave_file_path.unlink()
        except Exception:
            pass

    def recover_autosave(
        self,
        *,
        default_machine: MachineProfile | None = None,
        default_machine_id: int | None = None,
    ) -> ActiveProjectState | None:
        """Restore crash-recovery snapshot into an ActiveProjectState preserving edits & semantic content."""
        path = self.autosave_file_path
        if not path.exists():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        drawing_doc = (
            DrawingDocument.model_validate(raw["drawing_document"])
            if raw.get("drawing_document")
            else None
        )
        if drawing_doc is not None:
            for i_pg, pg_obj in enumerate(drawing_doc.pages):
                pg_obj.page_index = i_pg
                if not pg_obj.handwriting_strokes and pg_obj.text_blocks:
                    pg_obj.sync_flat_strokes()
        sem_doc = (
            SemanticDocument.model_validate(raw["semantic_document"])
            if raw.get("semantic_document")
            else None
        )
        detected = [DetectedDiagram.model_validate(d) for d in raw.get("detected_diagrams", [])]
        synth_cfg = (
            SynthesisConfig.model_validate(raw["synthesis_config"])
            if raw.get("synthesis_config")
            else SynthesisConfig()
        )
        page_cfg = (
            PageConfig.model_validate(raw["page_config"])
            if raw.get("page_config")
            else PageConfig()
        )
        gcode_cfg = (
            GCodeGenerationConfig.model_validate(raw["gcode_config"])
            if raw.get("gcode_config")
            else GCodeGenerationConfig()
        )
        pid = raw.get("project_id")
        pdir: Path | None = None
        if pid is not None:
            prec = self.repo.get_project(int(pid))
            if prec and Path(prec.project_dir).exists():
                pdir = Path(prec.project_dir).resolve()

        profile_id = raw.get("active_profile_id")
        profile = None
        if profile_id is not None:
            pr = self.repo.get_handwriting_profile(int(profile_id))
            if pr and Path(pr.profile_json_path).exists():
                profile = HandwritingProfile.load_json(Path(pr.profile_json_path))

        machine_id = raw.get("active_machine_id") or default_machine_id
        machine = default_machine
        if machine_id is not None:
            for mrec in self.repo.list_machine_profiles():
                if mrec.id == int(machine_id):
                    machine = MachineProfile.model_validate_json(mrec.config_json)
                    break

        trajectories = drawing_doc.to_document_trajectories() if drawing_doc else None
        if drawing_doc is not None and sem_doc is None:
            sem_doc = build_semantic_document(
                drawing_doc,
                title=raw.get("document_title", "Recovered Document"),
                profile_id=profile_id,
                page_config=page_cfg,
                detected_diagrams=detected,
            )

        return ActiveProjectState(
            project_id=pid,
            name=str(raw.get("name", "Recovered Workspace")),
            description=str(raw.get("description", "")),
            project_dir=pdir,
            document_title=str(raw.get("document_title", "Recovered Document")),
            document_text=str(raw.get("document_text", "")),
            detected_diagrams=detected,
            drawing_document=drawing_doc,
            semantic_document=sem_doc,
            active_profile_id=profile_id,
            active_profile=profile,
            active_machine_id=machine_id,
            active_machine=machine,
            synthesis_config=synth_cfg,
            page_config=page_cfg,
            gcode_config=gcode_cfg,
            trajectories=trajectories,
            selected_page_index=int(raw.get("selected_page_index", 0) or 0),
            selected_element_kind=str(raw.get("selected_element_kind", "") or ""),
            selected_element_id=str(raw.get("selected_element_id", "") or ""),
            preview_approved=bool(raw.get("preview_approved", False)),
            gcode_outdated=bool(raw.get("gcode_outdated", True)),
            gcode_outdated_reason=str(raw.get("gcode_outdated_reason", "Recovered from autosave snapshot.")),
            _text_revision=int(raw.get("text_revision", 0) or 0),
            generated_text_revision=int(raw.get("generated_text_revision", -1)),
            dirty=True,
        )

    def open_project(self, project_id: int) -> ActiveProjectState:
        rec: ProjectRecord | None = self.repo.get_project(project_id)
        if rec is None:
            raise ProjectError(f"Project with id={project_id} was not found in database.")

        pdir = Path(rec.project_dir).resolve()
        if not pdir.exists():
            raise ProjectError(f"Project directory '{pdir}' is missing on disk.")

        manifest_path = pdir / self.MANIFEST_NAME
        manifest: dict[str, Any] = {}
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        doc_file = pdir / "document.txt"
        doc_text = doc_file.read_text(encoding="utf-8") if doc_file.exists() else ""

        synth_cfg = SynthesisConfig()
        if "synthesis_config" in manifest:
            synth_cfg = SynthesisConfig.model_validate(manifest["synthesis_config"])

        page_cfg = PageConfig()
        if "page_config" in manifest:
            page_cfg = PageConfig.model_validate(manifest["page_config"])
        elif rec.page_config_json and rec.page_config_json != "{}":
            page_cfg = PageConfig.model_validate_json(rec.page_config_json)

        gcode_cfg = GCodeGenerationConfig()
        if "gcode_config" in manifest:
            gcode_cfg = GCodeGenerationConfig.model_validate(manifest["gcode_config"])

        drawing_doc: DrawingDocument | None = None
        dd_path = pdir / "drawing_document.json"
        if dd_path.exists():
            try:
                drawing_doc = DrawingDocument.model_validate_json(dd_path.read_text(encoding="utf-8"))
                for i_pg, pg_obj in enumerate(drawing_doc.pages):
                    pg_obj.page_index = i_pg
                    if not pg_obj.handwriting_strokes and (pg_obj.text_blocks or getattr(pg_obj, "table_blocks", [])):
                        pg_obj.sync_flat_strokes()
            except Exception as exc:
                logger.warning("Failed loading drawing_document.json: %s", exc)

        trajectories: DocumentTrajectories | None = None
        t_path = pdir / "trajectories.json"
        if drawing_doc is None and t_path.exists():
            try:
                trajectories = DocumentTrajectories.model_validate_json(
                    t_path.read_text(encoding="utf-8")
                )
            except Exception as exc:
                logger.warning("Failed loading saved trajectories for project %d: %s", project_id, exc)

        extracted_doc: ExtractedDocument | None = None
        ed_path = pdir / "extracted_document.json"
        if ed_path.exists():
            try:
                extracted_doc = ExtractedDocument.model_validate_json(ed_path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Failed loading extracted_document.json: %s", exc)

        detected_diagrams: list[DetectedDiagram] = []
        dg_path = pdir / "diagrams.json"
        if dg_path.exists():
            try:
                raw_diags = json.loads(dg_path.read_text(encoding="utf-8"))
                detected_diagrams = [DetectedDiagram.model_validate(d) for d in raw_diags]
            except Exception as exc:
                logger.warning("Failed loading diagrams.json: %s", exc)

        profile: HandwritingProfile | None = None
        profile_id = manifest.get("active_profile_id") or rec.active_profile_id
        if profile_id is not None:
            prec = self.repo.get_handwriting_profile(profile_id)
            if prec and Path(prec.profile_json_path).exists():
                profile = HandwritingProfile.load_json(Path(prec.profile_json_path))

        machine: MachineProfile | None = None
        machine_id = manifest.get("active_machine_id") or rec.active_machine_id
        if machine_id is not None:
            for mrec in self.repo.list_machine_profiles():
                if mrec.id == machine_id:
                    machine = MachineProfile.model_validate_json(mrec.config_json)
                    break

        sem_doc: SemanticDocument | None = None
        sd_path = pdir / "semantic_document.json"
        if sd_path.exists():
            try:
                sem_doc = SemanticDocument.model_validate_json(sd_path.read_text(encoding="utf-8"))
            except Exception as exc:
                logger.warning("Failed loading semantic_document.json: %s", exc)

        if drawing_doc is not None and trajectories is None:
            trajectories = drawing_doc.to_document_trajectories()
        elif drawing_doc is None and trajectories is not None:
            drawing_doc = DrawingDocument.from_document_trajectories(
                trajectories,
                draw_ruled_lines=page_cfg.draw_ruled_lines,
            )
        if drawing_doc is not None and sem_doc is None:
            sem_doc = build_semantic_document(
                drawing_doc,
                title=manifest.get("document_title", rec.name),
                profile_id=profile_id,
                page_config=page_cfg,
                detected_diagrams=detected_diagrams,
            )

        return ActiveProjectState(
            project_id=rec.id,
            name=rec.name,
            description=rec.description,
            project_dir=pdir,
            document_title=manifest.get("document_title", rec.name),
            document_text=doc_text,
            extracted_document=extracted_doc,
            detected_diagrams=detected_diagrams,
            drawing_document=drawing_doc,
            semantic_document=sem_doc,
            source_sample_path=manifest.get("source_sample_path"),
            cleaned_sample_path=manifest.get("cleaned_sample_path"),
            active_profile_id=profile_id,
            active_profile=profile,
            active_machine_id=machine_id,
            active_machine=machine,
            synthesis_config=synth_cfg,
            page_config=page_cfg,
            gcode_config=gcode_cfg,
            trajectories=trajectories,
            selected_page_index=int(manifest.get("selected_page_index", 0) or 0),
            selected_element_kind=str(manifest.get("selected_element_kind", "") or ""),
            selected_element_id=str(manifest.get("selected_element_id", "") or ""),
            preview_zoom=float(manifest.get("preview_zoom", 1.0) or 1.0),
            preview_approved=bool(manifest.get("preview_approved", False)),
            gcode_outdated=bool(manifest.get("gcode_outdated", False)),
            gcode_outdated_reason=str(manifest.get("gcode_outdated_reason", "") or ""),
            _text_revision=int(manifest.get("text_revision", 0) or 0),
            generated_text_revision=int(manifest.get("generated_text_revision", -1)),
            editor_undo_stack=list(manifest.get("editor_undo_stack", []) or []),
            editor_redo_stack=list(manifest.get("editor_redo_stack", []) or []),
            dirty=False,
        )
