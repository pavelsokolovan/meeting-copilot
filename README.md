# Meeting Copilot

Meeting Copilot is a Windows 10 desktop assistant for permitted live meetings.
It captures meeting audio with consent, transcribes the remote side, detects
questions, and shows concise Claude answers in an always-on-top overlay.

## Consent and privacy

Capture and transcription are participant-sensitive. Obtain all required consent
and follow meeting-platform rules and local law. The app can send cloud audio to
Deepgram and answers/context to Anthropic. Transcript text is never written to
session logs unless **Save transcript log** is enabled. Session notes and document
contents are never written to session log files.

## Requirements

- Windows 10 x64
- Python 3.11 or later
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
3. Hover a transcript line and click Ask, or use the manual Ask controls.
4. Use Shorter, Longer, Regenerate, Copy or Stop as needed.
5. Stop listening when the call ends.

Default hotkeys are documented in Settings and in the keyboard-shortcuts menu.

## Settings and configuration

Settings apply either immediately or on the next Start/restart; the dialog states
when a restart is required. `config.toml` controls audio, STT, detection, LLM,
UI, privacy and process priority.

```toml
[privacy]
allow_transcript_logging = false
keep_sessions = 30

[performance]
process_priority = "below_normal"
```

## Logs and data

Session logs are stored under
`%LOCALAPPDATA%\MeetingCopilot\sessions\YYYYMMDD-HHMMSS.jsonl`.
Use **Open logs folder** from the overlay menu or export a log:

```powershell
python tools/export_session.py "C:\path\to\session.jsonl"
```

Text is excluded by default. Timings and operational status are always recorded.
The app retains the most recent configured number of session logs.

## Troubleshooting

- **No sound:** run `python tools/list_devices.py`, select the exact loopback
  output, and confirm Windows audio is playing to that device.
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
