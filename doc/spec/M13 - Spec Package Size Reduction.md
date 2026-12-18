# M13 Spec: Package Size Reduction

Meeting Copilot · Draft · 17 December 2026

## Goal

Make the Windows package much smaller without losing any feature.

| Measure | Now | Target | Hard limit |
| --- | --- | --- | --- |
| Unpacked folder | 370 MB | about 200 MB | 230 MB |
| ZIP | 150 MB | about 90 MB | 110 MB |

The targets are estimates from Windows wheel sizes, not from a real build. Adjust them after the first measured build.

## Scope

In scope: the PyInstaller spec, a runtime hook, the self-test, the build script and the README.

Out of scope: UPX, a one-file exe, an installer, replacing Qt or faster-whisper, and changes to app behaviour. The Whisper model stays outside the package.

## Step 1: commit the spec file and record a baseline

`.gitignore` contains `*.spec`, so `packaging/meeting_copilot.spec` is not in the repository. Add this line after `*.spec` and commit the file:

```
!packaging/*.spec
```

Build once without other changes. Record the unpacked size, the ZIP size and the 20 largest files:

```powershell
Get-ChildItem dist\MeetingCopilot -Recurse -File | Sort-Object Length -Desc |
  Select-Object -First 20 @{n="MB";e={[math]::Round($_.Length/1MB,1)}}, FullName
```

`build.ps1` deletes its temporary build folder, so run this on the unzipped release.

## Step 2: remove unused packages

| Package | Saves (unpacked) | Why it is safe to remove |
| --- | --- | --- |
| `av` | about 83 MB | Only decodes audio files. The app passes numpy arrays to Whisper |
| `onnxruntime` | about 51 MB | Only used by Silero VAD. All calls use `vad_filter=False` |
| `hf_xet` | about 11 MB | Optional download accelerator. Plain HTTPS download still works |

`faster_whisper` imports `av` at startup. Add `packaging/rthook_no_av.py`, which provides an empty module:

```python
import sys
import types

sys.modules["av"] = types.ModuleType("av")
```

In `meeting_copilot.spec`, keep the existing arguments and add:

```python
runtime_hooks=["rthook_no_av.py"],
excludes=[
    "pytest", "tkinter", "av", "onnxruntime", "hf_xet",
    "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtPdf",
],
```

Merge these with any excludes already in the file.

## Step 3: remove unused Qt files

Add this after `Analysis(...)` and before `PYZ(...)`:

```python
DROP = ("opengl32sw.dll", "qt6quick", "qt6qml", "qt6pdf", "/translations/")

def keep(entry):
    name = entry[0].replace("\\", "/").lower()
    return not any(part in name for part in DROP)

a.binaries = [e for e in a.binaries if keep(e)]
a.datas = [e for e in a.datas if keep(e)]
```

`opengl32sw.dll` is the software graphics fallback. If the window is blank in a virtual machine or over remote desktop, remove it from `DROP`.

## Step 4: extend the self-test

Add this check to `src/copilot/selftest.py`:

```python
def check_slim_bundle() -> str:
    import importlib.util
    import sys

    import numpy as np
    from faster_whisper.feature_extractor import FeatureExtractor

    FeatureExtractor()(np.zeros(16000, dtype=np.float32))
    if getattr(sys, "frozen", False):
        if getattr(sys.modules.get("av"), "__file__", None):
            raise RuntimeError("The real av package was bundled")
        if importlib.util.find_spec("onnxruntime") is not None:
            raise RuntimeError("onnxruntime was bundled")
    return "Whisper features work without the removed packages"
```

Register it next to the other checks:

```python
check("slim bundle", check_slim_bundle)
```

## Step 5: guard the size in build.ps1

Add this after the self-test and before `Compress-Archive`:

```powershell
$SizeMB = [math]::Round((Get-ChildItem -LiteralPath $AppFolder -Recurse -File |
    Measure-Object Length -Sum).Sum / 1MB, 1)
Write-Host "Unpacked size: $SizeMB MB"
if ($SizeMB -gt 230) { throw "The package is too large: $SizeMB MB (limit 230 MB)." }
```

## Step 6: update the README

State the new download and unpacked sizes. Note that local transcription accepts live audio only inside the packaged app, because audio file decoding is removed.

## Testing

Run these on the packaged app, on Windows 10 and Windows 11:

1. `build.ps1` finishes: unit tests, self-test and size limit all pass.
2. First start with an empty `%LOCALAPPDATA%\MeetingCopilot` downloads the model and shows progress.
3. Local transcription works on a live call, with a fixed language and with auto-detect.
4. Deepgram transcription and Claude answers work.
5. Overlay, tray, hotkeys, dialogs and icons look as before.
6. The window draws correctly over remote desktop.
7. The logs contain no import or missing DLL errors.

## Acceptance

- All tests above pass.
- The unpacked folder is at most 230 MB and the ZIP at most 110 MB.
- `meeting_copilot.spec` is committed, and a fresh clone can build the release.

## Risks

| Risk | Mitigation |
| --- | --- |
| A future `faster-whisper` version uses `av` or `onnxruntime` in the live path | Re-run local transcription tests after every upgrade |
| Someone turns on `vad_filter` | It fails without `onnxruntime`. Keep it off, or bundle the package again |
| Model download is slower without `hf_xet` | Measure once. Restore it if the difference matters |
| A removed Qt file is needed on some PC | Remove that entry from `DROP` and rebuild |
