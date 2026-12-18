from pathlib import Path
import sys

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)


PACKAGING = Path(SPECPATH)
ROOT = PACKAGING.parent
SOURCE = ROOT / "src"

datas = [
    (str(ROOT / "config.toml"), "."),
    (str(ROOT / "prompts"), "prompts"),
]
datas += collect_data_files("faster_whisper")

binaries = collect_dynamic_libs("ctranslate2")
for runtime_name in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll"):
    runtime_path = Path(sys.base_prefix) / runtime_name
    if runtime_path.is_file():
        binaries.append((str(runtime_path), "."))
audio_datas, audio_binaries, audio_hiddenimports = collect_all("pyaudiowpatch")
datas += audio_datas
binaries += audio_binaries

hiddenimports = [
    "keyring.backends.Windows",
    "pyaudiowpatch",
    "webrtcvad",
]
hiddenimports += collect_submodules("anthropic")
hiddenimports += audio_hiddenimports

a = Analysis(
    [str(PACKAGING / "launcher.py")],
    pathex=[str(SOURCE)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(PACKAGING / "rthook_no_av.py")],
    excludes=[
        "pytest",
        "tkinter",
        "av",
        "onnxruntime",
        "hf_xet",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtPdf",
    ],
    noarchive=False,
)

DROP = ("opengl32sw.dll", "qt6quick", "qt6qml", "qt6pdf", "/translations/")


def keep(entry):
    name = entry[0].replace("\\", "/").lower()
    return not any(part in name for part in DROP)


a.binaries = [entry for entry in a.binaries if keep(entry)]
a.datas = [entry for entry in a.datas if keep(entry)]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="meeting-copilot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(PACKAGING / "app.ico"),
    version=str(PACKAGING / "version_info.txt"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="MeetingCopilot",
)
