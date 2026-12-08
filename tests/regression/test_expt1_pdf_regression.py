"""End-to-end acceptance & regression test using the uploaded Expt1.pdf fixture."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.diagram.diagram_layout import DocumentLayoutEngine
from core.document.extractor import DocumentExtractor
from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.printer.machine_profile import MachineProfile
from core.simulation.simulator import GCodeSimulator


@pytest.mark.regression
def test_expt1_pdf_end_to_end_diagram_detection_and_gcode(default_machine: MachineProfile) -> None:
    pdf_path = Path("tests/fixtures/Expt1.pdf")
    assert pdf_path.exists(), "tests/fixtures/Expt1.pdf fixture is missing"

    # 1. Import Expt1.pdf -> extracts normal text AND detects embedded diagram on page 1
    doc = DocumentExtractor().extract(pdf_path)
    assert doc.source_type == "pdf"
    assert len(doc.pages) == 1
    assert "Wireshark captures frames after the network card has decoded the signal" in doc.full_text

    diagrams = doc.all_diagrams()
    assert len(diagrams) == 1, f"Expected 1 block diagram in Expt1.pdf, found {len(diagrams)}"
    diag = diagrams[0]

    # 2. Verify thumbnail, page number, shapes (5 main boxes + Physical layer container), and connectors
    assert diag.page_number == 1
    assert len(diag.get_thumbnail_png_bytes()) > 100
    assert len(diag.get_crop_png_bytes()) > 500
    assert len(diag.active_shapes()) >= 6
    assert any(s.is_container for s in diag.active_shapes())
    assert len(diag.active_connectors()) >= 5
    # Label bounding boxes must be preserved (either OCR text or manual editable placeholders when OCR is absent)
    assert len(diag.active_labels()) >= 6

    # 3. Behavior A: Include diagram -> unified DrawingDocument + valid G-code + in-bounds simulation
    engine = DocumentLayoutEngine(HandwritingSynthesizer())
    synth_cfg = SynthesisConfig(
        page_width_mm=default_machine.paper_width_mm,
        page_height_mm=default_machine.paper_height_mm,
        writing_size_mm=5.0,
        line_spacing_mm=8.5,
    )
    diag.inclusion_choice = "include"
    drawing_inc = engine.build_drawing_document(document=doc, config=synth_cfg)
    assert any(len(pg.diagram_strokes) > 10 for pg in drawing_inc.pages)
    assert any(len(pg.handwriting_strokes) > 20 for pg in drawing_inc.pages)

    traj_inc = drawing_inc.to_document_trajectories()
    gcode_inc = GCodeGenerator().generate(traj_inc, default_machine, GCodeGenerationConfig())
    assert gcode_inc.validation_report.is_valid, f"Validation errors: {gcode_inc.validation_report.errors}"
    assert gcode_inc.pen_lifts > 20

    sim = GCodeSimulator().simulate(gcode_inc.combined_gcode, default_machine)
    assert sim.out_of_bounds_count == 0
    assert sim.writing_length_mm > 500.0

    # 4. Behavior B: Exclude with space reserved -> reserves blank region, 0 diagram strokes
    diag.inclusion_choice = "exclude_reserve_space"
    drawing_res = engine.build_drawing_document(document=doc, config=synth_cfg)
    assert sum(len(pg.diagram_strokes) for pg in drawing_res.pages) == 0
    assert sum(len(pg.reserved_regions) for pg in drawing_res.pages) == 1

    # 5. Behavior C: Exclude without space -> reflows content, 0 diagram strokes, 0 reserved regions
    diag.inclusion_choice = "exclude_reflow"
    drawing_ref = engine.build_drawing_document(document=doc, config=synth_cfg)
    assert sum(len(pg.diagram_strokes) for pg in drawing_ref.pages) == 0
    assert sum(len(pg.reserved_regions) for pg in drawing_ref.pages) == 0
