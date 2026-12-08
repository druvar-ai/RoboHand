# Build Windows distributable executable for HandWrite Studio using PyInstaller
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not (Test-Path ".venv\Scripts\pyinstaller.exe")) {
    Write-Error "Virtual environment or PyInstaller not found. Run dependency installation first."
}

Get-Process -Name "HandWriteStudio" -ErrorAction SilentlyContinue | Stop-Process -Force

$StageDir = Join-Path $Root "build\dist_stage"
if (Test-Path $StageDir) {
    Remove-Item -Path $StageDir -Recurse -Force -ErrorAction SilentlyContinue
}

.\.venv\Scripts\pyinstaller.exe --noconfirm --clean --distpath $StageDir "scripts\handwrite_studio.spec"
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$TargetDir = Join-Path $Root "dist\HandWriteStudio"
New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
Copy-Item -Path (Join-Path $StageDir "HandWriteStudio\*") -Destination $TargetDir -Recurse -Force

Write-Host "Build complete. Executable folder: $TargetDir\HandWriteStudio.exe"
