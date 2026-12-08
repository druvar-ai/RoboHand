# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec file for packaging HandWrite Studio on Windows."""

from pathlib import Path

block_cipher = None
project_root = Path(SPECPATH).resolve().parent

datas = [
    (str(project_root / "profiles"), "profiles"),
    (str(project_root / "ml" / "checkpoints"), "ml/checkpoints"),
    (str(project_root / "docs"), "docs"),
]

hiddenimports = [
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "sqlalchemy.dialects.sqlite",
    "skimage.morphology",
    "shapely.geometry",
    "pymupdf",
    "docx",
    "pytesseract",
]

a = Analysis(
    [str(project_root / "app" / "main.py")],
    pathex=[str(project_root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="HandWriteStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="HandWriteStudio",
)
