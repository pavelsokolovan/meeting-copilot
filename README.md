# Meeting Copilot

Meeting Copilot is a Windows 10 desktop assistant for permitted live meetings.
It captures meeting audio with consent, transcribes the remote side, detects
questions, and shows concise Claude answers in an always-on-top overlay.

## Consent and privacy

Capture and transcription are participant-sensitive. Obtain all required consent
and follow meeting-platform rules and local law. The app can send cloud audio to
Deepgram and answers/context to Anthropic. Push-to-talk microphone clips are
also sent to Deepgram when that backend is active. Transcript text is never written to
session logs unless **Save transcript log** is enabled. Session notes and document
contents are never written to session log files.

## Portable Windows release

The Windows x64 release ZIP runs on Windows 10 22H2 and Windows 11 without
Python or a terminal. The portable download is about 84 MB and unpacks to about
200 MB:

1. Unzip the folder and double-click `MeetingCopilot.exe`.
2. Enter the Anthropic API key once. A Deepgram key is optional. Keys are saved
   in Windows Credential Manager.
3. Allow the one-time Whisper model download if you want local transcription.
   The model is saved under `%LOCALAPPDATA%\MeetingCopilot\models` and is not
   included in the ZIP.
   If you cancel or the download fails, Deepgram remains available when
   configured; the app offers the download again next time.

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

Run `MeetingCopilot.exe --selftest` to check bundled resources and runtime
dependencies. Results are written to `%LOCALAPPDATA%\MeetingCopilot\logs\selftest.log`.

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

[performance]
process_priority = "below_normal"
```

## Logs and data

Packaged session logs are stored under
`%APPDATA%\MeetingCopilot\sessions\YYYYMMDD-HHMMSS.jsonl`. Source runs store
them under `sessions\` in the repository.
Use **Open logs folder** from the overlay menu or export a log:

```powershell
python tools/export_session.py "C:\path\to\session.jsonl"
```

Text is excluded by default. Timings and operational status are always recorded.
The app retains the most recent configured number of session logs.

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

## Build the Windows release

Build on Windows x64 with tested Python 3.11 or 3.14 and internet access. The
script prefers the Python 3.14 launcher when both tested runtimes are installed
and falls back to Python 3.11:

```powershell
.\packaging\build.ps1
```

To select a specific executable, pass `-PythonExecutable`, for example:

```powershell
.\packaging\build.ps1 -PythonExecutable "C:\Program Files\Python314\python.exe"
```

The script creates an isolated build environment, runs the test suite, builds
the one-folder windowed application, runs its self-test, checks the bundle for
personal data, enforces the unpacked and ZIP size limits, and writes a ZIP plus
SHA-256 file under `dist\`.
