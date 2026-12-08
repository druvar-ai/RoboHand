# HandWrite Studio Architecture

## Overview

HandWrite Studio is organized into decoupled layers so computer vision, PDF diagram analysis, trajectory geometry, ML inference, printer calibration, SQLite persistence, and the PySide6 desktop interface can be tested and evolved independently without circular imports.

```
app/        -> Configuration, rotating logging, ServiceContainer DI, ProjectManager, entrypoint
core/       -> Pure domain logic:
               - document/     TXT, PDF (PyMuPDF), DOCX, OCR (Tesseract), Unicode validation
               - diagram/      PDF vector & embedded image extraction, CV shape/arrow detection,
                               label association, validation, vectorization, DrawingDocument layout
               - geometry/     Point2D, VectorStroke, Bézier smoothing, affine/bed transforms, SVG
               - handwriting/  Preprocessing, Red Ink Removal, Segmentation, Features, Synthesis
               - printer/      MachineProfile, Anycubic Kobra 2 Neo calibration snippets
               - gcode/        Metric absolute G-code generator & strict safety validator
               - simulation/   Exact G-code parser/simulator for pre-export visual inspection
               - security.py   Path traversal protection, size/ext checks, atomic writes
ml/         -> Optional PyTorch style-conditioned trajectory refinement & checkpoint verification
database/   -> SQLAlchemy ORM, WAL-mode SQLite engine, versioned migrations, repositories
ui/         -> PySide6 desktop shell (Light Green default theme + optional Dark theme):
               - windows/      MainWindow with 15-page sidebar & File/View menus
               - pages/        15 workflow pages including Document Import Diagram Management
                               and interactive Diagram Editor
               - widgets/      ZoomPanImageViewer, RedInkEditorCanvas, DiagramVectorCanvas,
                               StrokePreviewWidget, GCodeCanvasWidget
               - dialogs/      Project, confirmation, and glyph inspector dialogs
```

## Diagram Extraction, Recognition & Reconstruction Pipeline

1. **PDF Graphics & Image Extraction (`core/diagram/pdf_graphics_extractor.py`)**:
   - Inspects PyMuPDF text spans, vector drawings (`get_drawings()`), embedded raster images (`get_image_info(xrefs=True)`), and table bounds (`find_tables()`) on every PDF page so table grids are separated from graphical diagrams.
2. **Computer Vision Shape & Connector Detection (`core/diagram/raster_diagram_detector.py`)**:
   - Combines gradient edge masks and background-difference fill masks to detect rectangles, rounded rectangles, circles, ellipses, diamonds, and nested/layer containers.
   - Masks out detected shape borders and text regions before running `HoughLinesP` + connected-component line tracing and endpoint arrowhead flare detection.
3. **Text & Label Association (`core/diagram/diagram_text_extractor.py`)**:
   - Associates PDF text spans or OCR-extracted text crops (via Tesseract when installed) with enclosing shapes, nearby connectors, and diagram captions. When Tesseract is unavailable, editable label placeholders are preserved rather than silently discarded.
4. **Diagram Vectorization (`core/diagram/diagram_vectorizer.py`)**:
   - Converts shapes into centerline `VectorStroke` paths (closed polygons, cubic Bézier rounded corners, 32-step ellipse curves, arrow shafts + V arrowheads) and converts labels into handwritten trajectories via `HandwritingSynthesizer`.
   - Applies nearest-neighbor pen-up travel optimization across strokes without altering topology.
5. **Unified Layout & Inclusion Control (`core/diagram/diagram_layout.py`)**:
   - Produces a unified `DrawingDocument` supporting `include`, `exclude_reserve_space` (`ReservedBlankRegion`), and `exclude_reflow`, moving complete diagrams to the next page when remaining vertical space is insufficient.
   - Supported diagram types: block diagrams, flowcharts, architecture diagrams, network diagrams, box-and-arrow diagrams, process diagrams, and simple technical diagrams. Unsupported/ambiguous regions are flagged with warnings and editable via manual region selection in Diagram Editor.
