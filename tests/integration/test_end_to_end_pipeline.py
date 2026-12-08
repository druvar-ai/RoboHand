"""End-to-end integration tests across sample cleaning, profile learning, synthesis, G-code, simulation, project persistence, and UI."""

from __future__ import annotations

from pathlib import Path

import cv2
import pytest

from app.container import ServiceContainer
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.preprocessing import PreprocessingConfig, load_image_bgr
from core.handwriting.profile import HandwritingProfile, map_segmented_chars_to_templates
from core.handwriting.synthesizer import SynthesisConfig
from core.simulation.simulator import GCodeSimulator
from ui.windows.main_window import MainWindow


@pytest.mark.integration
def test_full_pipeline_sample_to_validated_gcode_and_simulator(
    container: ServiceContainer,
    sample_image_with_red_ink: Path,
    tmp_path: Path,
) -> None:
    # 1. Sample upload -> red ink removal -> cleaned image
    raw_bgr = load_image_bgr(sample_image_with_red_ink)
    red_res = container.red_ink_remover.detect_and_remove(raw_bgr)
    cleaned_path = tmp_path / "cleaned.png"
    cv2.imwrite(str(cleaned_path), red_res.cleaned_bgr)
    assert cleaned_path.exists()

    # 2. Cleaned image -> preprocessing -> segmentation -> features -> HandwritingProfile
    prep = container.preprocessor.preprocess(red_res.cleaned_bgr, PreprocessingConfig(auto_perspective=False))
    seg = container.segmenter.segment(prep.ink_mask)
    feats = container.feature_extractor.extract(prep.ink_mask, seg)
    templates = map_segmented_chars_to_templates(seg.characters, transcript="helloworldtestnote")
    profile = HandwritingProfile(
        name="Integration Profile",
        sample_image_path=str(sample_image_with_red_ink),
        cleaned_image_path=str(cleaned_path),
        features=feats,
        templates=templates,
    )
    prof_json = container.config.handwriting_profiles_dir / "integration_profile.json"
    profile.save_json(prof_json)
    prec = container.repo.upsert_handwriting_profile(
        name=profile.name,
        profile_json_path=str(prof_json),
        features=profile.features.model_dump(mode="json"),
        overall_confidence=profile.features.overall_confidence,
        template_count=profile.total_template_count(),
    )

    # 3. Text -> vector paths -> G-code -> simulator preview
    text = "Dear Professor,\n\nPlease find the plotted assignment attached.\nSincerely, Student"
    trajectories = container.synthesizer.synthesize(
        text, profile=profile, config=SynthesisConfig(seed=42)
    )
    assert trajectories.total_pages >= 1

    machine = container.active_state.active_machine
    assert machine is not None
    generated = container.gcode_generator.generate(trajectories, machine, GCodeGenerationConfig())
    assert generated.validation_report.is_valid

    sim = GCodeSimulator(container.gcode_validator).simulate(generated.combined_gcode, machine)
    assert sim.out_of_bounds_count == 0
    assert sim.writing_length_mm > 100.0

    # 4. Project save and reload
    state = container.project_manager.create_project(
        "Integration Project",
        description="End-to-end save/load test",
        active_machine=machine,
        active_machine_id=container.active_state.active_machine_id,
    )
    state.document_text = text
    state.active_profile_id = prec.id
    state.active_profile = profile
    state.trajectories = trajectories
    state.generated_gcode = generated
    container.project_manager.save_project(state)

    reopened = container.project_manager.open_project(state.project_id)
    assert reopened.name == "Integration Project"
    assert reopened.document_text == text
    assert reopened.active_profile is not None
    assert reopened.active_profile.name == "Integration Profile"
    assert reopened.trajectories is not None
    assert reopened.trajectories.total_pages == trajectories.total_pages


@pytest.mark.integration
def test_ui_main_window_navigates_all_pages(qtbot, container: ServiceContainer) -> None:
    window = MainWindow(container)
    qtbot.addWidget(window)
    assert len(window._pages) == 17

    for key in window._page_keys:
        window.navigate_to(key)
        assert window._pages[key].isVisible() or window.stack.currentWidget() is window._pages[key]

    window.close()
