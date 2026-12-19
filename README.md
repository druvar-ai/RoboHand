# HandWrite Studio

**AI-Powered Handwriting Replication, PDF Diagram Vectorization, and 3D Printer Automation System (Anycubic Kobra 2 Neo)**

HandWrite Studio is a local, offline-first Windows desktop application built with Python 3.12 and PySide6. It cleans red ink markings from uploaded handwriting samples, analyzes handwriting geometry into reusable profiles, extracts text and diagrams from documents (TXT, PDF, DOCX, scanned images), converts both handwriting and diagrams into true multi-stroke vector pen trajectories, simulates machine motion, and exports validated G-code for pen plotting on an **Anycubic Kobra 2 Neo**.

---

## Key Capabilities

- **17-Page Desktop Interface & Word-Style Document Editor (`FullPagePreviewWindow`):** Persistent Back (`Alt+Left`), Forward (`Alt+Right`), Home, and step indicator navigation across all 17 workflow pages in Light Green Default / Dark themes. Includes a full Word-style editable `FullPagePreviewWindow` (`File`, `Edit`, `Insert`, `Format`, `Layout`, `View` menus, inline text & cell cursor editing preserving learned handwriting style, Bold/Italic/Underline/Strike/Heading/List/Blockquote/Indent/Align formatting, single-cell & merge/split table editing, component-level diagram & image editing/tracing, page insert/duplicate/reorder/breaks/reflow, Find & Replace, rulers/margins/bounds toggles, vector PDF export, `Save As`, autosave, and crash recovery), **Move to Previous Page / Next Page / Page...** with `Create New Page`, **Section D: Diagram Library**, and stale-G-code safety lockout.
- **Page Configuration & Physical Notebook Presets (`core/handwriting/page_config.py`, `core/printer/multipass.py`):** Supports **Record Notebook (`173 × 210 mm`)**, **Assignment Notebook (`185 × 310 mm`)**, **Compact Notebook (`170 × 300 mm`)**, A4, A5, A3, Letter, Legal, and Custom mm dimensions in Portrait/Landscape with per-preset margins, Ruled/Unruled paper, scrollable layout, and automatic multi-pass Y-axis repositioning plans when notebook height exceeds calibrated printer travel.
- **Physical Plate & Multi-Pass Safe Execution (`core/printer/machine_profile.py`, `ui/dialogs/reposition_checkpoint_dialog.py`):** Configures `230 × 230 mm` writing plate geometry independently of calibrated XY travel limits, previews registration marks and overlap regions per pass, lifts pen safely before notebook repositioning checkpoints (with user-confirmed Resume and no auto-resume), and exports validated single or separate per-pass G-code files.
- **PDF Diagram Extraction & Recognition (`core/diagram/`):**
  - Inspects PyMuPDF text blocks, vector drawing primitives, embedded raster images, and structured tables across multi-page PDFs (preserving tables and diagrams as distinct structured objects rather than flattened paragraphs).
  - Extracts real text labels inside diagrams and containers via PDF spans, Tesseract OCR, and built-in offline Windows OCR (`Windows.Media.Ocr`) without silently inventing `"Label 1"` placeholders, and synthesizes actual handwritten labels in the user's learned style inside their enclosing shapes/locations.
  - Detects shapes (rectangles, rounded rectangles, circles, ellipses, diamonds, containers), connecting lines, arrows with arrowheads, and spatial label associations; flags low-confidence regions for manual review.
- **Structured Table Extraction, Handwritten Tables & Table Editor (`core/document/table_extractor.py`, `core/handwriting/table_synthesizer.py`, `ui/dialogs/table_editor_dialog.py`):**
  - Extracts PDF vector/text grid tables (de-duplicating padded borders), DOCX tables, and morphological raster/OCR tables into structured `ExtractedTable` models with exact rows, columns, merged spans, variable column widths, cell text, and alignment.
  - Generates outline-only horizontal and vertical table borders (zero filled rectangles) and wraps/fits handwritten cell text strictly inside cell boundaries using the active `HandwritingProfile`.
  - Includes an interactive `TableEditorDialog` supporting whole-table move/resize, column width & row height editing, cell padding & text alignment/offset adjustment, adding/removing rows & columns, geometry locking, and Undo/Redo.
- **Reusable Diagram Library (`ui/pages/diagram_library_page.py`, `ui/dialogs/diagram_library_selector_dialog.py`):**
  - Stores complete structured vector diagrams (shapes, connectors, arrowheads, labels, relative coordinates, source document metadata, and thumbnails) in SQLite (`diagram_library` table, migration v5).
  - Supports searching, filtering by source PDF, previewing, renaming, duplicating, deleting, independent copy editing without altering library originals, and one-click/drag insertion (`"Insert from Diagram Library"`) during Final Document Review including cross-page moves without duplication.
- **Diagram Inclusion & Layout Control:**
  - **Include:** Vectorizes shapes, connectors, arrowheads, and handwritten labels into the unified `DrawingDocument` layout.
  - **Do not include — Reserve space:** Preserves the diagram's scaled bounding box as a blank `ReservedBlankRegion` while continuing text layout around it.
  - **Do not include — Reflow:** Removes the diagram and reflows remaining paragraphs cleanly across pages.
- **Interactive Outline-Only Diagram Editor & 3-Mode Preview:** Pick, drag, proportionally resize, rotate, and snap-align diagrams cleanly within paper limits (with Undo/Redo and Restore Original Position), choose `Precise`, `Natural hand-drawn` (default), or `Expressive hand-drawn` outline-only styles with zero shape filling, and switch across `Original Diagram`, `Clean Vector Reconstruction`, and `Humanized Pen-Path Preview` views synchronized with the G-code simulator.
- **Red Ink Removal Engine (OpenCV):** Detects red ticks, crosses, signatures, faded red ink, and annotations using HSV wraparound + Lab `a*` chroma analysis while protecting original black/blue handwriting and flagging uncertain overlaps for interactive editing.
- **Multi-Sample Handwriting Profile Learning (`core/handwriting/sample_collection.py`, `aggregator.py`):** Upload up to **7** handwriting images (`.jpg`, `.jpeg`, `.png`, `.tiff`, `.bmp`), rotate/crop/reorder/replace/exclude individual samples, extract centerline topology & character variants, and consolidate into one robust confidence-weighted profile with an honest character/ligature coverage report.
- **Natural Word-Level Cursive Synthesis & Humanization (`core/handwriting/cursive.py`, `synthesizer.py`, `quality_report.py`):** Chains compatible letters into continuous pen-down strokes with smooth cubic Bézier connections and observed ligature transitions while preserving pen lifts at capitals, punctuation, and word gaps; includes 12 live debounced sliders, starting presets (`Faithful to Sample`, `Natural Cursive`, `More Expressive`), SQLite custom style save/load, quality evaluation metrics, and side-by-side sample comparison.
- **Anycubic Kobra 2 Neo Pen-Plotter Hardware Offsets, Manual Calibration & G-Code Safety (`core/geometry/transforms.py`, `core/printer/paper_surface_calibration.py`, `core/gcode/validator.py`, `core/gcode/compatibility.py`):**
  - Uses explicit signed pen-to-nozzle offsets (`pen_tip = nozzle + offset`; nominal `+65.0 mm X`, `0.0 mm Y`, `-10.0 mm Z`) in one authoritative coordinate transformation layer (`carriage = pen_target - offset`) keeping the nozzle >= 10 mm clear above the notebook during pen contact.
  - Emits XYZ-only pen-plotter G-code with **zero heating commands** (no `M104`/`M109`/`M140`/`M190`), **zero extrusion** (`E`), and **zero automatic probing** (`G29`/`M420`), enforcing a 10-point safety check (`validate_export_readiness`) and multi-pass 2-second boundary pause (`G4 P2000`) + manual repositioning checkpoints (`M0`/`M25` or `SEPARATE_FILES`).
  - Replaces mandatory inductive Z-probing with a dedicated **Manual Calibration** page (`ui/pages/calibration_page.py`), Redesigned **Printer Configuration** delta view, and support for Record (`173×210 mm`), Assignment (`185×310 mm`), and arbitrary Custom notebook dimensions.

---

## Installation (Windows, Python 3.12)

```powershell
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
uv pip install --python .venv\Scripts\python.exe torch --index-url https://download.pytorch.org/whl/cpu
```

Optional Tesseract OCR for scanned PDFs and image label recognition:

```powershell
winget install UB-Mannheim.TesseractOCR
```

Initialize database:

```powershell
.\.venv\Scripts\python.exe scripts\init_db.py
```

---

## Launching, Testing & Packaging

```powershell
# Launch Desktop App
.\.venv\Scripts\python.exe -m app.main

# Run Full Automated Test Suite
$env:QT_QPA_PLATFORM="offscreen"
.\.venv\Scripts\pytest.exe tests -v

# Build Windows Executable (dist\HandWriteStudio\HandWriteStudio.exe)
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1
```

> Note: Physical hardware tests in `tests/hardware/` remain skipped unless `HANDWRITE_PHYSICAL_PRINTER_READY=1` is set after physically connecting and calibrating an Anycubic Kobra 2 Neo.

---

## Documentation

- [Architecture Guide](docs/ARCHITECTURE.md)
- [Anycubic Kobra 2 Neo Calibration Guide](docs/CALIBRATION_GUIDE.md)
- [G-Code & Hardware Safety Guide](docs/GCODE_SAFETY.md)
- [Development Progress](docs/DEVELOPMENT_PROGRESS.md)
