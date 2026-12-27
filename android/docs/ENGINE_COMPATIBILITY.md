# Handwriting Engine Compatibility Analysis (Desktop Python → Android)

## 1. Desktop Pipeline Audit
- **Portable Pure-Math Layer (95% of synthesis & G-code):**
  - Word tokenization, punctuation attachment, `word_id` continuity, line wrapping, ruled/unruled layout (`7.5 mm` Record Book, margins).
  - Parametric glyph generation, cubic Bézier smoothing, `omit_secondary_strokes` (`f, i, j, t, T`).
  - Coordinate transforms (`paper_to_machine_point`), Check 4 writable-margin validation, multi-pass partitioning (`_group_atomic_elements` with `word_buckets`), and G-code emission.
  - **Recommendation:** **Port directly to native Kotlin.** Zero external runtime overhead, deterministic, fast on mobile CPUs, works completely offline, tiny APK footprint.
- **Desktop-Only Dependencies (cannot run directly on Android):**
  - `PySide6` (Qt desktop GUI) → replaced by Jetpack Compose + Material 3.
  - `SQLAlchemy` → replaced by Android Room (SQLite).
  - `PyTorch` (`torch 2.15+cpu` / optional refinement) & `transformers` (`microsoft/trocr-base-handwritten`, ~1.3 GB FP32) → too large for naive bundling; do **not** embed Python/PyTorch in production APK.
  - `OpenCV` / `PyMuPDF` → use Android native `PdfRenderer` / `PdfDocument` / ML Kit-free local libs or ONNX Runtime Mobile when needed.

## 2. Selected Strategy
1. **Primary Synthesis & G-Code Engine:** Native Kotlin (`domain/engine/`, `domain/gcode/`) achieving exact mathematical parity against desktop-exported JSON golden fixtures.
2. **Optional ML Refinement / OCR (Future Phase 4+):** Export compatible models to **INT8 ONNX** and execute locally via **ONNX Runtime Mobile** (`com.microsoft.onnxruntime:onnxruntime-android`) stored in app-private `models/`. Never rely on remote inference or cloud APIs.
3. **Why NOT Embedded Python (Chaquopy)?** Adds 40–100+ MB APK overhead, poor cold-start, complex PyTorch/NumPy/OpenCV binary maintenance on ARM64 Android, and licensing complexity.

## 3. Known Blockers & Parity Notes
- `microsoft/trocr-base-handwritten` requires INT8 quantization and ONNX export before offline mobile inference is practical (~1.3 GB unquantized FP32 exceeds reasonable mobile budgets).
- `research/brush/` (BRUSH dataset & Brown code) remains strictly **non-commercial research only** and must **NOT** be bundled into the Android app.
