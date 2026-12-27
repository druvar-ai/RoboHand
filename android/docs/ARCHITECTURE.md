# HandWrite Studio — Android Architecture (Phase 2)

- **Branch:** `feature/android-app` (branched from `main` @ `e2a2e36 V3.2`)
- **Application ID:** `com.handwritestudio.app`
- **Stack:** Kotlin 2.0.21, Jetpack Compose (BOM 2024.12.01), Material 3, Room 2.6.1 (SQLite), Coroutines/StateFlow, Gradle Kotlin DSL, Storage Access Framework.
- **Min/Target/Compile SDK:** `26 / 35 / 35`

## Offline-First & Privacy Guarantees
- **NO `INTERNET` permission** declared in `AndroidManifest.xml`.
- `android:allowBackup="false"` plus explicit `backup_rules.xml` and `data_extraction_rules.xml` excluding `database`, `file`, and `sharedpref` from cloud backup and device transfer.
- All projects, documents, handwriting profiles, machine profiles, and local assets live inside Android app-private storage (`filesDir`) or APK `assets/`.
- Independent SQLite database (`handwrite_studio_android.db`) — never touches Windows desktop SQLite.

## Package Structure
- `data/db/`: Room entities (`ProjectEntity`, `DocumentEntity`, `HandwritingProfileEntity`, `HandwritingSampleEntity`, `MachineProfileEntity`, `CalibrationRecordEntity`, `AppSettingEntity`), DAOs, and `HandWriteDatabase` (schema export enabled).
- `data/storage/`: `LocalFileStore` providing atomic temp-write + rename for large trajectory JSONs and documents, plus path-traversal-guarded project deletion.
- `data/repository/`: `HandWriteRepository` encapsulating IO-dispatched CRUD and default Anycubic Kobra 2 Neo seeding (`origin_x=50`, `usable_min_x=0`, `pen_offset_x=+50`, `pen_offset_z=-10`, speeds `2100/5400/600`).
- `domain/gcode/`: `CoordinateTransforms` (exact Kotlin port of desktop `pen_world = nozzle_world + offset`, portrait/landscape transforms, and semantic `eliminateSecondaryStrokes`).
- `domain/model/`: `PaperPreset` (`A5`, `Record Notebook` 7.5 mm, `Assignment Notebook`, `A4`, `Custom`) and `PageConfig`.
- `domain/editor/`: `TextSearchHelper` (literal case-insensitive full-document search with wrap-around navigation, zero regex injection).
- `domain/engine/`: `HandwritingEngine` contract and `NativeHandwritingEngine` backed by the exact 94-glyph desktop parametric library (`assets/parametric_glyphs.json`), stable `wordId = "p{page}_w{seq}"` tagging, secondary stroke elimination (`f, i, j, t, T`), word wrapping, and form-feed page breaks.
- `domain/export/`: `DocumentExportModels` groundwork for Phase 4.
- `ui/`: Deep charcoal Material 3 dark theme (`#141416`), `MainViewModel` (debounced 300 ms single-flight generation with latest-request-wins `Job` cancellation), and Compose screens: `TextEditorScreen`, `PageConfigScreen`, `HandwritingPreviewScreen` (vector `Canvas` on white paper, ruled lines, pinch-zoom/pan), and `DocumentImportScreen` (SAF `.txt` import).

## Export Architecture (Planned for Phase 4)
- **Vector PDF Export:** Android `PdfDocument` rendering vector `Path` strokes directly onto white physical-dimension pages (mm → 72 pt/in), independent of dark theme, saved via Storage Access Framework (`ACTION_CREATE_DOCUMENT`).
- **G-Code Export:** Native Kotlin port of `GCodeGenerator` + `GCodeValidator` preserving `word_id` continuous pen contact, secondary stroke elimination, homing safety, and writable-margin Check 4 validation.

## Recommended Phase 3 Sequence
1. Interactive word/block selection, dragging, deletion, and multi-page transfer on `HandwritingPreviewScreen`.
2. Empty-space cleanup (current page & entire document) preserving handwriting strokes.
3. Handwriting profile management & sample capture UI.
4. Instrumented Room + Compose UI tests on an attached Android device/emulator.
