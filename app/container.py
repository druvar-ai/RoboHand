"""Dependency injection container wiring database, core services, ML, and projects."""

from __future__ import annotations

import logging
from pathlib import Path

from app.config import AppConfig, bundled_resources_root
from app.logging_config import configure_logging
from app.project_manager import ActiveProjectState, ProjectManager
from core.compute.device import ComputeDeviceInfo, detect_compute_device
from core.diagram.diagram_detector import PDFDiagramDetector
from core.diagram.diagram_layout import DocumentLayoutEngine
from core.diagram.diagram_vectorizer import DiagramVectorizer
from core.document.editor_session import DocumentEditorBridge
from core.document.extractor import DocumentExtractor
from core.gcode.exporter import CombinedGCodeExporter
from core.gcode.generator import GCodeGenerator
from core.gcode.validator import GCodeValidator
from core.handwriting.features import HandwritingFeatureExtractor
from core.handwriting.preprocessing import SamplePreprocessor
from core.handwriting.red_ink_removal import RedInkRemover
from core.handwriting.segmentation import HandwritingSegmenter
from core.handwriting.synthesizer import HandwritingSynthesizer
from core.printer.calibration import CalibrationService
from core.printer.execution_controller import SafeDocumentExecutor
from core.printer.machine_profile import MachineProfile
from core.security import sanitize_filename
from database.base import create_session_factory, create_sqlite_engine
from database.migrations import run_migrations
from database.repositories import DatabaseRepository
from ml.inference.pipeline import HandwritingMLInferencePipeline

logger = logging.getLogger(__name__)


class ServiceContainer:
    """Central service locator and lifecycle manager for HandWrite Studio."""

    def __init__(self, config: AppConfig | None = None) -> None:
        self.config = config or AppConfig.load_or_default()
        self.config.ensure_directories()
        self.log_file = configure_logging(self.config.logs_dir, self.config.log_level)

        self.engine = create_sqlite_engine(self.config.db_path)
        self.schema_version = run_migrations(self.engine)
        self.session_factory = create_session_factory(self.engine)
        self.repo = DatabaseRepository(self.session_factory)

        # Core services
        self.document_extractor = DocumentExtractor(
            max_upload_bytes=self.config.max_upload_bytes,
            max_chars=self.config.max_document_chars,
            tesseract_cmd=self.config.tesseract_cmd,
            ocr_model_id=self.config.handwriting_ocr_model,
            ocr_cache_dir=self.config.handwriting_ocr_cache_dir,
        )
        self.preprocessor = SamplePreprocessor()
        self.red_ink_remover = RedInkRemover()
        self.segmenter = HandwritingSegmenter()
        self.feature_extractor = HandwritingFeatureExtractor()
        self.compute_device: ComputeDeviceInfo = detect_compute_device()
        self.ml_pipeline = HandwritingMLInferencePipeline(
            self.config.checkpoints_dir,
            device=self.compute_device.device,
        )
        self.synthesizer = HandwritingSynthesizer(ml_pipeline=self.ml_pipeline)
        self.diagram_detector = PDFDiagramDetector(tesseract_cmd=self.config.tesseract_cmd)
        self.diagram_vectorizer = DiagramVectorizer()
        self.layout_engine = DocumentLayoutEngine(
            synthesizer=self.synthesizer,
            vectorizer=self.diagram_vectorizer,
        )
        self.calibration_service = CalibrationService()
        self.execution_controller = SafeDocumentExecutor(
            state_path=self.config.projects_dir / "execution_recovery_state.json"
        )
        self.gcode_validator = GCodeValidator()
        self.gcode_generator = GCodeGenerator(validator=self.gcode_validator)
        self.gcode_exporter = CombinedGCodeExporter()
        self.project_manager = ProjectManager(self.config.projects_dir, self.repo)
        self.editor_bridge = DocumentEditorBridge()

        # Ensure default machine profile exists in SQLite
        default_machine_id, default_machine = self._ensure_default_machine()

        # Active mutable workspace state
        self.active_state = ActiveProjectState(
            active_machine_id=default_machine_id,
            active_machine=default_machine,
        )
        self.active_state.synthesis_config.seed = self.config.random_seed

        # Load most recent handwriting profile if available
        profiles = self.repo.list_handwriting_profiles()
        if profiles:
            p0 = profiles[0]
            p_path = Path(p0.profile_json_path)
            if p_path.exists():
                try:
                    from core.handwriting.profile import HandwritingProfile

                    self.active_state.active_profile_id = p0.id
                    self.active_state.active_profile = HandwritingProfile.load_json(p_path)
                except Exception as exc:
                    logger.warning("Could not autoload handwriting profile '%s': %s", p0.name, exc)

    def _ensure_default_machine(self) -> tuple[int, MachineProfile]:
        machines = self.repo.list_machine_profiles()
        if machines:
            rec = machines[0]
            raw = MachineProfile.model_validate_json(rec.config_json)
            upgraded = raw.with_upgraded_speed_defaults()
            if upgraded != raw:
                self.repo.upsert_machine_profile(
                    name=upgraded.name,
                    model_name=upgraded.model_name,
                    profile_json_path=rec.profile_json_path,
                    config_dict=upgraded.model_dump(mode="json"),
                    is_calibrated=upgraded.is_calibrated,
                )
                if rec.profile_json_path:
                    p = Path(rec.profile_json_path)
                    if p.exists():
                        upgraded.save_json(p)
            return rec.id, upgraded

        template_path = self.config.machines_dir / "anycubic_kobra_2_neo.json"
        bundled_template = bundled_resources_root() / "profiles" / "machines" / "anycubic_kobra_2_neo.json"
        if not template_path.exists() and bundled_template.exists():
            machine = MachineProfile.load_json(bundled_template).with_upgraded_speed_defaults()
            machine.save_json(template_path)
        elif template_path.exists():
            machine = MachineProfile.load_json(template_path).with_upgraded_speed_defaults()
            machine.save_json(template_path)
        else:
            machine = MachineProfile(name="Anycubic Kobra 2 Neo (Uncalibrated Template)")
            machine.save_json(template_path)

        rec = self.repo.upsert_machine_profile(
            name=machine.name,
            model_name=machine.model_name,
            profile_json_path=str(template_path),
            config_dict=machine.model_dump(mode="json"),
            is_calibrated=machine.is_calibrated,
        )
        return rec.id, machine

    def save_machine_profile(self, machine: MachineProfile) -> int:
        fname = sanitize_filename(machine.name, fallback="machine") + ".json"
        target = self.config.machines_dir / fname
        machine.save_json(target)
        rec = self.repo.upsert_machine_profile(
            name=machine.name,
            model_name=machine.model_name,
            profile_json_path=str(target),
            config_dict=machine.model_dump(mode="json"),
            is_calibrated=machine.is_calibrated,
        )
        self.active_state.active_machine_id = rec.id
        self.active_state.active_machine = machine
        return rec.id

    def shutdown(self) -> None:
        self.engine.dispose()
