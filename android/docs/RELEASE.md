# HandWrite Studio Android — Release & Installation Guide

- **Application ID:** `com.handwritestudio.app`
- **Version:** `1.0.0` (`versionCode = 1`)
- **Min SDK:** Android 8.0 (`API 26`) | **Target/Compile SDK:** `API 35`
- **Network / Cloud:** Strictly offline-first. **NO `INTERNET` permission.** `allowBackup="false"`.

## Build Artifacts (Reproducible via Gradle Wrapper)
```powershell
$env:JAVA_HOME = "<JDK 17 path>"
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
.\android\gradlew.bat -p android testDebugUnitTest assembleDebug assembleRelease bundleRelease lintDebug --no-daemon
```
- **Debug-signed APK:** `android/app/build/outputs/apk/debug/app-debug.apk`
- **Unsigned Release APK:** `android/app/build/outputs/apk/release/app-release-unsigned.apk`
- **Unsigned Release AAB:** `android/app/build/outputs/bundle/release/app-release.aab`

## Production Signing Procedure
Production signing keys are intentionally NOT committed to Git. To sign the release APK/AAB:
1. Generate or load your private upload keystore outside the repository.
2. Sign with `apksigner` (APK) or `jarsigner` / Android Studio *Generate Signed Bundle / APK* (AAB).
3. Verify signature with `apksigner verify --verbose <signed.apk>`.

## Installing Debug APK on a Device / Emulator
```powershell
adb install -r android/app/build/outputs/apk/debug/app-debug.apk
```

## Known Technical Limitations
- **Offline handwritten PDF OCR (TrOCR/PyTorch):** Not supported on-device; image-only PDFs are explicitly rejected with an actionable message.
- **Desktop PyTorch neural training/inference:** Not packaged on Android; personal profiles store local normalized vector glyph overrides and style parameters.
- **Physical printer calibration:** Seeded Anycubic Kobra 2 Neo values (`origin_x=50`, `pen_offset_x=+50`, `pen_offset_z=-10`, `F2100/F5400/F600`) are unverified reference geometry until confirmed physically on the user's printer.
