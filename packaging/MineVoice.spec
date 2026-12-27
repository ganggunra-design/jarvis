# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir build specification for MineVoice Windows x64."""

from __future__ import annotations

import os
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files

SPEC_DIR = Path(SPECPATH).resolve()
ROOT_DIR = SPEC_DIR.parent
SRC_DIR = ROOT_DIR / "src"

datas = [
    (str(ROOT_DIR / "assets" / "fonts"), "assets/fonts"),
    (str(ROOT_DIR / "assets" / "icon.ico"), "assets"),
    (str(ROOT_DIR / "assets" / "logo.png"), "assets"),
    (str(SRC_DIR / "minevoice" / "agent" / "vocabulary.yaml"), "minevoice/agent"),
]
voices_dir = ROOT_DIR / "assets" / "voices"
if voices_dir.exists() and any(voices_dir.glob("*.onnx")):
    datas.append((str(voices_dir), "assets/voices"))

binaries = []
hiddenimports = [
    "keyring.backends.Windows",
    "win32api",
    "win32con",
    "win32gui",
    "pycaw",
    "comtypes",
    "uiautomation",
]

for pkg in (
    "ctranslate2",
    "onnxruntime",
    "faster_whisper",
    "webrtcvad",
    "sounddevice",
    "av",
    "certifi",
    "keyring",
    "google.genai",
    "websockets",
):
    try:
        d, b, h = collect_all(pkg)
        datas.extend(d)
        binaries.extend(b)
        hiddenimports.extend(h)
    except Exception:
        pass

for optional_pkg in ("piper", "piper_tts", "openwakeword"):
    try:
        d, b, h = collect_all(optional_pkg)
        datas.extend(d)
        binaries.extend(b)
        hiddenimports.extend(h)
    except Exception:
        pass

try:
    datas.extend(collect_data_files("trafilatura"))
except Exception:
    pass

excludes = [
    "torch",
    "torchaudio",
    "torchvision",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtQuick",
    "PySide6.QtQml",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "tkinter",
]

a = Analysis(
    [str(SRC_DIR / "minevoice" / "__main__.py")],
    pathex=[str(SRC_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MineVoice",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT_DIR / "assets" / "icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="MineVoice",
)
