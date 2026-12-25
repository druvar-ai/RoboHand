"""Comprehensive regression tests for speed tuning, safe section/page homing,
single combined G-code export, and editable handwriting text synchronization.
"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QFileDialog, QMessageBox

from app.container import ServiceContainer
from core.diagram.diagram_models import DrawingDocument
from core.document.editor_session import ensure_drawing_document
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.page_config import PageConfig
from core.handwriting.synthesizer import SynthesisConfig
from core.printer.machine_profile import MachineProfile
from core.printer.paper_surface_calibration import PaperSurfaceCalibration
from core.simulation.simulator import GCodeSimulator, extract_gcode_strokes_in_page_coords
from ui.pages.gcode_generator_page import GCodeGeneratorPage
from ui.pages.handwriting_preview_page import HandwritingPreviewPage
from ui.pages.print_job_manager_page import PrintJobManagerPage


def _calibrated_notebook_machine(book_mm: float = 14.0) -> MachineProfile:
    ps = PaperSurfaceCalibration(
        surface_mode="raised_notebook",
        notebook_installed=book_mm > 1.0,
        notebook_thickness_mm=book_mm,
        plate_thickness_mm=2.0,
        spacer_thickness_mm=1.0,
        bare_bed_z_reference_mm=0.0,
        bare_bed_reference_valid=True,
        calibrated_stack_total_mm=3.0 + book_mm,
        measured_paper_surface_z_mm=3.0 + book_mm,
        nozzle_to_pen_z_offset_mm=10.3,
        min_nozzle_clearance_mm=5.0,
        pen_contact_z_mm=13.3 + book_mm,
        pen_up_clearance_mm=5.0,
        pen_up_z_mm=18.3 + book_mm,
        safe_travel_clearance_mm=12.0,
        safe_travel_z_mm=25.3 + book_mm,
        pen_mount_type="spring_loaded",
        max_pen_compression_mm=1.2,
        is_calibrated=True,
        calibration_confirmed=True,
        calibration_method="manual",
        allow_xy_homing_with_notebook=False,
        xy_homing_obstructed=False,
    )
    return MachineProfile(
        name="Kobra 2 Neo Calibrated Test",
        is_calibrated=True,
        vertical_offset_verified=True,
        usable_min_x_mm=10.0,
        usable_min_y_mm=0.0,
        usable_max_x_mm=210.0,
        usable_max_y_mm=220.0,
        origin_x_mm=75.0,
        origin_y_mm=10.0,
        pen_offset_x_mm=65.0,
        pen_offset_y_mm=0.0,
        pen_offset_z_mm=-10.3,
        paper_surface=ps,
    )


@pytest.mark.regression
def test_speed_optimization_legacy_upgrade_and_configurability(
    qtbot, container: ServiceContainer
) -> None:
    """Verify 3600/9000/1200 default speeds, unchanged M204 limits, modal F emission, legacy upgrade, and UI sync."""
    from core.gcode.generator import GCodeGenerationError
    from ui.pages.printer_config_page import PrinterConfigPage
    from ui.pages.text_editor_page import TextEditorPage

    m = container.active_state.active_machine
    assert m is not None
    assert m.writing_speed_mm_min == pytest.approx(3600.0)
    assert m.travel_speed_mm_min == pytest.approx(9000.0)
    assert m.z_speed_mm_min == pytest.approx(1200.0)
    assert m.max_xy_speed_mm_min == pytest.approx(9000.0)
    assert m.max_accel_xy_mm_s2 == pytest.approx(1800.0)
    assert m.max_accel_z_mm_s2 == pytest.approx(200.0)
    assert m.pause_settling_delay_s == pytest.approx(3.0)
    assert SynthesisConfig().writing_speed_mm_min == pytest.approx(3600.0)

    # Legacy uncustomized v2.1 profile upgrades speed defaults without modifying calibration
    legacy_uncal = _calibrated_notebook_machine().model_copy(
        update={
            "profile_version": "2.1",
            "writing_speed_mm_min": 1500.0,
            "travel_speed_mm_min": 3600.0,
            "z_speed_mm_min": 600.0,
            "max_accel_xy_mm_s2": 1500.0,
            "pause_settling_delay_s": 2.0,
        }
    )
    upgraded = legacy_uncal.with_upgraded_speed_defaults()
    assert upgraded.profile_version == "2.5"
    assert upgraded.writing_speed_mm_min == pytest.approx(3600.0)
    assert upgraded.travel_speed_mm_min == pytest.approx(9000.0)
    assert upgraded.z_speed_mm_min == pytest.approx(1200.0)
    assert upgraded.max_accel_xy_mm_s2 == pytest.approx(1800.0)
    assert upgraded.pause_settling_delay_s == pytest.approx(3.0)
    assert upgraded.is_calibrated is True
    assert upgraded.pen_offset_x_mm == pytest.approx(65.0)
    assert upgraded.pen_offset_z_mm == pytest.approx(-10.3)

    # Uncustomized v2.4 profile (3000/7200) upgrades to 3600/9000 while keeping Z, accel, and calibration unchanged
    v24_default = _calibrated_notebook_machine().model_copy(
        update={
            "profile_version": "2.4",
            "writing_speed_mm_min": 3000.0,
            "travel_speed_mm_min": 7200.0,
            "z_speed_mm_min": 1200.0,
            "max_accel_xy_mm_s2": 1800.0,
        }
    )
    upgraded_v24 = v24_default.with_upgraded_speed_defaults()
    assert upgraded_v24.profile_version == "2.5"
    assert upgraded_v24.writing_speed_mm_min == pytest.approx(3600.0)
    assert upgraded_v24.travel_speed_mm_min == pytest.approx(9000.0)
    assert upgraded_v24.z_speed_mm_min == pytest.approx(1200.0)
    assert upgraded_v24.max_accel_xy_mm_s2 == pytest.approx(1800.0)
    assert upgraded_v24.pen_offset_x_mm == pytest.approx(65.0)
    assert upgraded_v24.pen_offset_z_mm == pytest.approx(-10.3)

    # Custom user speeds on legacy profiles remain preserved and machine limits are respected
    legacy_custom = legacy_uncal.model_copy(update={"writing_speed_mm_min": 2100.0})
    assert legacy_custom.with_upgraded_speed_defaults().writing_speed_mm_min == pytest.approx(2100.0)
    v24_custom = v24_default.model_copy(
        update={"writing_speed_mm_min": 2600.0, "travel_speed_mm_min": 6500.0}
    )
    upgraded_v24_custom = v24_custom.with_upgraded_speed_defaults()
    assert upgraded_v24_custom.writing_speed_mm_min == pytest.approx(2600.0)
    assert upgraded_v24_custom.travel_speed_mm_min == pytest.approx(6500.0)
    v24_capped = v24_default.model_copy(update={"max_xy_speed_mm_min": 8000.0})
    upgraded_v24_capped = v24_capped.with_upgraded_speed_defaults()
    assert upgraded_v24_capped.writing_speed_mm_min == pytest.approx(3600.0)
    assert upgraded_v24_capped.travel_speed_mm_min == pytest.approx(7200.0)

    pc = PageConfig(preset="Record Notebook", notebook_thickness_mm=14.0, is_confirmed=True)
    traj = container.synthesizer.synthesize(
        "Smooth fast handwriting curve test.",
        config=SynthesisConfig.from_page_config(pc),
    )
    cal_m = _calibrated_notebook_machine(14.0)
    gen = container.gcode_generator.generate(traj, cal_m, GCodeGenerationConfig())
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert "M204 P1500 T1800" in gen.combined_gcode
    assert "F3600" in gen.combined_gcode
    assert "F9000" in gen.combined_gcode
    assert "F1200" in gen.combined_gcode
    assert "F3000" not in gen.combined_gcode
    assert "F7200" not in gen.combined_gcode

    # Verify modal F omission inside continuous multi-point strokes while preserving point 1 F3600
    g1_xy_lines = [
        ln.split(";", 1)[0].strip()
        for ln in gen.combined_gcode.splitlines()
        if ln.startswith("G1 X")
    ]
    assert any("F3600" in ln for ln in g1_xy_lines)
    assert any("F3600" not in ln for ln in g1_xy_lines)
    g0_xy_lines = [
        ln.split(";", 1)[0].strip()
        for ln in gen.combined_gcode.splitlines()
        if ln.startswith("G0 X")
    ]
    assert g0_xy_lines and all("F9000" in ln for ln in g0_xy_lines)

    # Safety limits are never bypassed
    with pytest.raises(GCodeGenerationError, match="exceeds machine limit"):
        container.gcode_generator.generate(
            traj,
            cal_m,
            GCodeGenerationConfig(travel_speed_mm_min=9500.0),
        )

    # Synchronized UI defaults across GCodeGeneratorPage, PrinterConfigPage, and TextEditorPage
    container.active_state.active_machine = cal_m
    container.active_state.page_config = pc
    container.active_state.trajectories = traj
    g_page = GCodeGeneratorPage(container)
    p_page = PrinterConfigPage(container)
    t_page = TextEditorPage(container)
    qtbot.addWidget(g_page)
    qtbot.addWidget(p_page)
    qtbot.addWidget(t_page)
    assert g_page.write_speed_spin.value() == pytest.approx(3600.0)
    assert g_page.travel_speed_spin.value() == pytest.approx(9000.0)
    assert g_page.z_speed_spin.value() == pytest.approx(1200.0)
    assert p_page.write_speed.value() == pytest.approx(3600.0)
    assert p_page.travel_speed.value() == pytest.approx(9000.0)
    assert p_page.z_speed.value() == pytest.approx(1200.0)
    assert t_page.writing_speed.value() == pytest.approx(3600.0)

    g_page.on_activated()
    assert g_page.write_speed_spin.value() == pytest.approx(3600.0)
    assert g_page.travel_speed_spin.value() == pytest.approx(9000.0)
    assert g_page.z_speed_spin.value() == pytest.approx(1200.0)

    # Configurable override via UI spinboxes propagates directly into G-code without altering geometry
    g_page.write_speed_spin.setValue(2400.0)
    g_page.travel_speed_spin.setValue(6000.0)
    g_page.z_speed_spin.setValue(1000.0)
    custom_cfg = GCodeGenerationConfig(
        orientation=pc.orientation,
        book_thickness_mm=pc.book_thickness_mm,
        writing_speed_mm_min=g_page.write_speed_spin.value(),
        travel_speed_mm_min=g_page.travel_speed_spin.value(),
        z_speed_mm_min=g_page.z_speed_spin.value(),
        emit_accel_limits=g_page.cb_accel.isChecked(),
    )
    gen_custom = container.gcode_generator.generate(traj, cal_m, custom_cfg)
    assert gen_custom.validation_report.is_valid
    assert "F2400" in gen_custom.combined_gcode
    assert "F6000" in gen_custom.combined_gcode
    assert "F1000" in gen_custom.combined_gcode
    assert gen_custom.total_writing_length_mm == pytest.approx(gen.total_writing_length_mm, abs=1e-6)
    assert gen_custom.total_travel_length_mm == pytest.approx(gen.total_travel_length_mm, abs=1e-6)
    assert gen_custom.pen_lifts == gen.pen_lifts


@pytest.mark.regression
def test_safe_homing_3s_wait_and_two_stage_positioning_dot_sections_and_pages(
    container: ServiceContainer,
) -> None:
    """Verify lift -> M400 -> G28 X Y -> M400 -> G4 P3000 -> XY -> dot -> lift -> write at every section/page boundary."""
    m = _calibrated_notebook_machine(14.0)
    # 2 Assignment Notebook pages where Page 1 also requires 2 Y-axis passes (sections)
    pc = PageConfig(preset="Assignment Notebook", notebook_thickness_mm=14.0, is_confirmed=True)
    p1_lines = "\n".join(f"Page 1 section line {i:02d} checking long sheet." for i in range(1, 27))
    p2_lines = "Page 2 section line checking boundary homing."
    traj = container.synthesizer.synthesize(
        f"{p1_lines}\f{p2_lines}",
        config=SynthesisConfig.from_page_config(pc),
    )
    assert traj.total_pages == 2

    gen = container.gcode_generator.generate(traj, m, GCodeGenerationConfig(enable_multipass=True))
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert gen.pass_count >= 3  # Page 1 has >=2 passes (sections), Page 2 has >=1
    assert gen.pause_count >= 2  # At least 1 section transition + 1 page transition

    raw_lines = [ln.strip() for ln in gen.combined_gcode.splitlines() if ln.strip()]
    cmds = [ln.split(";", 1)[0].strip() for ln in raw_lines if ln.split(";", 1)[0].strip()]

    # Never emit G28 Z or bare G28
    assert not any(c == "G28" or "Z" in c.split()[1:] for c in cmds if c.startswith("G28"))
    # Must not emit M0 or M25 in automatic mode
    assert "M0" not in cmds and "M25" not in cmds

    # Every transition boundary must follow exact order:
    # G0 Z{safe} -> M400 -> G28 X Y -> M400 -> M117 ... -> G4 P3000 -> G21 -> G90 -> G0 Z{safe} -> G0 Z{safe} -> G0 XY -> G0 Z{up} -> G1 Z{down} -> G4 P40 -> G0 Z{up} -> G1 Z{down} -> G1 XY
    z_down_val = f"Z{m.effective_z_pen_down(14.0):.3f}"
    z_up_val = f"Z{m.effective_z_pen_up(14.0):.3f}"
    z_safe_val = f"Z{m.effective_safe_z(14.0):.3f}"

    dwell_indices = [i for i, c in enumerate(cmds) if c == "G4 P3000"]
    assert len(dwell_indices) == gen.pause_count
    for d_idx in dwell_indices:
        # Before G4 P3000: safe Z lift -> M400 -> G28 X Y -> M400 -> M117
        assert cmds[d_idx - 5] == f"G0 {z_safe_val} F1200"
        assert cmds[d_idx - 4] == "M400"
        assert cmds[d_idx - 3] == "G28 X Y"
        assert cmds[d_idx - 2] == "M400"
        assert cmds[d_idx - 1].startswith("M117 Next:")

        # After G4 P3000: G21, G90, safe Z, next XY travel, z_up, dot z_down, G4 P40, lift z_up, write z_down, G1 XY
        assert cmds[d_idx + 1] == "G21"
        assert cmds[d_idx + 2] == "G90"
        assert cmds[d_idx + 3].startswith(f"G0 {z_safe_val}")
        assert cmds[d_idx + 4].startswith(f"G0 {z_safe_val}")
        assert cmds[d_idx + 5].startswith("G0 X") and " Y" in cmds[d_idx + 5]
        assert cmds[d_idx + 6] == f"G0 {z_up_val} F1200"
        assert cmds[d_idx + 7] == f"G1 {z_down_val} F1200"
        assert cmds[d_idx + 8] == "G4 P40"
        assert cmds[d_idx + 9] == f"G0 {z_up_val} F1200"
        assert cmds[d_idx + 10] == f"G1 {z_down_val} F1200"
        assert cmds[d_idx + 11].startswith("G1 X") and " Y" in cmds[d_idx + 11]

    # Validator still rejects unsafe G28 Z and low-Z G28 X Y
    bad_low_z = "\n".join(["G21", "G90", "G0 Z15.000 F1200", "G28 X Y", "M400"])
    low_rep = container.gcode_validator.validate(bad_low_z, m, book_thickness_mm=14.0)
    assert not low_rep.is_valid
    assert any(e.code == "UNSAFE_XY_HOMING_LOW_Z" for e in low_rep.errors)

    bad_z_home = "\n".join(["G21", "G90", "G0 Z40.000 F1200", "G28 Z", "M400"])
    z_rep = container.gcode_validator.validate(bad_z_home, m, book_thickness_mm=14.0)
    assert not z_rep.is_valid
    assert any(e.code == "UNSAFE_Z_HOMING_WITH_NOTEBOOK" for e in z_rep.errors)


@pytest.mark.regression
def test_five_page_pdf_exports_single_combined_gcode_file_from_both_ui_pages(
    qtbot, tmp_path: Path, monkeypatch, container: ServiceContainer
) -> None:
    """Uploading a 5-page PDF produces ONE combined validated G-code file in correct page order."""
    pdf_path = tmp_path / "five_page_assignment.pdf"
    pdf = pymupdf.open()
    for pno in range(1, 6):
        page = pdf.new_page(width=420, height=595)
        page.insert_text((50, 72), f"Document Page {pno} Header", fontsize=14)
        page.insert_text((50, 110), f"Body content on page {pno}.", fontsize=11)
    pdf.save(str(pdf_path))
    pdf.close()

    extracted = container.document_extractor.extract(pdf_path)
    assert len(extracted.pages) == 5

    pc = PageConfig(preset="A5", notebook_thickness_mm=10.0, is_confirmed=True)
    traj = container.synthesizer.synthesize(
        extracted.full_text,
        config=SynthesisConfig.from_page_config(pc),
    )
    assert traj.total_pages == 5

    m = _calibrated_notebook_machine(10.0)
    st = container.active_state
    st.active_machine = m
    st.page_config = pc
    st.document_text = extracted.full_text
    st.trajectories = traj
    st.drawing_document = DrawingDocument.from_document_trajectories(traj)
    st.preview_approved = True
    st.preview_approval_reason = "Approved 5-page layout"

    # Generate G-code via GCodeGeneratorPage (no per-pass split button or handler exists)
    g_page = GCodeGeneratorPage(container)
    qtbot.addWidget(g_page)
    assert not hasattr(g_page, "export_pass_btn")
    assert not hasattr(g_page, "_export_per_pass_files")
    g_page.on_activated()
    cfg = GCodeGenerationConfig(
        orientation=pc.orientation,
        book_thickness_mm=pc.book_thickness_mm,
        writing_speed_mm_min=g_page.write_speed_spin.value(),
        travel_speed_mm_min=g_page.travel_speed_spin.value(),
        z_speed_mm_min=g_page.z_speed_spin.value(),
        include_page_pause=True,
        emit_accel_limits=True,
    )
    gen = container.gcode_generator.generate(traj, m, cfg)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert gen.page_count == 5
    assert gen.pause_count >= 4

    st.gcode_config = cfg
    st.generated_gcode = gen
    st.gcode_outdated = False
    g_page._populate(gen)
    g_page._refresh_action_states()
    assert g_page.export_btn.isEnabled()

    # Export via GCodeGeneratorPage -> MUST produce ONE file even though page_count == 5
    gen_dir = tmp_path / "gen_export"
    gen_dir.mkdir()
    single_out = gen_dir / "five_page_combined.gcode"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *args, **kwargs: (str(single_out), "G-Code Files (*.gcode)")),
    )
    g_page._export_gcode()
    exported_gen_files = list(gen_dir.glob("*.gcode"))
    assert exported_gen_files == [single_out]

    combined_txt = single_out.read_text(encoding="utf-8")
    page_markers = [combined_txt.index(f"; --- BEGIN PAGE {i} ") for i in range(1, 6)]
    assert page_markers == sorted(page_markers)
    assert combined_txt.count("G4 P3000") == gen.pause_count

    sim = GCodeSimulator().simulate(combined_txt, m)
    assert sim.validation_report.is_valid
    assert sim.page_count == 5
    for pno in range(5):
        ext_p = extract_gcode_strokes_in_page_coords(
            combined_txt,
            m,
            page_width_mm=traj.pages[pno].width_mm,
            page_height_mm=traj.pages[pno].height_mm,
            orientation="portrait",
            page_index=pno,
        )
        assert len(ext_p) > 0

    # Export via PrintJobManagerPage -> ALSO must produce ONE file (no split checkbox)
    pj_page = PrintJobManagerPage(container)
    qtbot.addWidget(pj_page)
    assert not hasattr(pj_page, "cb_split_pages")
    pj_page.job_name_edit.setText("FivePageJob")
    job_dir = tmp_path / "job_export"
    job_dir.mkdir()
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        staticmethod(lambda *args, **kwargs: str(job_dir)),
    )
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Ok))
    pj_page._export_job()
    exported_job_files = list(job_dir.glob("*.gcode"))
    assert exported_job_files == [job_dir / "FivePageJob.gcode"]
    assert exported_job_files[0].read_text(encoding="utf-8") == combined_txt


@pytest.mark.regression
def test_editable_text_sync_enter_ctrl_enter_multiline_empty_delete_and_gcode(
    qtbot, container: ServiceContainer
) -> None:
    """Verify clicking canvas text opens inline editor; Enter/Ctrl+Enter regenerate strokes/preview/G-code without drift or stale paths."""
    m = _calibrated_notebook_machine(14.0)
    pc = PageConfig(preset="A4", paper_type="ruled", notebook_thickness_mm=14.0, is_confirmed=True)
    traj = container.synthesizer.synthesize(
        "Alpha paragraph original\n\nBeta second block",
        config=SynthesisConfig.from_page_config(pc),
    )
    st = container.active_state
    st.active_machine = m
    st.page_config = pc
    st.document_text = "Alpha paragraph original\n\nBeta second block"
    st.trajectories = traj
    doc = ensure_drawing_document(st)
    assert doc is not None and len(doc.pages[0].text_blocks) == 2

    preview_page = HandwritingPreviewPage(container)
    qtbot.addWidget(preview_page)
    preview_page.show()
    preview_page.on_activated()
    qtbot.wait(30)

    canvas = preview_page.preview_widget
    canvas.resize(700, 900)
    qtbot.wait(20)

    tb0 = doc.pages[0].text_blocks[0]
    tb0_id = tb0.id
    orig_anchor_y = tb0.anchor_y_mm
    orig_bbox_y0 = tb0.bbox_mm.y0
    orig_stroke_len = len(tb0.strokes)

    # 1. Click center of tb0 without dragging -> selects AND opens InlineTextEditOverlay
    ox, oy, scale = canvas._paper_transform()
    cx_mm, cy_mm = tb0.bbox_mm.center
    cx = ox + cx_mm * scale
    cy = oy + cy_mm * scale
    press_ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(cx, cy),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    rel_ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease,
        QPointF(cx, cy),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    canvas.mousePressEvent(press_ev)
    canvas.mouseReleaseEvent(rel_ev)
    assert st.selected_element_kind == "text" and st.selected_element_id == tb0_id
    ed = canvas._inline_editor
    assert ed is not None and ed.toPlainText() == "Alpha paragraph original"

    # 2. Shift+Enter inserts multiline break without committing
    shift_ret = QKeyEvent(
        QKeyEvent.Type.KeyPress,
        Qt.Key.Key_Return,
        Qt.KeyboardModifier.ShiftModifier,
        "\r",
    )
    ed.setPlainText("Line One")
    ed.keyPressEvent(shift_ret)
    ed.insertPlainText("Line Two")
    assert "\n" in ed.toPlainText()
    assert canvas._inline_editor is ed  # still open!

    # 3. Esc cancels cleanly without altering tb0
    esc_ev = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    ed.keyPressEvent(esc_ev)
    assert canvas._inline_editor is None
    assert doc.pages[0].text_blocks[0].text == "Alpha paragraph original"

    # 4. Open again and press plain Enter -> commits, replaces strokes (no duplicates), updates preview & G-code
    assert canvas.begin_inline_edit_selected()
    ed2 = canvas._inline_editor
    assert ed2 is not None
    ed2.setPlainText("WWW MMM XXX Updated Text")
    enter_ev = QKeyEvent(
        QKeyEvent.Type.KeyPress,
        Qt.Key.Key_Return,
        Qt.KeyboardModifier.NoModifier,
        "\r",
    )
    ed2.keyPressEvent(enter_ev)
    assert canvas._inline_editor is None
    assert len(doc.pages[0].text_blocks) == 2
    tb0_after_enter = doc.pages[0].text_blocks[0]
    assert tb0_after_enter.id == tb0_id
    assert tb0_after_enter.text == "WWW MMM XXX Updated Text"
    assert len(tb0_after_enter.strokes) != orig_stroke_len
    assert "WWW MMM XXX Updated Text" in st.document_text
    assert tb0_after_enter.anchor_y_mm == pytest.approx(orig_anchor_y, abs=0.05)
    assert tb0_after_enter.bbox_mm.y0 == pytest.approx(orig_bbox_y0, abs=2.0)

    # Preview cache strictly reflects replaced strokes (no stale paths lingering)
    expected_total_hw = sum(len(tb.strokes) for tb in doc.pages[0].text_blocks)
    assert len(doc.pages[0].handwriting_strokes) == expected_total_hw
    assert canvas._drawing_page is doc.pages[0]

    # 5. Edit again using Ctrl+Enter (multiline preserved) -> updates strokes & anchor stays locked
    assert canvas.begin_inline_edit_selected()
    ed3 = canvas._inline_editor
    assert ed3 is not None
    ed3.setPlainText("Short\nMultiline")
    ctrl_enter_ev = QKeyEvent(
        QKeyEvent.Type.KeyPress,
        Qt.Key.Key_Return,
        Qt.KeyboardModifier.ControlModifier,
        "\r",
    )
    ed3.keyPressEvent(ctrl_enter_ev)
    assert doc.pages[0].text_blocks[0].text == "Short\nMultiline"
    assert doc.pages[0].text_blocks[0].anchor_y_mm == pytest.approx(orig_anchor_y, abs=0.05)

    # Generated G-code after edit reflects the exact updated paths
    gen_after_edit = container.gcode_generator.generate(st.trajectories, m, GCodeGenerationConfig())
    assert gen_after_edit.validation_report.is_valid
    assert gen_after_edit.total_writing_length_mm == pytest.approx(
        sum(p.total_writing_length_mm() for p in st.trajectories.pages),
        abs=1.0,
    )

    # 6. Deleting all text via inline Enter cleanly removes the text block and its strokes
    assert canvas.begin_inline_edit_selected()
    ed4 = canvas._inline_editor
    assert ed4 is not None
    ed4.setPlainText("   ")
    ed4.keyPressEvent(
        QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r")
    )
    assert len(doc.pages[0].text_blocks) == 1
    assert doc.pages[0].text_blocks[0].text == "Beta second block"
    assert "Short" not in st.document_text
    assert len(doc.pages[0].handwriting_strokes) == len(doc.pages[0].text_blocks[0].strokes)


def _build_synthetic_n_page_trajectories(
    container: ServiceContainer,
    page_count: int,
    *,
    preset: str = "A5",
    lines_per_page: int = 3,
):
    from core.geometry.strokes import DocumentTrajectories, PageTrajectories, Point2D, VectorStroke

    pc = PageConfig(preset=preset, notebook_thickness_mm=10.0, is_confirmed=True)
    pw, ph = pc.effective_dimensions()
    base_traj = container.synthesizer.synthesize(
        "Line one calibration\nLine two writing\nLine three finish",
        config=SynthesisConfig.from_page_config(pc),
    )
    sample_strokes = base_traj.pages[0].strokes
    pages: list[PageTrajectories] = []
    for p_idx in range(page_count):
        if preset == "Assignment Notebook":
            # Span both top half (y~35mm) and bottom half (y~250mm) to force >=2 Y-axis passes per page
            strokes = [
                VectorStroke(points=[Point2D(x=20.0, y=35.0), Point2D(x=95.0, y=35.0)]),
                VectorStroke(points=[Point2D(x=20.0, y=250.0), Point2D(x=95.0, y=250.0)]),
            ]
        else:
            strokes = [s.model_copy(deep=True) for s in sample_strokes[: max(1, min(len(sample_strokes), lines_per_page * 4))]]
        pages.append(
            PageTrajectories(
                page_index=p_idx,
                width_mm=pw,
                height_mm=ph,
                margin_left_mm=pc.margin_left_mm,
                margin_top_mm=pc.margin_top_mm,
                margin_right_mm=pc.margin_right_mm,
                margin_bottom_mm=pc.margin_bottom_mm,
                strokes=strokes,
                paper_type=pc.paper_type,
                text_content=f"Page {p_idx + 1} content",
            )
        )
    return pc, DocumentTrajectories(profile_name=base_traj.profile_name, seed=42, pages=pages)


@pytest.mark.regression
@pytest.mark.parametrize("target_pages", [1, 3, 10])
def test_single_combined_gcode_export_1_3_and_10_pages(
    qtbot, container: ServiceContainer, tmp_path: Path, monkeypatch, target_pages: int
) -> None:
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from ui.pages.gcode_generator_page import GCodeGeneratorPage
    from ui.pages.print_job_manager_page import PrintJobManagerPage

    pc, traj = _build_synthetic_n_page_trajectories(container, target_pages)
    m = _calibrated_notebook_machine(10.0)
    st = container.active_state
    st.active_machine = m
    st.page_config = pc
    st.trajectories = traj
    st.drawing_document = DrawingDocument.from_document_trajectories(traj)
    st.preview_approved = True

    cfg = GCodeGenerationConfig(orientation=pc.orientation, book_thickness_mm=pc.book_thickness_mm)
    gen = container.gcode_generator.generate(traj, m, cfg)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert gen.page_count == target_pages
    st.gcode_config = cfg
    st.generated_gcode = gen
    st.gcode_outdated = False

    # 1. G-Code Generator export -> strictly ONE .gcode file + explicit filename & path confirmation
    g_page = GCodeGeneratorPage(container)
    qtbot.addWidget(g_page)
    g_page.on_activated()
    gen_dir = tmp_path / f"gen_{target_pages}p"
    gen_dir.mkdir()
    single_dest = gen_dir / f"doc_{target_pages}_pages.gcode"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *args, **kwargs: (str(single_dest), "G-Code Files (*.gcode)")),
    )
    g_page._export_gcode()

    gen_files = list(gen_dir.glob("*.gcode"))
    assert gen_files == [single_dest]
    assert not list(gen_dir.glob("*_pass_*.gcode"))
    assert single_dest.name in g_page.export_confirmation_banner.text()
    assert str(single_dest) in g_page.export_confirmation_banner.text()
    assert g_page._last_export_dialog is not None
    assert single_dest.name in g_page._last_export_dialog.text()
    assert str(single_dest) in g_page._last_export_dialog.text()
    g_page._last_export_dialog.close()

    exported_txt = single_dest.read_text(encoding="utf-8")
    assert exported_txt == gen.combined_gcode
    positions = [exported_txt.index(f"; --- BEGIN PAGE {p} ") for p in range(1, target_pages + 1)]
    assert positions == sorted(positions)

    # 2. Print Job Manager export -> strictly ONE .gcode file + QMessageBox reports filename & full path
    pj_page = PrintJobManagerPage(container)
    qtbot.addWidget(pj_page)
    pj_page.job_name_edit.setText(f"Job_{target_pages}_Pages")
    job_dir = tmp_path / f"job_{target_pages}p"
    job_dir.mkdir()
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        staticmethod(lambda *args, **kwargs: str(job_dir)),
    )
    info_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _parent, title, text, *a, **kw: info_calls.append((title, text)) or QMessageBox.StandardButton.Ok),
    )
    pj_page._export_job()

    expected_job_file = job_dir / f"Job_{target_pages}_Pages.gcode"
    assert list(job_dir.glob("*.gcode")) == [expected_job_file]
    assert expected_job_file.read_text(encoding="utf-8") == gen.combined_gcode
    assert len(info_calls) == 1
    assert expected_job_file.name in info_calls[0][1]
    assert str(expected_job_file) in info_calls[0][1]


@pytest.mark.regression
def test_multipass_multipage_bypasses_separate_files_and_exports_one_combined_gcode(
    qtbot, container: ServiceContainer, tmp_path: Path, monkeypatch
) -> None:
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    from core.printer.multipass import build_multipass_plan
    from ui.pages.gcode_generator_page import GCodeGeneratorPage
    from ui.pages.print_job_manager_page import PrintJobManagerPage

    # Force tall 3-page Assignment Notebook (185x310) with legacy SEPARATE_FILES & unverified firmware pause
    pc, traj = _build_synthetic_n_page_trajectories(container, 3, preset="Assignment Notebook")
    m = _calibrated_notebook_machine(10.0).model_copy(
        update={
            "pause_command": "SEPARATE_FILES",
            "pause_firmware_verified": False,
            "paper_width_mm": pc.page_width_mm,
            "paper_height_mm": pc.page_height_mm,
        }
    )
    plan = build_multipass_plan(traj, m, orientation="portrait")
    assert plan.requires_multipass is True
    assert len(plan.passes) >= 6  # >=2 passes per page across 3 pages

    cfg = GCodeGenerationConfig(
        orientation="portrait",
        book_thickness_mm=10.0,
        enable_multipass=True,
        include_page_pause=True,
    )
    gen = container.gcode_generator.generate(traj, m, cfg)
    assert gen.validation_report.is_valid, gen.validation_report.errors
    assert gen.page_count == 3
    assert gen.pass_count == len(plan.passes)
    assert "SEPARATE_FILES" not in (container.gcode_generator and "")

    st = container.active_state
    st.active_machine = m
    st.page_config = pc
    st.trajectories = traj
    st.drawing_document = DrawingDocument.from_document_trajectories(traj)
    st.gcode_config = cfg
    st.generated_gcode = gen
    st.gcode_outdated = False
    st.preview_approved = True

    # Export via GCodeGeneratorPage -> MUST write 1 file, ZERO _pass_N files
    g_page = GCodeGeneratorPage(container)
    qtbot.addWidget(g_page)
    g_page.on_activated()
    assert "SEPARATE_FILES" not in g_page.summary_label.text()

    gen_dir = tmp_path / "mp_gen"
    gen_dir.mkdir()
    mp_single = gen_dir / "multipass_all_pages.gcode"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        staticmethod(lambda *args, **kwargs: (str(mp_single), "G-Code Files (*.gcode)")),
    )
    g_page._export_gcode()
    assert list(gen_dir.glob("*.gcode")) == [mp_single]
    g_page._last_export_dialog.close()

    # Export via PrintJobManagerPage -> MUST ALSO write 1 file, ZERO handwrite_job_pass_N.gcode
    pj_page = PrintJobManagerPage(container)
    qtbot.addWidget(pj_page)
    pj_page.job_name_edit.setText("handwrite_job")
    pj_dir = tmp_path / "mp_job"
    pj_dir.mkdir()
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        staticmethod(lambda *args, **kwargs: str(pj_dir)),
    )
    popups: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, _t, msg, *a, **kw: popups.append(msg) or QMessageBox.StandardButton.Ok),
    )
    pj_page._export_job()

    pj_files = list(pj_dir.glob("*.gcode"))
    assert pj_files == [pj_dir / "handwrite_job.gcode"]
    assert len(pj_files) == 1
    assert not list(pj_dir.glob("*_pass_*.gcode"))
    assert "handwrite_job.gcode" in popups[0]
    assert str(pj_dir / "handwrite_job.gcode") in popups[0]

    combined = pj_files[0].read_text(encoding="utf-8")
    # Every page & every pass must appear in strict sequential order
    markers = [
        f"; --- BEGIN PAGE {pp.page_index + 1} PASS {pp.pass_index + 1} OF {pp.total_passes_on_page} "
        for pp in plan.passes
    ]
    last_idx = -1
    for mk in markers:
        pos = combined.index(mk)
        assert pos > last_idx
        last_idx = pos

    # Never invents unverified M0/M25 commands, uses safe homing + 3s G4 dwell + positioning dot
    non_comment = [ln.split(";", 1)[0].strip() for ln in combined.splitlines() if ln.split(";", 1)[0].strip()]
    assert "M0" not in non_comment
    assert "M25" not in non_comment
    assert non_comment.count("G4 P3000") == gen.pause_count
    assert non_comment.count("G28 X Y") >= gen.pause_count + 1
    assert non_comment.count("G4 P40") == gen.pause_count

    sim = GCodeSimulator().simulate(combined, m)
    assert sim.validation_report.is_valid
    assert sim.out_of_bounds_count == 0
    assert sim.page_count == 3
    assert sim.pass_count == max(pp.pass_index for pp in plan.passes) + 1
    pen_down_page_passes = {(s.page_index, s.pass_index) for s in sim.segments if s.is_pen_down}
    expected_page_passes = {(pp.page_index, pp.pass_index) for pp in plan.passes}
    assert pen_down_page_passes == expected_page_passes


@pytest.mark.regression
def test_printer_config_pause_mode_legacy_migration_and_incomplete_export_blocked(
    qtbot, container: ServiceContainer, tmp_path: Path
) -> None:
    from core.gcode.exporter import GCodeExportError
    from core.printer.machine_profile import MachineProfile
    from ui.pages.printer_config_page import PrinterConfigPage

    # Default machine profile uses SINGLE_FILE (never SEPARATE_FILES)
    assert MachineProfile(name="Default Check").pause_command == "SINGLE_FILE"

    # Legacy v2.2 machine with SEPARATE_FILES upgrades cleanly to SINGLE_FILE without touching calibration offsets
    legacy = MachineProfile(
        name="Legacy Test",
        profile_version="2.2",
        pause_command="SEPARATE_FILES",
        pen_offset_x_mm=66.4,
        pen_offset_z_mm=-11.2,
        is_calibrated=True,
    )
    migrated = legacy.with_upgraded_speed_defaults()
    assert migrated.profile_version == "2.5"
    assert migrated.pause_command == "SINGLE_FILE"
    assert migrated.pen_offset_x_mm == pytest.approx(66.4)
    assert migrated.pen_offset_z_mm == pytest.approx(-11.2)
    assert migrated.is_calibrated is True

    # PrinterConfigPage dropdown does not expose SEPARATE_FILES
    p_page = PrinterConfigPage(container)
    qtbot.addWidget(p_page)
    combo_data = [p_page.pause_cmd_combo.itemData(i) for i in range(p_page.pause_cmd_combo.count())]
    assert "SEPARATE_FILES" not in combo_data
    assert combo_data == ["SINGLE_FILE", "M0", "M25"]
    container.active_state.active_machine = legacy
    p_page.on_activated()
    assert p_page.pause_cmd_combo.currentData() == "SINGLE_FILE"

    # CombinedGCodeExporter blocks cleanly if combined output is missing a page rather than splitting
    pc, traj = _build_synthetic_n_page_trajectories(container, 3)
    m = _calibrated_notebook_machine(10.0)
    gen = container.gcode_generator.generate(traj, m, GCodeGenerationConfig(book_thickness_mm=10.0))
    cut_at_page2 = gen.combined_gcode.index("; --- BEGIN PAGE 2 ")
    corrupted = gen.model_copy(update={"combined_gcode": gen.combined_gcode[:cut_at_page2]})
    out_file = tmp_path / "should_not_exist.gcode"
    with pytest.raises(GCodeExportError, match="missing Page 2"):
        container.gcode_exporter.export_combined_gcode(
            generated=corrupted,
            dest_path=out_file,
            machine=m,
            page_config=pc,
            validator=container.gcode_validator,
        )
    assert not out_file.exists()
