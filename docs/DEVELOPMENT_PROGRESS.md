# Development Progress Log — HandWrite Studio

## Stage 1 — Application Foundation & Printer Pipeline (Completed)
- Created modular workspace structure (`app/`, `core/`, `database/`, `ml/`, `ui/`, `profiles/`, `scripts/`, `docs/`, `tests/`).
- Configured Python 3.12 virtual environment and pinned dependencies in `requirements.txt` and `pyproject.toml`.
- Implemented `AppConfig`, rotating structured logging (`app/logging_config.py`), security helpers (`core/security.py`), and domain exceptions (`core/exceptions.py`).
- Implemented SQLAlchemy SQLite schema (`database/models.py`), versioned migrations v1 & v2 (`database/migrations.py`), and transactional repositories (`database/repositories.py`).
- Implemented document extraction (`core/document/extractor.py`) for TXT, PDF (PyMuPDF), DOCX (`python-docx`), and image OCR (Tesseract) plus Unicode validation (`core/document/text_validator.py`).
- Implemented vector stroke geometry (`core/geometry/`), parametric multi-stroke glyph library (`core/handwriting/glyph_library.py`), Anycubic Kobra 2 Neo uncalibrated machine template, calibration generator, metric absolute G-code generator, strict G-code safety validator, and exact G-code simulator.
- Built 14-page PySide6 desktop UI with dark/light themes, background `QThreadPool` workers, and project save/reopen.

## Stage 2 — Handwriting Analysis & Red Ink Removal (Completed)
- Implemented sample preprocessing (`core/handwriting/preprocessing.py`): EXIF orientation, perspective correction, deskew estimation, lighting/background normalization, denoising, ruled-line removal, and ink segmentation.
- Implemented Red Ink Removal Engine (`core/handwriting/red_ink_removal.py`): HSV hue wraparound, Lab `a*` faded red detection, connected-component classification (ticks, crosses, signatures, annotations, red lines), black/blue ink protection, overlap flagging, Telea inpainting, and interactive `RedInkEditorSession` (before/after, zoom, brush erase, restore, rect region, undo).
- Implemented line/word/character segmentation & skeleton centerline reconstruction (`core/handwriting/segmentation.py`) and 12-metric feature extraction with confidence scoring (`core/handwriting/features.py`) and profile storage (`core/handwriting/profile.py`).

## Stage 3 — Personalized Synthesis, ML Integration, Testing & Packaging (Completed)
- Implemented hybrid synthesis, word/paragraph layout, and automatic pagination (`core/handwriting/synthesizer.py`).
- Implemented PyTorch `StyleConditionedTrajectoryNet` (`ml/models/style_encoder.py`), dataset utilities, SHA-256 checkpoint verification (`ml/training/adapter.py`), and transparent geometry-based fallback (`ml/inference/pipeline.py`).
- Built full automated test suite (`tests/unit/`, `tests/integration/`, `tests/hardware/`, `tests/regression/`) and Windows PyInstaller packaging (`scripts/handwrite_studio.spec`, `scripts/build_exe.ps1`).

## Final Production-Readiness Audit & Verification (2026-12-07)
- **Handwriting Learning Pipeline Fixes**:
  - Fixed double-slanting and double-aspect scaling in `core/handwriting/synthesizer.py` so user-extracted `CharacterTemplate` glyphs preserve their learned sample geometry without applying `base_slant`/`base_aspect` twice, while parametric fallback glyphs continue receiving full style adaptation.
  - Updated `map_segmented_chars_to_templates()` in `core/handwriting/profile.py` to align word-by-word when word counts match, preventing a segmentation split/merge in one word from shifting character labels across subsequent words.
  - Wired actual `HandwritingMLInferencePipeline.refine_strokes()` execution into `HandwritingSynthesizer` when a verified checkpoint is loaded, and added explicit glyph coverage warnings (`extracted` vs `parametric_fallback`).
- **Red Ink Removal Fixes**:
  - Added CIE Lab `a* >= 134` gating to `strong_red` in `core/handwriting/red_ink_removal.py` to prevent false-positive erasures on warm/yellowed paper shadows.
  - Hardened `_detect_non_red_handwriting()` so dark achromatic black-ink overlap cores (`V < 95` with low red excess) remain protected beneath overlapping red cursive signatures.
- **G-Code Validation & Generator Fixes**:
  - Added `UNKNOWN_Z_BEFORE_XY` (rejects XY moves before Z is initialized) and `RAPID_WHILE_PEN_DOWN` (rejects `G0` XY rapid moves while pen is lowered) to `core/gcode/validator.py`.
  - Updated `core/gcode/generator.py` to validate every standalone `per_page_gcode` file in addition to `combined_gcode`, and emit explicit warnings if paper dimensions exceed usable bed bounds.
- **PyInstaller Standalone Executable Build & Launch Verification**:
  - Added `bundled_resources_root()` (`sys._MEIPASS`) in `app/config.py` and `app/container.py` so frozen PyInstaller builds seed `profiles/machines/anycubic_kobra_2_neo.json` cleanly into the runtime directory.
  - Added `startup_error.log` diagnostics and `--smoke-test` verification mode to `app/main.py`.
  - Built `dist/HandWriteStudio/HandWriteStudio.exe` via `scripts/handwrite_studio.spec` (`exit code 0`) and verified standalone launch in both offscreen (`EXIT_CODE=0`, DB & log creation verified) and native Windows GUI mode (`NATIVE_GUI_EXIT_CODE=0`, no `startup_error.log`).
- **Automated Test Suite Verification**:
  - Ran `pytest tests -v`: **39 passed, 1 skipped** (physical Kobra 2 Neo hardware verification intentionally skipped without attached printer hardware).

## Major Upgrade — PDF Diagram Extraction, Unified Drawing Layout & Light Green Theme (2026-12-08)
- **Light Green Application Theme (`ui/theme.py`, `app/config.py`, `ui/pages/settings_page.py`)**:
  - Replaced default dark theme with a centralized, low-glare Light Green palette (`#F1F8F0` main, `#E7F2E5` secondary, `#DCEBDD` sidebar, `#FFFFFF` cards, `#4F8F62` primary accent, `#79A985` secondary accent, `#C7DDC8` borders, `#203328` primary text) while retaining Dark Mode toggle.
  - Updated `StrokePreviewWidget`, `GCodeCanvasWidget`, and `DiagramVectorCanvas` to read canvas colors centrally from `ui/theme.py`.
- **PDF Diagram Detection, Recognition & Vectorization (`core/diagram/`)**:
  - Built `pdf_graphics_extractor.py` (PyMuPDF text spans, vector primitives with compound path decomposition, embedded images, and table exclusion), `raster_diagram_detector.py` (dual-cue edge + fill shape segmentation, container detection, Hough/CC connector & arrowhead detection), `diagram_text_extractor.py`, `diagram_classifier.py`, `diagram_validator.py`, `diagram_vectorizer.py`, `diagram_detector.py`, and `diagram_layout.py`.
  - Unified `DrawingDocument` and `DocumentLayoutEngine` integrate text blocks, diagram blocks, and `ReservedBlankRegion`s for `include`, `exclude_reserve_space`, and `exclude_reflow` modes and convert directly into `DocumentTrajectories` for `GCodeGenerator`.
- **Diagram Management & Diagram Editor UI**:
  - Upgraded `DocumentImportPage` with per-diagram thumbnails, types, labels, confidence, manual region detection, and Include / Exclude (Reserve Space vs Reflow) choices.
  - Added 15th page `DiagramEditorPage` with synchronized Original PDF Crop vs Reconstructed Vector Trajectory previews, component selection/move/resize, label editing, add/delete/restore, scale/offset, zoom/pan, and Undo/Redo.
- **Expt1.pdf Regression & Packaging**:
  - Verified end-to-end detection and vectorization on `tests/fixtures/Expt1.pdf` (page text + 1 block diagram: 5 boxes + Physical container + 5 vertical connectors + preserved label boxes) through G-code validation and simulation.
  - Ran `pytest tests -v`: **45 passed, 1 skipped** (physical Kobra 2 Neo hardware verification intentionally skipped without attached printer hardware).
  - Built updated standalone Windows executable `dist\HandWriteStudio\HandWriteStudio.exe` and verified independent launch in native Windows GUI mode (`NATIVE_GUI_EXIT=0`, database/logs/profiles initialized cleanly with zero startup errors).

## Upgrade — Navigation History, Page Configuration, Handwriting Scaling & Global Light Green Theme (2026-12-08)
- **Persistent Navigation Toolbar & History (`ui/navigation.py`, `ui/windows/main_window.py`)**:
  - Added top-left navigation bar (`← Back`, `Forward →`, `Home`, workflow step indicator) with `Alt+Left` / `Alt+Right` shortcuts, state preservation across Back/Forward (no unnecessary regeneration), and unsaved-work confirmation.
  - Ordered sidebar pages cleanly across 14 workflow stages (including `Page Configuration` before `Handwriting Preview`) plus `Settings` and `Logs & Diagnostics` (16 pages total).
- **Dedicated Page Configuration & Final Layout Confirmation (`core/handwriting/page_config.py`, `ui/pages/page_configuration_page.py`, `ui/widgets/page_config_preview_widget.py`, `ui/dialogs/layout_confirm_dialog.py`)**:
  - Added mandatory Page Configuration before handwriting generation supporting A4, A5, A3, Letter, Legal, and Custom mm presets, Portrait/Landscape orientation, 4 margins with usable-area + printer bed-fit readouts, Ruled (7/8/9/10 mm + Custom spacing, first baseline, offset, `"Draw ruled lines"` OFF by default) vs Unruled paper, and live preview.
  - Added `LayoutConfirmationDialog` summary ("Back to Edit" vs "Confirm and Generate Handwriting") prior to vector synthesis and updated `StrokePreviewWidget` to render ruled baseline guides visually when Ruled Paper is active.
- **Live Handwriting Size Scaling (`ui/pages/handwriting_preview_page.py`, `core/handwriting/synthesizer.py`, `core/diagram/diagram_layout.py`)**:
  - Added 50%–200% (5% step) slider, `-5%`/`+5%`/`Reset (100%)` buttons, numeric `%` spinbox, cap-height readout, proportional trajectory/spacing/pagination recalculation, and ruled-spacing overflow guardrails.
- **Global Theme Application & Persistence (`database/migrations.py`, `app/project_manager.py`)**:
  - Applied stylesheet at the `QApplication` level so all dialogs, menus, tooltips, and previews share the default Light Green palette (`#F1F8F0` / `#4F8F62`) or persisted Dark Mode.
  - Added SQLite migration v3 (`page_config_json` on `projects`) and manifest persistence for `PageConfig` and diagram inclusion choices.
- **Verification & Build**:
  - Ran `pytest tests -v`: **51 passed, 1 skipped** (physical Kobra 2 Neo hardware verification intentionally skipped without attached printer hardware).
  - Rebuilt standalone `dist\HandWriteStudio\HandWriteStudio.exe` via `scripts\build_exe.ps1` and verified native Windows GUI launch (`NATIVE_GUI_EXIT=0`, no `startup_error.log`).

## Upgrade — Advanced Multi-Sample Learning, Natural Cursive Engine & Humanization Controls (2026-12-08)
- **Multi-Image Sample Upload & Processing (`core/handwriting/sample_collection.py`, `ui/pages/sample_analysis_page.py`, `ui/dialogs/image_crop_dialog.py`)**:
  - Upgraded `SampleAnalysisPage` with `QFileDialog.getOpenFileNames()` multi-file upload supporting up to **7** images (`.jpg`, `.jpeg`, `.png`, `.tiff`, `.tif`, `.bmp`), live `Handwriting samples: N / 7` counter, explicit rejection of the 8th+ / corrupt / duplicate image, replace/remove/reorder, rotate (`±90°`), interactive crop dialog, per-sample transcripts, quality/sharpness scoring, and include/exclude controls while preserving original files.
- **Multi-Sample Profile Consolidation & Coverage (`core/handwriting/aggregator.py`, `core/handwriting/profile.py`)**:
  - Consolidated up to 7 samples into one `HandwritingProfile` (v2) using MAD-trimmed confidence-weighted aggregation across scale-invariant ratios, separating stable traits from variation/noise, keeping multiple glyph variants per character, extracting observed pair transitions, and producing an honest `CharacterCoverageReport` (`a-z`, `A-Z`, `0-9`, punctuation, ligatures, fallback notice).
- **Strengthened Stroke Extraction & Word-Level Cursive Synthesis (`core/handwriting/segmentation.py`, `core/handwriting/cursive.py`, `core/handwriting/synthesizer.py`, `core/handwriting/quality_report.py`)**:
  - Added junction-angle trace continuation, internal loop circularity measurement, and entry/exit anchor & tangent estimation to centerline skeleton extraction (`analyze_stroke_topology_from_mask`).
  - Implemented word-level cursive synthesis chaining compatible letters via smooth cubic Bézier garland transitions and ligature patterns (`th`, `he`, `ll`, `ee`, `oo`, `in`, `ing`, `ch`, `sh`, `er`, `an`, `on`) while enforcing natural pen lifts at uppercase/punctuation/discontinuous pairs and strictly maintaining pen-up travel between separate words.
  - Added `HandwritingQualityReport` measuring feature-space consistency, slant/width/baseline/word-spacing consistency, actual cursive connection rate, and extracted vs fallback glyph counts.
- **Handwriting Style & Humanization Panel, Side-by-Side Comparison & SQLite v4 (`ui/pages/handwriting_preview_page.py`, `ui/dialogs/sample_comparison_dialog.py`, `database/migrations.py`, `database/repositories.py`)**:
  - Added 12 debounced humanization controls (Cursive Connection, Curve Smoothness, Letter Curvature, Natural Variation, Slant Adjustment, Baseline Variation, Letter Spacing, Word Spacing, Loop Style, Entry/Exit Length, preview-only Stroke Thickness, Handwriting Size), starting presets (`Faithful to Sample`, `Natural Cursive`, `More Expressive`), Reset All, Regenerate Seed, SQLite Save/Load Style, and side-by-side sample comparison dialog.
  - Added safe SQLite migration `v4` (`handwriting_samples` and `saved_handwriting_styles` tables + extended columns on `handwriting_profiles`) preserving existing user profiles.
- **Testing & Executable Build**:
  - Ran `pytest tests -v`: **55 passed, 1 skipped** (hardware test skipped without connected printer).
  - Rebuilt standalone `dist\HandWriteStudio\HandWriteStudio.exe` and verified native Windows GUI launch.

## Upgrade — Physical Notebook Support, Multi-Pass Repositioning, Page Config Layout Fix & Diagram Drag/Outline Engine (2026-12-08)
- **MachineProfile Bounds & Physical Plate Configuration (`core/printer/machine_profile.py`, `ui/pages/printer_config_page.py`, `ui/widgets/plate_diagram_widget.py`)**:
  - Fixed `'MachineProfile' object has no attribute 'effective_usable_bounds'` by implementing geometry/calibration-derived `effective_usable_bounds()`, `effective_travel_span()`, and `requires_multipass()` on `MachineProfile` with full backward compatibility for legacy JSON machine profiles and clear uncalibrated status notices.
  - Added **Physical Plate and Writing Area** controls (`230 × 230 mm` plate dimensions independent of calibrated printer X/Y travel, plate/paper origins, pen mount offsets, safety margins) and live visual Bed/Plate/Travel/Sheet relationship diagram.
- **Notebook Presets & Page Configuration Layout Fix (`core/handwriting/page_config.py`, `ui/pages/page_configuration_page.py`)**:
  - Added **Record Notebook (`173 × 210 mm`)**, **Assignment Notebook (`185 × 310 mm`)**, **Compact Notebook (`170 × 300 mm`)**, and Custom sizes with portrait/landscape support, per-preset margin persistence, pass-count estimation, and multi-pass overlap/registration mark preview.
  - Replaced compressed fixed form with scrollable, spaced two-column `QScrollArea` layout verified cleanly at `1920×1080` and `1280×720`.
- **Multi-Pass Y-Axis Repositioning Engine (`core/printer/multipass.py`, `core/gcode/generator.py`, `core/simulation/simulator.py`, `ui/dialogs/reposition_checkpoint_dialog.py`)**:
  - Implemented element-safe Y-axis pass partitioning (`build_multipass_plan`) keeping letters/words/diagrams intact without duplicating or omitting strokes across Pass 1 (upper alignment) and Pass 2+ (upward shift + lower alignment).
  - Added controlled repositioning checkpoint dialog (`"Y-axis writing region completed. Reposition your notebook."`, 2 s settling delay with **no auto-resume**, Resume / Preview Next Pass / Recheck Alignment / Abort), separate per-pass G-code file export (`SEPARATE_FILES` default when firmware pause is unverified), and pass-filtered G-code simulation.
- **Diagram Editor Pick/Drag, Outline-Only Drawing & 3 Preview Modes (`core/diagram/diagram_models.py`, `diagram_vectorizer.py`, `ui/widgets/diagram_editor_widget.py`, `ui/pages/diagram_editor_page.py`)**:
  - Added whole-diagram pick & drag on paper canvas, proportional corner resize, rotation, snap-to-guide alignment, Undo/Redo, Restore Original Position, and paper boundary clamping synchronized through `DocumentLayoutEngine` to G-code & Simulator.
  - Enforced strict **outline-only** reconstruction (`render_fill_mode = "outline_only"`) with 3 deterministic drawing styles (`precise`, default `natural_hand_drawn`, `expressive_hand_drawn`) and 3 preview modes (`Original Diagram`, `Clean Vector Reconstruction`, `Humanized Pen-Path Preview`).
- **Verification & Build**:
  - Ran `pytest tests -v`: **59 passed, 1 skipped** (hardware test skipped without connected printer).
  - Rebuilt standalone `dist\HandWriteStudio\HandWriteStudio.exe` and verified native Windows GUI launch.

## Upgrade — Scrollable Handwriting Preview, Floating Compact Thumbnail, FullPagePreviewWindow & Drag-and-Drop Document Editor (2026-12-08)
- **Authoritative Document Editor & Cross-Window Synchronization (`core/document/editor_session.py`, `core/diagram/diagram_models.py`, `core/handwriting/synthesizer.py`, `app/project_manager.py`)**:
  - Standardized a single authoritative `DrawingDocument` model synced across `HandwritingPreviewPage`, `CompactPageThumbnailWidget`, `PageThumbnailNavigator`, `FullPagePreviewWindow`, `PageTrajectories`, and `GCodeGenerator`.
  - Implemented `move_text_block`, `move_diagram_block`, `resize_diagram_block`, `move_diagram_between_pages` (with room/overlap validation and zero duplication), `delete_element` (with confirmation), `undo_edit` (`Ctrl+Z`), and `redo_edit` (`Ctrl+Y`). All edits transform underlying vector stroke coordinates and mark previously generated G-code as outdated (`gcode_outdated = True`) until regenerated and revalidated.
  - Persisted edited element positions/dimensions, page assignments, selected page, preview zoom, outdated flag, and bounded undo/redo history via existing `project_manifest.json` + SQLite project storage.
- **Scrollable Workspace, Right Compact Preview & `FullPagePreviewWindow` (`ui/pages/handwriting_preview_page.py`, `ui/windows/full_page_preview_window.py`, `ui/widgets/collapsible_section.py`, `ui/widgets/page_thumbnail_panel.py`, `ui/widgets/stroke_preview_widget.py`)**:
  - Redesigned `HandwritingPreviewPage` with a single top-level vertical `QScrollArea`, collapsible sections (`Document Information`, `Handwriting Controls` in a 2-column slider grid, `Quality Evaluation`, and `Page Preview`), interactive canvas with snap guides & selection handles, right-side aspect-ratio-locked thumbnail + Page Thumbnail Navigator supporting cross-page diagram drops, and `"Open Full Preview"` launching the synchronized resizable `FullPagePreviewWindow` (with Zoom +/-, Fit Window, Actual Size, pan/scroll, page strip, and bidirectional live updates).
- **G-Code Unambiguous Actions, Compact Short Labels & Multiline Tooltips (`ui/pages/gcode_generator_page.py`, `ui/pages/print_job_manager_page.py`, `ui/pages/base_page.py`, `ui/theme.py`)**:
  - Enabled subtitle wrapping on `BasePage`, configured Light Green tooltip styling + 200 ms hover wake-up delay, and kept compact button dimensions while switching to unambiguous labels (`Generate & Validate`, `Validate G-code`, `Preview G-code`, `Checkpoints...`, `Export Passes`, `Export G-code`) paired with full multiline hover tooltips, strict prerequisite gating, stale-G-code lockout banner, separate unverified pass-file preservation, and overwrite confirmation prompts.
- **Verification & Build**:
  - Ran `pytest tests -v`: verifying 62 passed tests + 1 intentionally skipped physical hardware test.
  - Rebuilt standalone `dist\HandWriteStudio\HandWriteStudio.exe` and verified native Windows GUI launch.

## Critical Hardware Safety Fix — Notebook Thickness, Paper Surface Z Reference & Collision Prevention (2026-12-08)
- **Paper Surface Z Reference & Single Authoritative Transform (`core/printer/paper_surface_calibration.py`, `core/printer/machine_profile.py`)**:
  - Implemented `PaperSurfaceCalibration` distinguishing bare-bed Z reference, physical plate thickness, spacer/mounting height, initial notebook thickness estimate (`14.0 mm` treated strictly as an estimate until physically calibrated), measured writing surface Z height, pen tip offset, pen mount mechanism (`spring_loaded` vs `rigid`), pen-down contact Z, pen-up clearance Z, and safe travel Z.
  - Added `paper_surface_calibration.to_machine_z(paper_relative_z)` (+Z upward on Anycubic Kobra 2 Neo) as the single authoritative conversion used across `MachineProfile`, `GCodeGenerator`, `GCodeValidator`, `CalibrationService`, and `GCodeSimulator`.
- **6-Step Paper Surface Z Calibration Wizard & Bare-Bed Protection (`ui/dialogs/paper_surface_wizard.py`, `core/printer/calibration.py`, `ui/pages/calibration_page.py`)**:
  - Created `PaperSurfaceZCalibrationWizard` enforcing Step 1 (`Remove the notebook and any object that obstructs the Z probe`), Step 2 (bare-bed homing/G29 auto-leveling only when bed confirmed empty), Step 3 (place plate/notebook & measure actual surface height without `G28 Z`), Step 4 (low-force jog `<=240 mm/min` within mount compression limits), Step 5 (non-writing pen-up & clip clearance dry run), and Step 6 (explicit operator confirmation, timestamp, profile version).
  - Blocked `G28 Z` / `G29` auto-leveling whenever `notebook_installed` is active (`confirm_bare_bed_homing_clearance`, `CalibrationService.generate_home_axes`, `generate_bare_bed_home_and_level`), separated bare-bed vs writing-job startup sequences (NO `G28 X Y Z` when raised notebook is installed), replaced hardcoded `G0 Z15.000` end lifts with `effective_safe_z()`, and supported coordinate-reference invalidation recovery.
- **Hardware Preflight Checklist, Validator Enforcement & Safety UI (`ui/dialogs/confirm_dialog.py`, `ui/widgets/paper_surface_safety_widget.py`, `core/gcode/validator.py`, `core/gcode/generator.py`)**:
  - Updated `GCodeValidator` and `GCodeGenerator` to reject missing/invalid calibration, lost coordinate reference, unsafe `G28 Z` homing with notebook, pen-down below paper surface (`PEN_BELOW_PAPER_SURFACE`), insufficient pen-up/travel clearance (`PEN_UP_BELOW_SURFACE`, `INSUFFICIENT_SAFE_TRAVEL`), and legacy bare-bed `handwrite_job.gcode` (`G28 X Y Z`, `G0 Z15.000`, `G0 Z6.000`, `G1 Z1.600`).
  - Added 11-point `HardwarePreflightDialog` blocking physical export whenever mandatory checks fail (no warning bypass) and `"Paper Surface & Z Safety"` UI sections with explicit status labels and red unsafe-configuration banners.
- **Safety Regression Testing & Build (`tests/regression/test_paper_surface_z_safety.py`)**:
  - Added unit/regression/UI tests covering 6 mm / 14 mm / 22 mm notebooks + plates, coordinate conversion, lost reference, homing/leveling blocks, `handwrite_job.gcode` rejection, wizard, and preflight gating.
  - Physical hardware calibration on an attached Anycubic Kobra 2 Neo must still be executed manually step-by-step before unattended plotting.

## Upgrade — Anycubic Kobra 2 Neo Pen-Plotter Engine: Slicer Compatibility Investigation, 10 mm Nozzle Clearance, 0°C Heaters & Variable Notebook Thickness (2026-12-08)
- **Empirical File Comparison & Compatibility Diagnostics (`core/gcode/compatibility.py`, `ui/pages/gcode_generator_page.py`)**:
  - Compared generated plotter `handwrite_job.gcode` (`3,249,103` bytes, `127,549` lines, zero `E` moves, zero temperatures, zero slicer layer markers) against sample sliced print `Spider-0.2-19m-PLA.gcode` (`1,575,394` bytes, `57,280` lines, PrusaSlicer 2.6.0 header, `;LAYER_CHANGE` / `;Z:...`, `E`-axis extrusions, `M104`/`M140`/`M109`/`M190`, `; prusaslicer_config` trailer).
  - Implemented `inspect_gcode_*`, `compare_gcode_files`, `evaluate_gcode_compatibility` (separating `Anycubic Slicer Next` 3D-print preview expectations vs `Generic XYZ Viewer` vs `Anycubic Kobra 2 Neo Firmware` execution), and `build_inspection_preview_gcode` (annotated `Inspection & Preview Export` without fake `E` extrusion, fake layer heights, or heater commands).
  - Added separate export targets (`Native Pen Plotter G-code` vs `Inspection & Preview Export`) and `"Compat Report"` inspection dialog in `GCodeGeneratorPage`.
- **Mandatory 10 mm Nozzle Clearance, Collision Envelope & 0°C Heater Policy (`core/printer/paper_surface_calibration.py`, `core/gcode/generator.py`, `core/gcode/validator.py`, `core/simulation/simulator.py`)**:
  - Upgraded `PaperSurfaceCalibration` / `PenNozzleCalibration` with `min_nozzle_clearance_mm=10.0`, `nozzle_to_pen_z_offset_mm`, `nozzle_offset_x_mm`/`y_mm`, `target_nozzle_temp_c=0`, `target_bed_temp_c=0`, and `check_tool_collision_envelope()` verifying >=10.0 mm vertical nozzle-to-paper clearance while pen touches paper, carriage XY bounds, and `RaisedObstacle` clearance for both nozzle/mount and pen tip.
  - Enforced `M104 S0` and `M140 S0` in startup/shutdown/bare-bed G-code sequences; hardened `GCodeValidator` (`FORBIDDEN_COMMAND` for any non-zero `S` temperature or `M109`/`M190`, `TOOL_COLLISION_RISK` for <10 mm nozzle clearance or obstacle envelope violation), removed `G28 Z` and `G4 P2000` 2-second auto-resume from multi-pass checkpoints, and preserved XY/Z coordinate reference on job completion.
- **Variable Notebook Thickness, 8-Step Wizard & Safety UI (`core/handwriting/page_config.py`, `ui/dialogs/paper_surface_wizard.py`, `ui/widgets/paper_surface_safety_widget.py`, `ui/pages/page_configuration_page.py`, `ui/pages/printer_config_page.py`, `core/printer/multipass.py`)**:
  - Added variable `Notebook Thickness` (`notebook_thickness_mm`, `per_preset_thickness_mm` across `Record Notebook`, `Assignment Notebook`, `Compact Notebook (170x300)`, `Custom`) in `PageConfig` and `PageConfigurationPage` synchronized with `MachineProfile` / `PenNozzleCalibration` and `GCodeGenerator`.
  - Upgraded `PaperSurfaceZCalibrationWizard` to 8 steps (`"Pen and Nozzle Calibration"`), `PaperSurfaceSafetyWidget` to `"Pen, Nozzle and Notebook Safety"`, and `PrinterConfigPage` with `"Pen and Nozzle Geometry"` inputs.
  - Tightened `build_multipass_plan()` Y-axis windowing and `_shift_stroke_y()` clamping in `core/printer/multipass.py` so multi-pass boundary strokes stay strictly inside `[0.0, local_h]` without spilling below `usable_min_y_mm`.
  - Added explicit `M104 S0` and `M140 S0` (0°C nozzle and bed heaters) commands across all `CalibrationService` calibration snippets in `core/printer/calibration.py`.
- **Verification & Executable Build**:
  - Ran full automated test suite (`$env:QT_QPA_PLATFORM="offscreen"; .\.venv\Scripts\pytest.exe tests -v`): **71 passed, 1 skipped** (hardware execution test in `tests/hardware/test_simulated_printer_checks.py` skipped without an attached physical Anycubic Kobra 2 Neo).
  - Verified Python smoke test (`.\.venv\Scripts\python.exe -m app.main --smoke-test` exited with code `0`).
  - Rebuilt standalone Windows executable `dist\HandWriteStudio\HandWriteStudio.exe` via `scripts\build_exe.ps1` (`exit code 0`) and verified native Windows GUI launch (`NATIVE_GUI_EXIT_CODE=0`, `STARTUP_ERROR_LOG_PRESENT=FALSE`).
  - Physical hardware verification (actual G-code execution, physical notebook clearance, Z/XY offsets, and plotting on an Anycubic Kobra 2 Neo) remains unverified in hardware until tested on the physical printer.

## Upgrade — Dragging Performance Optimization, Structured Table Reconstruction, Reusable Diagram Library & Real Diagram Labels (2026-12-08)
- **Canvas Caching & Responsive Dragging (`ui/widgets/stroke_preview_widget.py`, `ui/widgets/page_thumbnail_panel.py`)**:
  - Profiled baseline `render_page_onto_painter()` at `92.81 ms` per repaint (~27,854 segment `drawLine` calls on `Expt1.pdf`), explaining mouse-follow drag latency.
  - Replaced per-segment Python loop repaints with precompiled millimeter-space `QPainterPath` caches (`build_strokes_painter_path`), offscreen `QPixmap` static base layer caching, compiled per-element live transform drag overlays, dirty-region `update(dirty_rect)` invalidation, front-to-back spatial hit-testing, and `QPixmap`-cached reusable thumbnail cards.
  - Verified post-optimization drag repaint latency dropped to `8.79 ms` avg (`8.48 ms` internal `paintEvent` avg across 30 frames, `Cache hits=31, misses=2`) with **0** calls to synthesis, OCR, PDF extraction, or G-code generation during mouse drag events.
- **Real Diagram Label Extraction & Learned Handwriting Synthesis (`core/document/ocr_utils.py`, `core/diagram/diagram_text_extractor.py`, `core/diagram/diagram_vectorizer.py`)**:
  - Added offline Windows native WinRT OCR (`Windows.Media.Ocr.OcrEngine`) alongside Tesseract while preserving `is_tesseract_available()` semantics, with intra-word kerning merge (`"IPv4"`) and enclosing-shape association.
  - On `tests/fixtures/Expt1.pdf`, extracted all 17 encapsulation diagram text regions accurately (`Each layer wraps the one above it inside one frame`, `Ethernet`, `14 bytes`, `IPv4`, `20 bytes min`, `TCP`, `HTTP data`, `the GET request`, `FCS`, `4 bytes`, `Data Link`, `Network`, `Transport`, `Application`, `Physical: the whole frame travels as signals on the wire`) — replacing all `[shape_X label]` / `Label 1` placeholders, rejecting any `manual_placeholder` strings from G-code generation, and clamping shape-enclosed handwriting labels cleanly inside their parent boxes.
- **Structured Table Extraction, Handwritten Table Synthesis & Interactive Table Editor (`core/document/table_extractor.py`, `core/handwriting/table_synthesizer.py`, `core/document/editor_session.py`, `ui/dialogs/table_editor_dialog.py`)**:
  - Built `StructuredTableExtractor` (PDF vector/text grid extraction collapsing padded PyMuPDF sub-columns, morphological raster/OCR table extraction, DOCX tables) and classified text blocks (`paragraph`, `numbered_list`, `heading`, `table`, `diagram`).
  - Synthesized `Expt1.pdf`'s `"Fields to record"` 5-row × 3-column table (`[0.1388, 0.321, 0.5402]` column width ratios) as `DrawingTableBlock` with 10 outline-only horizontal/vertical border strokes (zero filled shapes) and cell-fitted handwriting strictly clamped within cell boundaries.
  - Added whole-table move/resize, `TableEditorDialog` (col widths, row heights, cell text/padding/alignment/offsets, add/remove rows & cols, geometry lock, border style), cross-page table movement, and Undo/Redo synchronized cleanly with `DrawingDocument` and G-code.
- **Reusable Diagram Library (Section D) & Final Review Element Explorer (`database/models.py`, `database/migrations.py`, `database/repositories.py`, `ui/pages/diagram_library_page.py`, `ui/dialogs/diagram_library_selector_dialog.py`, `ui/pages/handwriting_preview_page.py`, `ui/windows/full_page_preview_window.py`)**:
  - Added SQLite migration v5 (`diagram_library` table) storing full structured vector diagrams with CRUD, search, source filter, rename, duplicate, independent copy editing, Save from Document Import / Diagram Editor, and `"Insert from Diagram Library"` modal/drag insertion in Final Document Review + cross-page moves without duplication.
  - Upgraded `HandwritingPreviewPage` with categorized element listing (`Paragraphs`, `Numbered Lists`, `Tables`, `Diagrams`, `Reserved Blank Areas`), Edit Text / Edit Table, Reorder Up/Down, and Move to Page controls.
- **Testing & Verification**:
  - Added regression suite `tests/regression/test_performance_tables_library_and_expt1.py` covering dragging performance/caching, PDF/raster tables + editor + G-code, Diagram Library CRUD/persistence/insertion, real diagram labels & placeholder rejection, and end-to-end `Expt1.pdf` processing.
  - Ran full automated suite (`$env:QT_QPA_PLATFORM="offscreen"; .\.venv\Scripts\pytest.exe tests -v`): **75 passed, 1 skipped** (hardware execution test in `tests/hardware/test_simulated_printer_checks.py` skipped without an attached physical Anycubic Kobra 2 Neo).
  - Verified Python smoke check (`.\.venv\Scripts\python.exe -m app.main --smoke-test` exited with code `0`).
  - Rebuilt standalone Windows executable `dist\HandWriteStudio\HandWriteStudio.exe` via `scripts\build_exe.ps1` (`exit code 0`) and verified native Windows GUI launch (`NATIVE_GUI_EXIT_CODE=0`, `STARTUP_ERROR_LOG_PRESENT=FALSE`).

## Upgrade — Move Content Between Pages (Previous / Next / Move to Page..., Context Menu & Overflow Handling) (2026-12-11)
- **Unified Cross-Page Element Transfers (`core/document/editor_session.py`)**:
  - Added `move_text_between_pages`, `move_reserved_between_pages`, `move_element_between_pages` dispatcher, `append_new_blank_page`, `shrink_element_to_fit_page`, and `duplicate_element` alongside existing `move_diagram_between_pages` and `move_table_between_pages`.
  - Supports moving text blocks/paragraphs/numbered lists (with cursive stroke continuity, minor slant overhang tolerance, and ruled baseline snapping on ruled pages), complete structured tables (preserving all rows, columns, merged spans, borders, cell text, and widths/heights), complete diagrams (shapes, connectors, arrowheads, labels), and reserved blank regions without duplication or silent clipping.
  - Added automatic empty-source-page cleanup, structured overflow diagnostics (`overflow_code`, `can_shrink`, `"The selected element does not fit on this page."`), atomic `Create New Page` support matching active `PageConfig`, Undo (`Ctrl+Z`) / Redo (`Ctrl+Y`), and `mark_gcode_outdated()` invalidation.
- **UI Controls, Dialogs & Canvas Context Menu (`ui/dialogs/move_to_page_dialog.py`, `ui/widgets/stroke_preview_widget.py`, `ui/pages/handwriting_preview_page.py`, `ui/windows/full_page_preview_window.py`)**:
  - Created `MoveToPageDialog` listing pages with element counts and `+ Create New Page` plus `prompt_overflow_resolution` offering **Move to another page**, **Reduce element size**, and **Cancel**.
  - Added right-click `contextMenuEvent` / `build_element_context_menu()` on `StrokePreviewWidget` and `element_list` (`Move to Previous Page`, `Move to Next Page`, `Move to Page...`, `Duplicate`, `Delete`) and added transfer controls to both `HandwritingPreviewPage` and `FullPagePreviewWindow` toolbar without button clipping or overcrowding.
- **Verification**:
  - Added `tests/regression/test_move_content_between_pages.py` covering Tests A–E (`Expt1.pdf` Page 2→1 text, Page 3→1 table, Page 1→2 element, Page 3→4 diagram, Undo/Redo), overflow prompts, `Reduce element size`, `Create New Page`, ruled baseline alignment, context menu, duplicate, project save/reopen persistence, and calibrated 14 mm notebook / 10 mm nozzle-clearance G-code validation (`M104 S0`, `M140 S0`).
  - Full test suite (`$env:QT_QPA_PLATFORM="offscreen"; .\.venv\Scripts\pytest.exe tests -v`): **77 passed, 1 skipped** (hardware execution test in `tests/hardware/test_simulated_printer_checks.py` skipped without an attached physical printer).
  - Rebuilt standalone Windows executable `dist\HandWriteStudio\HandWriteStudio.exe` via `scripts\build_exe.ps1` (`exit code 0`), passed `--smoke-test`, and verified native GUI launch (`NATIVE_GUI_ALIVE=True`, `STARTUP_ERROR_LOG_PRESENT=False`).

## Upgrade — Complete Word-Style Editable Document Editor (2026-12-12)
- **Authoritative Semantic Document Model & Sync (`core/document/semantic_document.py`, `core/diagram/diagram_models.py`, `core/document/editor_session.py`)**:
  - Added `SemanticDocument`, `SemanticPage`, `SemanticElement`, `SemanticTextFormat`, `DrawingImageBlock`, `DrawingSeparatorBlock`, diagram component grouping/stroke thickness (`group_id`, `stroke_width_mm`), table `border_thickness_mm`, and page `columns` synchronized atomically with `DrawingDocument` and vector `DocumentTrajectories` on every edit, Undo/Redo, save, and project reopen.
  - Added true multi-page vector PDF export (`export_drawing_document_pdf` via `pymupdf`) alongside Markdown, plain text, and JSON semantic exports.
- **Incremental Handwriting Preservation & Semantic Operations (`core/handwriting/synthesizer.py`, `core/handwriting/table_synthesizer.py`, `core/document/semantic_editor.py`)**:
  - Added `HandwritingSynthesizer.synthesize_semantic_block()` supporting inline bold, italic, underline, strikethrough, font size, alignment, line/paragraph spacing, indentation, headings/subheadings, lists, and blockquotes while preserving the active learned `HandwritingProfile`, cursive connections, and humanization settings.
  - Added `TableSynthesizer.rebuild_single_cell_handwriting()`, `merge_cells()`, and `split_cell()` for single-cell handwriting regeneration and row/col/span editing without flattening or disturbing sibling cells.
  - Added paragraph split/merge, component-level diagram edits (labels, shapes, arrows, thickness, group/ungroup, rotation via `DiagramComponentsDialog`), image insertion/move/resize/crop/rotate + optional OpenCV vector tracing, page insert/duplicate/delete/reorder/breaks/auto-reflow, and document-wide Find & Replace (`FindReplaceDialog`).
- **Word-Style Full-Page Preview & Autosave Recovery (`ui/windows/full_page_preview_window.py`, `ui/widgets/stroke_preview_widget.py`, `app/project_manager.py`, `ui/windows/main_window.py`)**:
  - Upgraded `FullPagePreviewWindow` with `File`, `Edit`, `Insert`, `Format`, `Layout`, `View` menu bar, two compact formatting/toolbars, Cut/Copy/Paste clipboard, `Fit Width`, rulers/margins/layout boundaries toggles, double-click `InlineTextEditOverlay` direct cursor editing for paragraphs and table cells, `Shift+Click` multi-select, arrow-key nudging, periodic + post-edit atomic autosave, `Save As`, and crash recovery.
- **Verification**:
  - Added `tests/regression/test_word_style_document_editor.py` covering incremental text/cell/diagram/image edits, formatting, split/merge, page insert/delete/reorder/reflow, Find & Replace, `FullPagePreviewWindow` inline editing, vector PDF/Markdown export, `Save As` / crash recovery, and calibrated 14 mm notebook / 10 mm nozzle-clearance G-code validation (`M104 S0`, `M140 S0`).
  - Full test suite (`$env:QT_QPA_PLATFORM="offscreen"; .\.venv\Scripts\pytest.exe tests -v`): **79 passed, 1 skipped** (hardware execution test in `tests/hardware/test_simulated_printer_checks.py` skipped without an attached physical printer).
  - Rebuilt standalone Windows executable `dist\HandWriteStudio\HandWriteStudio.exe` via `scripts\build_exe.ps1` (`exit code 0`), verified Python/EXE `--smoke-test` (`exit code 0`), and verified native GUI startup without `startup_error.log`.


## Upgrade — Side-Mounted Pen Hardware Offsets, Manual Calibration & Zero-Heater Plotter G-Code (2026-12-14)
- **Authoritative Coordinate Transformation & Signed Offsets (`core/geometry/transforms.py`, `core/printer/machine_profile.py`, `profiles/machines/anycubic_kobra_2_neo.json`)**:
  - Defined explicit signed offset convention `pen_tip_relative_to_nozzle` (`pen_world = nozzle_world + offset`; `nozzle_world = pen_target - offset`) with nominal reference estimates for Anycubic Kobra 2 Neo (`offset_x_mm = +65.0`, `offset_y_mm = 0.0`, `offset_z_mm = -10.0`, default `origin_x_mm = 75.0`), marked `is_calibrated = False` until manually verified.
  - Added unified `pen_to_nozzle_carriage_xy`, `pen_to_nozzle_carriage_xyz`, `nozzle_to_pen_tip_xy`, `paper_to_nozzle_trajectory_point`, `paper_footprint_nozzle_bounds`, and `check_transformed_carriage_bounds` used consistently by `GCodeGenerator`, `CalibrationService`, `GCodeValidator`, `MultiPassDocumentPlan`, `PlateRelationshipWidget`, and `GCodeCanvasWidget`.
- **Manual Calibration Architecture & Safety Validation (`core/printer/paper_surface_calibration.py`, `core/printer/calibration.py`, `core/gcode/validator.py`, `core/gcode/generator.py`, `core/gcode/compatibility.py`)**:
  - Added `"manual"` calibration mode (`save_manual_calibration`) so manual measurements no longer require automatic inductive Z-probing or `G29` auto-leveling, while continuing to enforce finite offsets, negative `pen_offset_z_mm`, `>= 10.0 mm` nozzle-to-paper clearance, `pen_up >= pen_down + 2.0 mm`, `safe_z >= pen_up`, and raised-obstacle collision checks.
  - Updated `MachineProfile`, `CalibrationService`, `GCodeGenerator`, and `GCodeValidator` so generated pen-plotter G-code is strictly XYZ-only with **zero heating commands** (`M104`/`M109`/`M140`/`M190` forbidden), **zero extrusion** (`E`/`G92`/`M82`/`M83` forbidden), and **zero auto-probing** (`G29`/`M420` forbidden), plus multi-pass 2-second boundary settling wait (`G4 P2000`) before manual notebook repositioning checkpoints (`M0`/`M25` or `SEPARATE_FILES`).
  - Added 10-point `GCodeValidator.validate_export_readiness()` enforced on export in `ui/pages/gcode_generator_page.py`, plus `CalibrationService.generate_manual_test_position()` safe dry-run snippets.
- **Redesigned Printer Config & Manual Calibration UI (`ui/pages/printer_config_page.py`, `ui/pages/calibration_page.py`, `ui/widgets/paper_surface_safety_widget.py`, `ui/widgets/plate_diagram_widget.py`)**:
  - Updated `PrinterConfigPage` with Printer Model, Pen Mounting Orientation, signed X/Y/Z offsets, Paper Surface Reference, live Nominal vs Calibrated `Δ` summary, and updated visual diagram markers.
  - Upgraded `CalibrationPage` into a full scrollable Manual Calibration workspace with manual offset/height/thickness inputs, live nozzle-clearance validation banner, `Δ` vs nominal comparison, safe manual test-position controls, and persistent calibration logging.
- **Verification**:
  - Added `tests/regression/test_hardware_offsets_manual_calibration_gcode.py` covering nominal reference values, signed `(pen - offset)` transformations, manual calibration save/blocking rules, `Record` (`173×210 mm`) & `Assignment` (`185×310 mm`) presets, multi-pass `G4 P2000` boundary pause, and 10-point export validation.
  - Full automated test suite (`$env:QT_QPA_PLATFORM="offscreen"; .\.venv\Scripts\pytest.exe tests -v --tb=short`): **82 passed, 1 skipped** (hardware execution test in `tests/hardware/test_simulated_printer_checks.py` skipped without an attached physical Anycubic Kobra 2 Neo; physical printer compatibility is NOT claimed without hardware testing).
  - Updated `README.md`, `docs/CALIBRATION_GUIDE.md`, and added `docs/GCODE_SAFETY.md`.
