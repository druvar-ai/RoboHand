"""Tests for navigation history, Page Configuration, handwriting scaling, ruled/unruled layout, and theme."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError
from PySide6.QtWidgets import QApplication, QMessageBox

from app.config import AppConfig
from app.container import ServiceContainer
from core.diagram.diagram_models import BBox, DetectedDiagram, DiagramShape
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.page_config import PAPER_PRESETS, PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from ui.navigation import NavigationManager
from ui.windows.main_window import MainWindow


@pytest.mark.unit
def test_navigation_manager_history_back_forward_home() -> None:
    nav = NavigationManager("dashboard")
    assert nav.current == "dashboard"
    assert not nav.can_back
    assert not nav.can_forward

    nav.push("text_editor")
    nav.push("page_config")
    nav.push("handwriting_preview")
    assert nav.current == "handwriting_preview"
    assert nav.can_back
    assert not nav.can_forward
    assert "Step 8 of 14" in nav.step_indicator_text()

    assert nav.back() == "page_config"
    assert nav.can_back
    assert nav.can_forward
    assert nav.back() == "text_editor"
    assert nav.forward() == "page_config"

    # Pushing a new branch truncates old forward history
    nav.push("diagram_editor")
    assert not nav.can_forward
    assert nav.home() == "dashboard"
    assert nav.back() == "diagram_editor"


@pytest.mark.unit
def test_page_config_presets_orientations_margins_and_validation() -> None:
    for preset, (pw, ph) in PAPER_PRESETS.items():
        cfg = PageConfig(preset=preset)  # type: ignore[arg-type]
        assert cfg.effective_dimensions() == (pw, ph)

    land = PageConfig(preset="A5", orientation="landscape", margin_left_mm=10.0, margin_right_mm=15.0)
    assert land.effective_dimensions() == (210.0, 148.0)
    assert land.usable_writing_area() == (185.0, 120.0)

    custom = PageConfig(preset="Custom", page_width_mm=180.0, page_height_mm=240.0)
    assert custom.effective_dimensions() == (180.0, 240.0)

    with pytest.raises(ValidationError):
        PageConfig(preset="Custom", page_width_mm=10.0, page_height_mm=200.0)

    with pytest.raises(ValidationError):
        PageConfig(preset="Custom", page_width_mm=100.0, page_height_mm=100.0, margin_left_mm=50.0, margin_right_mm=45.0)


@pytest.mark.unit
def test_ruled_and_unruled_synthesis_and_draw_ruled_lines_default_off(container: ServiceContainer) -> None:
    pc_ruled = PageConfig(
        preset="A5",
        paper_type="ruled",
        rule_spacing_mm=9.0,
        first_baseline_mm=24.0,
        draw_ruled_lines=False,
        is_confirmed=True,
    )
    cfg = SynthesisConfig.from_page_config(pc_ruled, SynthesisConfig(seed=42))
    traj = container.synthesizer.synthesize("Line one\nLine two\nLine three", config=cfg)
    page = traj.pages[0]

    assert page.paper_type == "ruled"
    assert len(page.ruled_baselines_mm) > 5
    # Ruled lines must NOT emit G-code strokes when draw_ruled_lines is False
    assert not any(s.is_diagram for s in page.strokes)

    # Now explicitly enable drawing ruled lines
    pc_drawn = pc_ruled.model_copy(update={"draw_ruled_lines": True})
    cfg_drawn = SynthesisConfig.from_page_config(pc_drawn, SynthesisConfig(seed=42))
    traj_drawn = container.synthesizer.synthesize("Line one\nLine two\nLine three", config=cfg_drawn)
    assert len(traj_drawn.pages[0].strokes) == len(page.strokes) + len(page.ruled_baselines_mm)
    assert sum(1 for s in traj_drawn.pages[0].strokes if s.is_diagram) == len(page.ruled_baselines_mm)

    # Unruled paper leaves ruled_baselines_mm empty
    pc_unruled = PageConfig(preset="A5", paper_type="unruled", unruled_line_spacing_mm=11.0, is_confirmed=True)
    traj_unruled = container.synthesizer.synthesize(
        "Paragraph alpha.\nParagraph beta.",
        config=SynthesisConfig.from_page_config(pc_unruled),
    )
    assert traj_unruled.pages[0].paper_type == "unruled"
    assert traj_unruled.pages[0].ruled_baselines_mm == []


@pytest.mark.unit
def test_handwriting_scaling_50_to_200_affects_trajectories_pages_and_gcode(container: ServiceContainer) -> None:
    sample_text = " ".join(["Handwriting scale validation across multiple lines."] * 14)

    pc_small = PageConfig(preset="A5", handwriting_scale_pct=50, base_writing_size_mm=6.0, is_confirmed=True)
    pc_norm = PageConfig(preset="A5", handwriting_scale_pct=100, base_writing_size_mm=6.0, is_confirmed=True)
    pc_large = PageConfig(preset="A5", handwriting_scale_pct=200, base_writing_size_mm=6.0, is_confirmed=True)

    t_small = container.synthesizer.synthesize(sample_text, config=SynthesisConfig.from_page_config(pc_small))
    t_norm = container.synthesizer.synthesize(sample_text, config=SynthesisConfig.from_page_config(pc_norm))
    t_large = container.synthesizer.synthesize(sample_text, config=SynthesisConfig.from_page_config(pc_large))

    assert t_small.total_writing_length_mm() < t_norm.total_writing_length_mm() < t_large.total_writing_length_mm()
    assert t_large.total_pages >= t_norm.total_pages >= t_small.total_pages

    # Confirm stroke geometry coordinates change inside G-code between 100% and 150%
    pc_150 = PageConfig(preset="A5", handwriting_scale_pct=150, base_writing_size_mm=5.5, is_confirmed=True)
    t_150 = container.synthesizer.synthesize("Scaling G-code coordinates.", config=SynthesisConfig.from_page_config(pc_150))
    t_100 = container.synthesizer.synthesize("Scaling G-code coordinates.", config=SynthesisConfig.from_page_config(pc_norm))
    machine = container.active_state.active_machine
    assert machine is not None
    g_100 = container.gcode_generator.generate(t_100, machine, GCodeGenerationConfig())
    g_150 = container.gcode_generator.generate(t_150, machine, GCodeGenerationConfig())
    assert g_100.validation_report.is_valid
    assert abs(g_150.total_writing_length_mm - g_100.total_writing_length_mm) > 10.0

    # Single-pass A4 paper exceeds Kobra 2 Neo 220x220 bed when drawing down near bottom margin -> rejected
    pc_a4 = PageConfig(preset="A4", margin_top_mm=20.0, is_confirmed=True)
    long_a4 = "\n".join(["Line of handwriting testing vertical bed limit." for _ in range(28)])
    t_a4 = container.synthesizer.synthesize(long_a4, config=SynthesisConfig.from_page_config(pc_a4))
    g_a4_single = container.gcode_generator.generate(
        t_a4, machine, GCodeGenerationConfig(enable_multipass=False)
    )
    assert not g_a4_single.validation_report.is_valid

    # With multi-pass enabled, A4 splits into calibrated passes and validates cleanly
    g_a4_mp = container.gcode_generator.generate(t_a4, machine, GCodeGenerationConfig(enable_multipass=True))
    assert g_a4_mp.validation_report.is_valid
    assert g_a4_mp.pass_count >= 2


@pytest.mark.unit
def test_main_window_navigation_state_preservation_and_scaling_ui(
    qtbot, container: ServiceContainer, monkeypatch
) -> None:
    # Default theme is Light Green and persists globally on QApplication
    assert container.config.theme == "light_green"
    window = MainWindow(container)
    qtbot.addWidget(window)
    app = QApplication.instance()
    assert app is not None
    assert "#F1F8F0" in app.styleSheet()
    assert "#4F8F62" in app.styleSheet()

    # Populate state on Text Editor
    sample = "Preserved workflow text across back and forward navigation. " * 6
    container.active_state.document_text = sample
    container.active_state.dirty = True
    window.navigate_to("text_editor")
    window.navigate_to("page_config")

    # Configure Page Configuration and synthesize trajectories
    page_cfg_ui = window._pages["page_config"]
    page_cfg_ui.preset_combo.setCurrentText("A5")
    page_cfg_ui.rb_ruled.setChecked(True)
    page_cfg_ui.rule_spacing_spin.setValue(9.0)

    # Mock LayoutConfirmationDialog acceptance
    pc = page_cfg_ui.build_page_config()
    pc.is_confirmed = True
    container.active_state.page_config = pc
    traj = container.synthesizer.synthesize(sample, config=SynthesisConfig.from_page_config(pc))
    container.active_state.trajectories = traj
    window.navigate_to("handwriting_preview")

    assert window.btn_back.isEnabled()
    assert not window.btn_forward.isEnabled()
    assert "Step 8 of 14" in window.step_indicator_lbl.text()

    # Scaling control on HandwritingPreviewPage updates trajectories directly
    prev_len = container.active_state.trajectories.total_writing_length_mm()
    preview_ui = window._pages["handwriting_preview"]
    preview_ui.nudge_scale(20)  # 100% -> 120%
    assert container.active_state.page_config.handwriting_scale_pct == 120
    assert container.active_state.trajectories.total_writing_length_mm() > prev_len

    # Navigate Back to page_config -> does NOT wipe trajectories or scaled percentage
    traj_obj_before_back = container.active_state.trajectories
    window.shortcut_back.activated.emit()
    assert window.nav_manager.current == "page_config"
    assert window.btn_forward.isEnabled()
    assert container.active_state.trajectories is traj_obj_before_back
    assert container.active_state.page_config.handwriting_scale_pct == 120

    # Back to text_editor -> Forward to page_config -> Home -> Back
    window.navigate_back()
    assert window.nav_manager.current == "text_editor"
    window.shortcut_forward.activated.emit()
    assert window.nav_manager.current == "page_config"
    window.navigate_home()
    assert window.nav_manager.current == "dashboard"
    window.navigate_back()
    assert window.nav_manager.current == "page_config"

    # Unsaved work confirmation check
    window._force_unsaved_prompt = True
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Cancel)
    assert window.confirm_discard_unsaved("test") is False
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.No)
    assert window.confirm_discard_unsaved("test") is True


@pytest.mark.unit
def test_theme_persistence_and_project_page_config_persistence(
    tmp_path: Path, container: ServiceContainer
) -> None:
    # Theme save/reload persistence
    cfg = AppConfig(workspace_root=tmp_path)
    assert cfg.theme == "light_green"
    cfg.theme = "dark"
    cfg.save()
    reloaded_cfg = AppConfig.load_or_default(tmp_path)
    assert reloaded_cfg.theme == "dark"

    # Project save/reopen persistence of page_config and diagram inclusion choices
    state = container.project_manager.create_project(
        "Persisted Layout Project",
        active_machine=container.active_state.active_machine,
        active_machine_id=container.active_state.active_machine_id,
    )
    state.document_text = "Testing page configuration persistence."
    state.page_config = PageConfig(
        preset="Letter",
        orientation="landscape",
        paper_type="ruled",
        rule_spacing_mm=9.5,
        draw_ruled_lines=False,
        handwriting_scale_pct=125,
        is_confirmed=True,
    )
    state.detected_diagrams = [
        DetectedDiagram(
            id="d_persist",
            page_number=1,
            page_bbox_pt=BBox(x0=50, y0=100, x1=300, y1=260),
            source_kind="vector",
            inclusion_choice="exclude_reserve_space",
            shapes=[DiagramShape(id="s1", kind="rectangle", bbox=BBox(x0=0.1, y0=0.1, x1=0.9, y1=0.9))],
        )
    ]
    container.project_manager.save_project(state)

    reopened = container.project_manager.open_project(state.project_id)
    assert reopened.page_config.preset == "Letter"
    assert reopened.page_config.orientation == "landscape"
    assert reopened.page_config.paper_type == "ruled"
    assert reopened.page_config.rule_spacing_mm == 9.5
    assert reopened.page_config.draw_ruled_lines is False
    assert reopened.page_config.handwriting_scale_pct == 125
    assert reopened.page_config.is_confirmed is True
    assert len(reopened.detected_diagrams) == 1
    assert reopened.detected_diagrams[0].inclusion_choice == "exclude_reserve_space"
