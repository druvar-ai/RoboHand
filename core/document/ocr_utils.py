"""OCR discovery and execution utilities (Tesseract + Windows native WinRT OCR fallback)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytesseract

_WINDOWS_OCR_CHECKED: bool | None = None
_WINDOWS_OCR_CACHE: dict[str, list[tuple[str, tuple[float, float, float, float], float]]] = {}

_WINRT_OCR_SCRIPT = r"""
param([string]$ImgPath)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime] | Out-Null
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
Function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { Write-Output '[]'; exit 0 }
$res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
$out = @()
foreach ($line in $res.Lines) {
    $words = @()
    foreach ($w in $line.Words) {
        $r = $w.BoundingRect
        $words += @{ t = $w.Text; x = [double]$r.X; y = [double]$r.Y; w = [double]$r.Width; h = [double]$r.Height }
    }
    $out += @{ text = $line.Text; words = $words }
}
$out | ConvertTo-Json -Compress -Depth 4
"""


def configure_tesseract(tesseract_cmd: str | None = None) -> str | None:
    """Detect and configure Tesseract OCR executable path if available."""
    if tesseract_cmd:
        candidate = Path(tesseract_cmd)
        if candidate.exists() and candidate.is_file():
            pytesseract.pytesseract.tesseract_cmd = str(candidate)
            return str(candidate)

    found = shutil.which("tesseract")
    if found:
        pytesseract.pytesseract.tesseract_cmd = found
        return found

    for standard in (
        Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
        Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
    ):
        if standard.exists():
            pytesseract.pytesseract.tesseract_cmd = str(standard)
            return str(standard)
    return None


def is_tesseract_available(tesseract_cmd: str | None = None) -> bool:
    """Return True if a working Tesseract executable is accessible."""
    resolved = configure_tesseract(tesseract_cmd)
    if not resolved:
        return False
    try:
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def is_windows_ocr_available() -> bool:
    """Return True if built-in offline Windows.Media.Ocr is available."""
    global _WINDOWS_OCR_CHECKED
    if _WINDOWS_OCR_CHECKED is not None:
        return _WINDOWS_OCR_CHECKED
    if os.name != "nt":
        _WINDOWS_OCR_CHECKED = False
        return False
    try:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
                "$e=[Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]::TryCreateFromUserProfileLanguages(); "
                "if ($null -ne $e) { 'OK' }",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=creation_flags,
        )
        _WINDOWS_OCR_CHECKED = proc.returncode == 0 and "OK" in proc.stdout
    except Exception:
        _WINDOWS_OCR_CHECKED = False
    return _WINDOWS_OCR_CHECKED


def is_any_ocr_available(tesseract_cmd: str | None = None) -> bool:
    """Return True if either Tesseract or built-in Windows WinRT OCR is available."""
    return is_tesseract_available(tesseract_cmd) or is_windows_ocr_available()


def _join_winrt_words(words: list[dict[str, Any]]) -> str:
    """Join words on an OCR line, collapsing sub-character WinRT splits (e.g. 'I' + 'pv4' -> 'IPv4')."""
    if not words:
        return ""
    ordered = sorted(words, key=lambda item: float(item.get("x", 0.0)))
    parts: list[str] = [str(ordered[0].get("t", ""))]
    prev_x1 = float(ordered[0].get("x", 0.0)) + float(ordered[0].get("w", 0.0))
    for w_item in ordered[1:]:
        wx = float(w_item.get("x", 0.0))
        wh = max(8.0, float(w_item.get("h", 16.0)))
        ww = float(w_item.get("w", 0.0))
        gap = wx - prev_x1
        txt = str(w_item.get("t", ""))
        prev_txt = parts[-1]
        # Tiny gap caused by tight kerning (such as 'I' + 'pv4' -> 'IPv4', without space)
        if gap <= wh * 0.24 and len(prev_txt) <= 2 and prev_txt.isalpha() and txt[:1].isalnum():
            if prev_txt == "I" and txt.startswith("pv"):
                txt = "P" + txt[1:]
            parts[-1] = prev_txt + txt
        else:
            parts.append(" " + txt)
        prev_x1 = max(prev_x1, wx + ww)
    return " ".join("".join(parts).split())


def run_windows_ocr_with_boxes(
    bgr: np.ndarray,
    *,
    upscale: float = 2.0,
) -> list[tuple[str, tuple[float, float, float, float], float]]:
    """Run offline Windows WinRT OCR on a BGR image, returning [(text, (x0, y0, x1, y1), confidence)]."""
    if bgr is None or bgr.size == 0 or not is_windows_ocr_available():
        return []

    ok_raw, raw_buf = cv2.imencode(".png", bgr)
    if not ok_raw:
        return []
    key = f"{upscale:.2f}:{hashlib.sha256(raw_buf.tobytes()).hexdigest()}"
    if key in _WINDOWS_OCR_CACHE:
        return list(_WINDOWS_OCR_CACHE[key])

    scale = max(1.0, float(upscale))
    img_in = bgr if scale <= 1.05 else cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    ok_enc, enc_buf = cv2.imencode(".png", img_in)
    if not ok_enc:
        return []

    tmp_img: Path | None = None
    tmp_ps1: Path | None = None
    results: list[tuple[str, tuple[float, float, float, float], float]] = []
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tf.write(enc_buf.tobytes())
            tmp_img = Path(tf.name)
        with tempfile.NamedTemporaryFile(suffix=".ps1", delete=False, mode="w", encoding="utf-8") as sf:
            sf.write(_WINRT_OCR_SCRIPT)
            tmp_ps1 = Path(sf.name)

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(tmp_ps1), "-ImgPath", str(tmp_img)],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=creation_flags,
        )
        stdout = (proc.stdout or "").strip()
        if proc.returncode == 0 and stdout:
            parsed = json.loads(stdout)
            if isinstance(parsed, dict):
                parsed = [parsed]
            if isinstance(parsed, list):
                for line_obj in parsed:
                    words = line_obj.get("words") or []
                    text = _join_winrt_words(words) if words else str(line_obj.get("text", "")).strip()
                    if not text:
                        continue
                    if words:
                        xs0 = [float(w["x"]) / scale for w in words]
                        ys0 = [float(w["y"]) / scale for w in words]
                        xs1 = [(float(w["x"]) + float(w["w"])) / scale for w in words]
                        ys1 = [(float(w["y"]) + float(w["h"])) / scale for w in words]
                        box = (min(xs0), min(ys0), max(xs1), max(ys1))
                    else:
                        box = (0.0, 0.0, float(bgr.shape[1]), float(bgr.shape[0]))
                    results.append((text, box, 0.88))
    except Exception:
        results = []
    finally:
        for p in (tmp_img, tmp_ps1):
            if p is not None and p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass

    if len(_WINDOWS_OCR_CACHE) >= 64:
        _WINDOWS_OCR_CACHE.clear()
    _WINDOWS_OCR_CACHE[key] = list(results)
    return results
