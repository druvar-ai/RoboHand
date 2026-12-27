# Desktop-to-Android Feature Parity Matrix

| Feature | Desktop (Windows / PySide6) | Android Phase 1 Status | Planned Phase |
|---|---|---|---|
| Local SQLite Database | SQLAlchemy v5 | **Room SQLite v1 scaffolded** | Phase 1 (complete) |
| Atomic Local Project Storage | `core/security.py` | **`LocalFileStore` implemented** | Phase 1 (complete) |
| Projects Create / List / Delete | Implemented | **Implemented in Compose UI** | Phase 1 (complete) |
| Dark Mode Theme (`#141416`) | Implemented | **Material 3 Dark Theme implemented** | Phase 1 (complete) |
| Coordinate Transforms (`pen = nozzle + offset`) | `core/geometry/transforms.py` | **Ported & unit-tested in Kotlin** | Phase 1 (complete) |
| Secondary Stroke Elimination (`f,i,j,t,T`) | `core/handwriting/synthesizer.py` | **Ported & unit-tested in Kotlin** | Phase 1 (complete) |
| Offline-First / No Cloud Backup | Local-only | **Enforced in Manifest & XML rules** | Phase 1 (complete) |
| Document Import (TXT/PDF/DOCX) | Implemented | **SAF TXT, DOCX, text-based PDF, & scanned PDF (`PdfRenderer` + offline ML Kit OCR)** | v1.1.0 (complete) |
| Handwritten PDF OCR (TrOCR) | PyTorch CPU | **Bundled Google ML Kit Latin v16.0.1** (printed text offline; cursive handwriting accuracy unverified) | v1.1.0 (partial) |
| Built-In Document Scanner & Photo-to-PDF | N/A | **CameraX, Photo Picker, edge detect, homography crop, filters, `Save PDF`, `Process Directly`** | v1.1.0 (complete) |
| Text Editor + Find/Search | Implemented | **Implemented in Compose** (Undo/Redo, literal search, wrap-around) | Phase 2 (complete) |
| Page Config (A5/Record/Assignment/Margins) | Implemented | **Implemented in Compose** (presets, ruling, scale, spacing, slant, variation, humanization, fast mode, continuity) | Phase 3 (complete) |
| Handwriting Profile Manager | Implemented | **Create/Rename/Delete/Select + Touchscreen capture + compatible JSON import** (on-device PyTorch training not supported) | Phase 3 (partial) |
| Handwriting Synthesis & Continuity | Python + NumPy/PyTorch | **Implemented (`NativeHandwritingEngine` v2: 94 glyphs + personal overrides + continuous word paths + secondary omit)** | Phase 3 (complete) |
| Interactive Preview & Multi-Select Edit | PySide6 canvas | **Select Word/Line, Multi-select, Drag, Delete, Prev/Next Page Move, Undo/Redo** | Phase 3 (complete) |
| Empty-Space Cleanup (Page/Doc) | Implemented | **Current-page vertical compaction implemented** (`DocumentEditorOps.compactVerticalEmptySpace`) | Phase 3 (partial) |
| Combined Single-File G-Code Export | Implemented | **Single `.gcode` exporter with `F2100`/`F5400`/`F600`, word continuity & Check 4 validation** | Phase 3 (complete) |
| Vector PDF Export | Implemented | **Native `PdfDocument` vector exporter via SAF (`CreateDocument`)** | Phase 3 (complete) |
| Printer Config & Manual Calibration | Implemented | Default Anycubic Kobra 2 Neo seeded in Room (interactive calibration UI planned) | Phase 4 |
