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
| Document Import (TXT/PDF/DOCX) | Implemented | **SAF `.txt` import implemented** (PDF OCR planned) | Phase 2 (partial) |
| Handwritten PDF OCR (TrOCR) | PyTorch CPU | Blocked on mobile model quantization (see `ENGINE_COMPATIBILITY.md`) | Phase 4+ |
| Text Editor + Find/Search | Implemented | **Implemented in Compose** (Undo/Redo, literal search, wrap-around) | Phase 2 (complete) |
| Page Config (A5/Record/Assignment/Margins) | Implemented | **Implemented in Compose** (A5/Record 7.5 mm/Assignment/A4, ruling, scale, fast mode) | Phase 2 (complete) |
| Handwriting Profile Manager | Implemented | Room schema ready; UI scaffold | Phase 3 |
| Handwriting Synthesis & Continuity | Python + NumPy/PyTorch | **Implemented (`NativeHandwritingEngine`, 94 parametric glyphs, `wordId`, secondary omit)** | Phase 2 (complete) |
| Interactive Preview & Multi-Select Edit | PySide6 canvas | **Vector `Canvas` preview with zoom/pan/ruled lines/multi-page** (multi-select edit Phase 3) | Phase 2–3 |
| Empty-Space Cleanup (Page/Doc) | Implemented | Planned Kotlin port | Phase 3 |
| Combined Single-File G-Code Export | Implemented | Transform parity done; emitter planned | Phase 4 |
| Vector PDF Export | Implemented | Architecture documented (SAF + `PdfDocument`) | Phase 4 |
| Printer Config & Manual Calibration | Implemented | Default Anycubic Kobra 2 Neo seeded in Room | Phase 4 |
