# HandWrite Studio — Android Architecture (Phase 1)

- **Branch:** `feature/android-app` (branched from `main` @ `e2a2e36 V3.2`)
- **Application ID:** `com.handwritestudio.app`
- **Stack:** Kotlin 2.0.21, Jetpack Compose (BOM 2024.12.01), Material 3, Room 2.6.1 (SQLite), Coroutines/StateFlow, Gradle Kotlin DSL, Storage Access Framework.
- **Min/Target/Compile SDK:** `26 / 35 / 35`

## Offline-First & Privacy Guarantees
- **NO `INTERNET` permission** declared in `AndroidManifest.xml`.
- `android:allowBackup="false"` plus explicit `backup_rules.xml` and `data_extraction_rules.xml` excluding `database`, `file`, and `sharedpref` from cloud backup and device transfer.
- All projects, documents, handwriting profiles, machine profiles, and local ML models live inside Android app-private storage (`filesDir`).
- Independent SQLite database (`handwrite_studio_android.db`) — never touches Windows desktop SQLite.

## Package Structure
- `data/db/`: Room entities (`ProjectEntity`, `DocumentEntity`, `HandwritingProfileEntity`, `HandwritingSampleEntity`, `MachineProfileEntity`, `CalibrationRecordEntity`, `AppSettingEntity`), DAOs, and `HandWriteDatabase` (schema export enabled).
- `data/storage/`: `LocalFileStore` providing atomic temp-write + rename for large trajectory JSONs and models, plus path-traversal-guarded project deletion.
- `data/repository/`: `HandWriteRepository` encapsulating IO-dispatched CRUD and default Anycubic Kobra 2 Neo seeding (`origin_x=50`, `usable_min_x=0`, `pen_offset_x=+50`, `pen_offset_z=-10`, speeds `2100/5400/600`).
- `domain/gcode/`: `CoordinateTransforms` (exact Kotlin port of desktop `pen_world = nozzle_world + offset`, portrait/landscape transforms, and semantic `eliminateSecondaryStrokes`).
- `domain/engine/`: `HandwritingEngine` interface and `SynthesisRequest`/`SynthesizedPage` contracts.
- `ui/`: Deep charcoal Material 3 dark theme (`#141416`), `MainViewModel` (`StateFlow`), and 11 Compose navigation routes.

## Export Architecture (Planned for Phase 4)
- **Vector PDF Export:** Android `PdfDocument` rendering vector `Path` strokes directly onto white physical-dimension pages (mm → 72 pt/in), independent of dark theme, saved via Storage Access Framework (`ACTION_CREATE_DOCUMENT`).
- **G-Code Export:** Native Kotlin port of `GCodeGenerator` + `GCodeValidator` preserving `word_id` continuous pen contact, secondary stroke elimination, homing safety, and writable-margin Check 4 validation.

## Recommended Phase 2 Sequence
1. Port `HandwritingSynthesizer` parametric glyphs + word-level `word_id` chunking into Kotlin (`domain/engine/`).
2. Add desktop-generated golden JSON stroke fixtures and parity unit tests.
3. Implement SAF Document Import (TXT / PDF text extraction) and Text Editor with `Ctrl+Shift+F` equivalent search bar.
4. Implement Room schema migrations & instrumented Room tests on emulator/device.
