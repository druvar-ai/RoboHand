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
| Document Import (TXT/PDF/DOCX) | Implemented | Navigation scaffold | Phase 2 |
| Handwritten PDF OCR (TrOCR) | PyTorch CPU | Blocked on mobile model quantization (see `ENGINE_COMPATIBILITY.md`) | Phase 4+ |
| Text Editor + Find/Search | Implemented | Navigation scaffold | Phase 2 |
| Page Config (A5/Record/Assignment/Margins) | Implemented | Navigation scaffold | Phase 2 |
| Handwriting Profile Manager | Implemented | Room schema ready; UI scaffold | Phase 3 |
| Handwriting Synthesis & Continuity | Python + NumPy/PyTorch | `HandwritingEngine` contract defined | Phase 2–3 |
| Interactive Preview & Multi-Select Edit | PySide6 canvas | Navigation scaffold | Phase 3 |
| Empty-Space Cleanup (Page/Doc) | Implemented | Planned Kotlin port | Phase 3 |
| Combined Single-File G-Code Export | Implemented | Transform parity done; emitter planned | Phase 4 |
| Vector PDF Export | Implemented | Architecture documented (SAF + `PdfDocument`) | Phase 4 |
| Printer Config & Manual Calibration | Implemented | Default Anycubic Kobra 2 Neo seeded in Room | Phase 4 |
