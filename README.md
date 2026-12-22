# Meeting Copilot

Meeting Copilot is a Windows 10 desktop assistant for permitted live meetings.
It captures meeting audio with consent, transcribes the remote side, detects
questions, and shows concise Claude answers in an always-on-top overlay.

## Consent and privacy

Capture and transcription are participant-sensitive. Obtain all required consent
and follow meeting-platform rules and local law. The app can send cloud audio to
Deepgram and answers/context to Anthropic. Push-to-talk microphone clips are
also sent to Deepgram when that backend is active. The diagnostic session log
can include selected transcript events when **Save transcript text** is enabled,
but it is not a complete conversation archive. Use **Save transcript to file**
for the complete, readable transcript. Session notes and document contents are
never written to session log files.

## Portable Windows release

The Windows x64 release ZIP runs on Windows 10 22H2 and Windows 11 without
Python or a terminal. The portable download is about 84 MB and unpacks to about
200 MB:

1. Unzip the folder and double-click `meeting-copilot.exe`.
2. Enter the Anthropic API key once. A Deepgram key is optional. Keys are saved
   in Windows Credential Manager.
3. Allow the one-time Whisper model download if you want local transcription.
   The model is saved under `%LOCALAPPDATA%\MeetingCopilot\models` and is not
   included in the ZIP.
   If you cancel or the download fails, Deepgram remains available when
   configured; the app offers the download again next time.
4. Obtain participant consent. Audio may be sent to Deepgram and meeting text
   to Anthropic.
5. Optionally verify the ZIP with the matching `.sha256` file from the Release.

The default `small` model uses a fixed Hugging Face revision. If another model
is configured, its revision is resolved once at download time and recorded
alongside the downloaded model.

Local transcription in the packaged app accepts live meeting audio. Audio-file
decoding is not included in the release bundle; source tools that benchmark or
transcribe saved audio require the full `av` dependency from `stt-local`.

The ZIP is unsigned. If SmartScreen warns, choose **More info → Run anyway**
only when you trust the release source. Windows Smart App Control may block
unsigned applications without offering an override. The portable app stores
configuration, prompts and session data under `%APPDATA%\MeetingCopilot`, and
logs and the model under `%LOCALAPPDATA%\MeetingCopilot`; replacing the app
folder therefore preserves user data. Do not remove those data folders when
updating.

Run `meeting-copilot.exe --selftest` to check bundled resources and runtime
dependencies. Results are written to `%LOCALAPPDATA%\MeetingCopilot\logs\selftest.log`.
Run `meeting-copilot.exe --version` to print the exact build version.

## Run from source

- Windows 10 x64
- Python 3.11 or 3.14 (x64)
- PowerShell

## Install

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev,audio,stt-local,stt-cloud,llm,ui]"
```

## API keys and first run

Add keys in Settings or use environment variables:

```powershell
$env:DEEPGRAM_API_KEY="..."
$env:ANTHROPIC_API_KEY="..."
python -m copilot --overlay
```

## During a call

1. Start listening.
2. Use Pause to stop forwarding audio temporarily.
3. Hold the microphone button, speak your reply, and release it to add a
   **You** line. The microphone is open only while held, plus a short 300 ms tail.
4. Hover one of the other participant's transcript lines and click Ask, or use
   the manual Ask controls. Ask-last actions can use either participant or
   your own spoken lines, and include the surrounding conversation as context.
5. Use Shorter, Longer, Regenerate, Copy or Stop as needed.
6. Stop listening when the call ends.

The **My microphone** selector defaults to **Hold to talk**. **Always on**
captures phrases automatically with a headset, and the footer microphone
toggles mute. Pausing releases the microphone; resuming restores its previous
state. The footer arrow switches modes for the current session. The first use
shows a headset/privacy warning because echo cancellation is not provided.

Default hotkeys are documented in Settings and in the keyboard-shortcuts menu.

## Settings and configuration

Settings apply either immediately or on the next Start/restart; the dialog states
when a restart is required. `config.toml` controls audio, STT, detection, LLM,
UI, privacy and process priority.

Select the Windows WASAPI microphone with `audio.input_device`; leave it as
`"default"` to use the Windows default input. Push-to-talk limits and the tail
are configured under `[voice]`. Clips remain in memory and are not saved as
audio files.

Spoken language is detected per utterance by default, supporting Polish,
English, Russian, and Ukrainian in the same session. Disable
**Auto-detect spoken language** in Settings to use a fixed language; when
auto-detection is enabled, the selected language remains the fallback for
uncertain or unsupported detections.

```toml
[privacy]
allow_transcript_logging = false
keep_sessions = 30

[transcript]
save_by_default = false
folder = "" # Defaults to Documents\Meeting Copilot\Transcripts

[performance]
process_priority = "below_normal"
```

Transcript files are UTF-8 text with both remote and microphone turns, and are
independent of session-log logging and retention. Files are created only when
the first line is available, are never auto-deleted, and can be enabled from
the Start screen or the **Heard** header during a call.

## Logs and data

Packaged session logs are stored under
`%APPDATA%\MeetingCopilot\sessions\YYYYMMDD-HHMMSS.jsonl`. Source runs store
them under `sessions\` in the repository.
Use **Open logs folder** from the overlay menu or export a log:

```powershell
python tools/export_session.py "C:\path\to\session.jsonl"
```

Diagnostic session logs exclude text by default. Timings and operational status
are always recorded. The app retains the most recent configured number of
session logs; separately saved transcript files are not part of that retention.

## Troubleshooting

- **No sound:** run `python tools/list_devices.py`, select the exact loopback
  output, and confirm Windows audio is playing to that device.
- **No microphone sound:** hold the footer microphone while speaking and check
  Windows **Privacy & security → Microphone** permissions. You can inspect the
  selected input with `python tools/record_mic.py`.
- **Echo/feedback:** with speakers, the microphone can also capture the remote
  participant. A headset or headphones is recommended.
- **Device change:** loopback capture automatically retries reconnection and
  reopens the configured default or named device.
- **Cloud fallback:** set `stt.backend = "local"` for offline operation or leave
  `auto` to fall back to local Whisper after Deepgram exhausts reconnect retries.
  Download the configured Whisper model before going offline with
  `python tools/download_model.py --model small`. In `auto` mode the app probes
  Deepgram every 30 seconds while Whisper continues transcribing, switching back
  only after a successful connection and if the usage budget permits. Manually
  selecting local STT disables automatic cloud recovery for that session.
- **Slow answers:** review latency reports and stage timings.
- **Hotkey conflict:** disable or change the conflicting combination in Settings.
- **Listening startup hangs:** use **Cancel start** in the footer or
  **Restart listening** in the main menu. Startup is cancelled after the
  bounded timeout and logged as a recoverable error.

## Developer tools and tests

```powershell
python -m pytest -q
python tools/detect_questions.py --sentences .\local\detect\en.txt --language en
python tools/latency_report.py "C:\path\to\*.metrics.jsonl"
python tools/bench_whisper.py --models base,small --wav .\local\stt-samples\en.wav --language en --threads 2,4
python tools/soak.py --pid <pid> --seconds 3600 --output soak.csv
```

Manual test checklists and soak-run evidence belong in `doc/testing.md`.

## Build and verify the Windows package

Build on Windows x64 with Python 3.11 or 3.14 and the application/build
dependencies installed. Pass the complete version to stamp:

```powershell
.\packaging\build.ps1 -Version 0.1.1-rc1
```

To select a specific executable:

```powershell
.\packaging\build.ps1 `
  -Version 0.1.1-rc1 `
  -PythonExecutable "C:\Program Files\Python314\python.exe"
```

The underlying, non-interactive contract is:

```powershell
python tools\build.py --version 0.1.1-rc1
```

It writes the portable one-folder package to `dist\meeting-copilot`.

## GitHub Actions releases

The `Build package` workflow scans the full repository history and working
tree, tests, builds, verifies the extracted ZIP, and uploads a 14-day artifact.
Manual runs never publish a Release.

To produce a permanent Release:

```powershell
git checkout main
git pull
git tag v0.1.1
git push origin v0.1.1
```

Tags ending in a suffix such as `v0.1.1-rc1` are marked as pre-releases. A
release tag must point to a commit on `main`. To create a working artifact from
the GitHub UI, use **Actions → Build package → Run workflow**. Manual versions
use `<next patch>-dev.<commit count>+<short sha>`.

Install the local pre-commit scanner once:

```powershell
git config core.hooksPath .githooks
```

The hook requires `gitleaks` on `PATH`.
