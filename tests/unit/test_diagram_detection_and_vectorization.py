"""Unit tests for PDF vector/raster diagram detection, shapes, arrows, labels, layout, G-code, and Light Green theme."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pymupdf
import pytest

from app.config import AppConfig
from core.diagram.diagram_detector import PDFDiagramDetector
from core.diagram.diagram_layout import DocumentLayoutEngine
from core.diagram.diagram_models import (
    BBox,
    DetectedDiagram,
    DiagramConnector,
    DiagramLabel,
    DiagramShape,
)
from core.diagram.diagram_validator import DiagramValidator
from core.diagram.diagram_vectorizer import DiagramVectorizer
from core.diagram.raster_diagram_detector import RasterDiagramDetector
from core.document.extractor import DocumentExtractor
from core.gcode.generator import GCodeGenerator
from core.gcode.models import GCodeGenerationConfig
from core.geometry.strokes import Point2D
from core.handwriting.synthesizer import HandwritingSynthesizer, SynthesisConfig
from core.printer.machine_profile import MachineProfile
from ui.theme import get_palette, get_stylesheet


@pytest.mark.unit
def test_light_green_theme_palette_and_default_config(tmp_path: Path) -> None:
    cfg = AppConfig(workspace_root=tmp_path)
    assert cfg.theme == "light_green"

    pal = get_palette("light_green")
    assert pal.main_bg == "#F1F8F0"
    assert pal.secondary_bg == "#E7F2E5"
    assert pal.sidebar_bg == "#DCEBDD"
    assert pal.card_bg == "#FFFFFF"
    assert pal.primary_accent == "#4F8F62"
    assert pal.primary_text == "#203328"

    qss = get_stylesheet("light_green")
    assert "#F1F8F0" in qss
    assert "#4F8F62" in qss


@pytest.mark.unit
def test_raster_detector_finds_rect_circle_and_arrow() -> None:
    img = np.full((320, 560, 3), 255, dtype=np.uint8)
    # Rectangle on left
    cv2.rectangle(img, (40, 100), (180, 200), (40, 40, 40), 2)
    # Circle on right
    cv2.circle(img, (430, 150), 55, (40, 40, 40), 2)
    # Arrow connecting rectangle to circle
    cv2.arrowedLine(img, (186, 150), (368, 150), (30, 30, 30), 2, tipLength=0.14)

    res = RasterDiagramDetector().detect(img)
    assert res.is_valid_diagram
    kinds = {s.kind for s in res.shapes}
    assert "rectangle" in kinds or "rounded_rectangle" in kinds
    assert "circle" in kinds
    assert any(c.kind in {"arrow", "double_arrow", "line"} for c in res.connectors)


@pytest.mark.unit
def test_pdf_vector_diagram_and_multipage_extraction(tmp_path: Path) -> None:
    pdf_path = tmp_path / "vector_diagrams.pdf"
    doc = pymupdf.open()

    # Page 1: vector boxes + connecting line + text labels
    p1 = doc.new_page(width=595, height=842)
    p1.insert_text((72, 72), "Page 1 intro paragraph before diagram.")
    sh1 = p1.new_shape()
    sh1.draw_rect(pymupdf.Rect(90, 150, 210, 210))
    sh1.draw_rect(pymupdf.Rect(300, 150, 420, 210))
    sh1.draw_line(pymupdf.Point(210, 180), pymupdf.Point(300, 180))
    sh1.finish(color=(0, 0, 0), width=1.5)
    sh1.commit()
    p1.insert_text((115, 185), "Input")
    p1.insert_text((325, 185), "Output")

    # Page 2: second vector diagram cluster
    p2 = doc.new_page(width=595, height=842)
    p2.insert_text((72, 72), "Page 2 continuation paragraph.")
    sh2 = p2.new_shape()
    sh2.draw_rect(pymupdf.Rect(100, 140, 220, 200))
    sh2.draw_rect(pymupdf.Rect(100, 260, 220, 320))
    sh2.draw_line(pymupdf.Point(160, 200), pymupdf.Point(160, 260))
    sh2.finish(color=(0, 0, 0), width=1.5)
    sh2.commit()
    p2.insert_text((125, 175), "Step A")
    p2.insert_text((125, 295), "Step B")

    doc.save(str(pdf_path))
    doc.close()

    extracted = DocumentExtractor().extract(pdf_path)
    assert len(extracted.pages) == 2
    assert len(extracted.pages[0].diagrams) >= 1
    assert len(extracted.pages[1].diagrams) >= 1

    d1 = extracted.pages[0].diagrams[0]
    assert d1.source_kind == "vector"
    assert len(d1.shapes) >= 2
    lbl_texts = " ".join(l.text for l in d1.labels)
    assert "Input" in lbl_texts and "Output" in lbl_texts


@pytest.mark.unit
def test_diagram_inclusion_reserve_space_and_reflow_layout(default_machine: MachineProfile) -> None:
    diag = DetectedDiagram(
        id="d_test",
        page_number=1,
        page_bbox_pt=BBox(x0=72, y0=120, x1=472, y1=260),
        source_kind="vector",
        diagram_type="block_diagram",
        shapes=[
            DiagramShape(id="s1", kind="rectangle", bbox=BBox(x0=0.05, y0=0.2, x1=0.40, y1=0.8)),
            DiagramShape(id="s2", kind="circle", bbox=BBox(x0=0.60, y0=0.2, x1=0.95, y1=0.8)),
        ],
        connectors=[
            DiagramConnector(
                id="c1",
                kind="arrow",
                points=[Point2D(x=0.40, y=0.5), Point2D(x=0.60, y=0.5)],
                has_end_arrow=True,
                source_shape_id="s1",
                target_shape_id="s2",
            )
        ],
        labels=[
            DiagramLabel(id="l1", text="Start", bbox=BBox(x0=0.10, y0=0.35, x1=0.35, y1=0.65), shape_id="s1", source="pdf_text"),
            DiagramLabel(id="l2", text="End", bbox=BBox(x0=0.65, y0=0.35, x1=0.90, y1=0.65), shape_id="s2", source="pdf_text"),
        ],
    )

    engine = DocumentLayoutEngine(HandwritingSynthesizer())
    text = "Paragraph before diagram.\n\nParagraph after diagram."

    # 1. Include diagram -> emits diagram strokes + valid G-code with Z pen lifts
    diag.inclusion_choice = "include"
    doc_inc = engine.build_drawing_document(text_fallback=text, diagrams=[diag], config=SynthesisConfig())
    assert len(doc_inc.pages[0].diagram_strokes) > 5
    gen = GCodeGenerator().generate(doc_inc.to_document_trajectories(), default_machine, GCodeGenerationConfig())
    assert gen.validation_report.is_valid
    assert gen.pen_lifts >= 5

    # 2. Exclude + reserve space -> 0 diagram strokes, 1 ReservedBlankRegion
    diag.inclusion_choice = "exclude_reserve_space"
    doc_res = engine.build_drawing_document(text_fallback=text, diagrams=[diag], config=SynthesisConfig())
    assert len(doc_res.pages[0].diagram_strokes) == 0
    assert len(doc_res.pages[0].reserved_regions) == 1

    # 3. Exclude + reflow -> 0 diagram strokes, 0 ReservedBlankRegion
    diag.inclusion_choice = "exclude_reflow"
    doc_ref = engine.build_drawing_document(text_fallback=text, diagrams=[diag], config=SynthesisConfig())
    assert len(doc_ref.pages[0].diagram_strokes) == 0
    assert len(doc_ref.pages[0].reserved_regions) == 0


@pytest.mark.unit
def test_diagram_validator_flags_disconnected_and_unrecognized() -> None:
    diag = DetectedDiagram(
        id="d_bad",
        page_number=1,
        page_bbox_pt=BBox(x0=0, y0=0, x1=200, y1=100),
        source_kind="embedded_image",
        diagram_type="flowchart",
        shapes=[DiagramShape(id="s1", kind="rectangle", bbox=BBox(x0=0.1, y0=0.1, x1=0.4, y1=0.4))],
        connectors=[DiagramConnector(id="c1", kind="line", points=[Point2D(x=0.8, y=0.8), Point2D(x=0.9, y=0.9)])],
        labels=[DiagramLabel(id="l1", text="[Label 1]", bbox=BBox(x0=0.15, y0=0.15, x1=0.35, y1=0.35), source="manual_placeholder")],
        ocr_available=False,
    )
    issues, conf = DiagramValidator().validate(diag)
    codes = {i.code for i in issues}
    assert "DISCONNECTED_CONNECTORS" in codes
    assert "UNRECOGNIZED_TEXT" in codes
    assert conf < 0.85
