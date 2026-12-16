# M9 Spec: Windows 10/11 Packaging (EXE)

Meeting Copilot · Draft · 15 December 2026

## Goal

A user with a clean Windows 10 or 11 PC unzips a folder, double-clicks `MeetingCopilot.exe`, enters API keys once and runs a call. No Python, pip or terminal is needed. The ZIP includes all dependencies but no Whisper model. The app downloads the model once, on first start. After that, internet is needed only for the Deepgram and Claude APIs.

This spec is based on the implementation plan, not the current code, because the repository could not be accessed. Module names, paths and dependencies must be checked against the code in step 1.

## Scope

**In scope**

- PyInstaller build in **one-folder** mode, windowed (no console)
- Portable ZIP as the release artifact
- Writable user data outside the app folder
- All dependencies bundled; first run asks for API keys and downloads the Whisper model
- Self-test, version info, icon, build script

**Out of scope:** auto-update, Microsoft Store, Windows on ARM, 32-bit Windows, Electron UI (M10).

**Optional (M9b):** Inno Setup per-user installer. Code signing is not needed, because the app is for personal use.

## Decisions

| Topic | Decision | Reason |
| --- | --- | --- |
| Packager | PyInstaller 6.22.0, pinned | Matches the plan |
| Layout | One folder, not one file | Faster start, fewer antivirus alerts, easier to debug |
| UPX | Off | Can break DLLs and trigger antivirus |
| Build machine | Windows x64, Python 3.11, fresh venv | PyInstaller does not cross-compile |
| Whisper model | Not bundled; downloaded once on first start | Keeps the ZIP about 0.5 GB smaller |
| Secrets | Windows Credential Manager through `keyring` | `.env` must never ship |
| Targets | Windows 10 22H2 and Windows 11, x64 | One build serves both |

## Code changes

### Paths: new `copilot/paths.py`

All file access goes through this module. No relative paths based on the current directory.

| Function | From source | Frozen exe |
| --- | --- | --- |
| `resource_dir()` (read-only defaults) | repo root | `sys._MEIPASS` |
| `user_dir()` (config, prompts, sessions, usage counter) | repo root | `%APPDATA%\MeetingCopilot` |
| `log_dir()` | `./logs` | `%LOCALAPPDATA%\MeetingCopilot\logs` |
| `model_dir()` | Hugging Face default | `%LOCALAPPDATA%\MeetingCopilot\models` |

```python
FROZEN = getattr(sys, "frozen", False)
```

On first start, copy the default `config.toml` and `prompts/` to `user_dir()`. Never overwrite a file the user already has. New config keys must have defaults in code, so an old config still loads after an upgrade.

### Windowed mode safety

- `sys.stdout` and `sys.stderr` are `None` without a console. Redirect them to a log file before any other import, or `print` and download progress bars can crash the app.
- Set `sys.excepthook` and `threading.excepthook` to log the error and show a message box.
- Enable `faulthandler` into `crash.log` to capture native DLL crashes.
- Call `multiprocessing.freeze_support()` first in the entry point.
- Allow only one running instance (named mutex).

### First run

1. If keys are missing, open a setup dialog. Anthropic key is required, Deepgram key is optional. Store both with `keyring`.
2. If the model is not in `model_dir()`, download it with visible progress, Cancel and Retry.
3. If the download fails, the app still starts. Deepgram keeps working, the UI says local transcription is unavailable, and the next start tries again.
4. Show the existing start screen.

### Model download and bundled dependencies

- The model named in `config.toml` (default `small`) is downloaded at a pinned revision into `model_dir()`.
- Download into a temporary folder and rename it when complete, so a broken download is never used.
- Later starts load the model from that folder with `local_files_only=True`, without contacting Hugging Face.
- The bundle includes the Python runtime, all packages, native DLLs (including the Visual C++ runtime) and the `faster_whisper` asset files.
- The build PC needs internet to install the dependencies.

### Command line

`MeetingCopilot.exe --selftest` checks imports, bundled resources, audio device listing, the VAD, keyring access and Whisper loading (if the model is downloaded). It writes `selftest.log` to `log_dir()` and exits with 0 or 1.

## Build files

```
packaging/
  launcher.py            # calls copilot.__main__.main()
  meeting_copilot.spec
  version_info.txt
  app.ico
  build.ps1
requirements-build.txt   # pyinstaller==6.22.0 + pinned hooks-contrib
```

Starting point for `meeting_copilot.spec`:

```python
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

datas = [("../prompts", "prompts"), ("../config.toml", ".")]
datas += collect_data_files("faster_whisper")
binaries = collect_dynamic_libs("ctranslate2")

a = Analysis(
    ["launcher.py"],
    pathex=["../src"],
    datas=datas,
    binaries=binaries,
    hiddenimports=["keyring.backends.Windows"],
    excludes=["pytest", "tkinter"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="MeetingCopilot",
          console=False, upx=False, icon="app.ico", version="version_info.txt")
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="MeetingCopilot")
```

`build.ps1` does this and stops on the first failure:

1. Create a clean venv and install pinned requirements.
2. Run `pytest`.
3. Run PyInstaller with `--clean --noconfirm`.
4. Check that no `.env`, user config, session log or WAV file is in `dist/`.
5. Run the exe with `--selftest` and check the exit code.
6. Create `MeetingCopilot-<version>-win-x64.zip` and its SHA-256 file.

## Known risks

| Risk | What to do |
| --- | --- |
| Native crash from an old bundled `MSVCP140.dll` | Check the version in `_internal`; build with a current VC++ runtime |
| `ctranslate2` DLLs fail to load | Test local transcription in the frozen build early |
| `webrtcvad-wheels` metadata breaks the hook | Add a local hook in `packaging/hooks/` if the build fails |
| PortAudio loopback missing or failing | `--selftest` lists loopback devices |
| Global hotkeys ignored while an elevated window has focus | Document it; mouse controls still work |
| Antivirus false positive | One folder, no UPX; add a Defender exclusion for the app folder if needed |
| SmartScreen warning on an unsigned exe | README explains **More info → Run anyway** |
| Windows 11 Smart App Control blocks unsigned files | Applies only if it is on; there may be no per-app bypass |

## Implementation steps

1. Check the repo: entry point, every file path, every dependency, where keys and the model are loaded.
2. Add `paths.py` and move all file access to it. Tests cover source and frozen modes.
3. Add windowed mode safety, `--selftest` and the single instance check.
4. Create the spec file and get a first build. Use `console=True` while debugging.
5. Add first-run key setup and the one-time model download.
6. Add `build.ps1`, version info, icon and README section.
7. Test on clean machines.

Estimate for one developer: 1–2 days. The plan says 1 day, but DLL problems and clean-machine testing can take longer.

## Acceptance criteria

Test on clean Windows 10 and Windows 11 machines or VMs without Python. Use a real PC for audio capture.

- [ ] The ZIP unpacks and the exe starts, including from a path with spaces and Polish or Cyrillic characters
- [ ] No console window appears
- [ ] Keys entered once survive a restart
- [ ] A Zoom or Meet call produces transcript, detected question and answer
- [ ] Deepgram works; the model downloads on first start only; after that, local Whisper works offline
- [ ] With Deepgram, unplugging the network shows a clear error and no crash
- [ ] Output device change (headphones) is handled
- [ ] Hotkeys, tray, overlay and session notes work as when run from source
- [ ] Replacing the app folder with a new build keeps config, keys, sessions and model
- [ ] The ZIP contains no secrets or personal data
- [ ] A 30-minute call runs without a crash, with latency close to the run from source
- [ ] Quitting from the tray leaves no process running

The LLM needs internet, so offline mode gives a transcript only, without answers.

## Open questions

- Do you use any Whisper model besides `small`? Switching models triggers one more download.
