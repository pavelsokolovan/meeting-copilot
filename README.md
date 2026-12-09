# Meeting Copilot

Meeting Copilot is a Windows desktop assistant for live meetings. This M0
increment provides a runnable Python application skeleton only; audio
capture, transcription, question detection, LLM integration, and a desktop
overlay are not implemented yet.

## Requirements

- Windows 10 x64
- Python 3.11 or later
- PowerShell

## Setup from PowerShell

From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

Use Python 3.11 or newer. The project currently supports the installed Python
3.14 environment without any additional Python installation.

## Run

```powershell
python -m copilot
```

M0 loads `config.toml`, validates it, initializes application logging and a
local rotating log file, creates the core foundation, and prints a startup
banner. It then exits cleanly. It does not start a background loop, open a
window, access a network, or require audio devices or API credentials.

## M1 audio

M1 adds device listing, WASAPI loopback capture, canonical WAV recording,
and WAV replay. Audio dependencies are optional and normal M0 startup does
not load or initialize them.

Install from PowerShell on Windows:

```powershell
python -m pip install -e ".[dev,audio]"
```

List loopback devices:

```powershell
python tools/list_devices.py
```

Record the configured default or exact-named loopback output:

```powershell
python tools/record_loopback.py --seconds 15 --output .\recordings\sample.wav
```

Existing files are protected. Use `--overwrite` only when replacement is
explicitly intended.

Replay a canonical or supported PCM WAV through the audio-source contract:

```powershell
python tools/replay.py .\recordings\sample.wav
python tools/replay.py .\recordings\sample.wav --fast
```

Replay defaults to real-time pacing. Recording output is mono, 16 kHz,
16-bit uncompressed PCM. Capturing meeting audio may require participant
consent and must comply with local law, meeting-platform rules, and
organizational policy.

The replay CLI validates frame flow and reports progress; it does not play
audio through the speakers. Listen to the recording in a media player to
verify audible playback.

## Configuration

The default configuration file is `config.toml` in the directory where the
command is run. An explicit path can be supplied to `load_config(path)` for
tools and tests. Missing files raise a clear configuration error.

Unknown configuration keys are rejected. Expected enum values and field names
appear in validation messages. Keep API keys and other secrets in `.env` or
the future Credential Manager integration; never put secrets in
`config.toml`. The `.env.example` file contains placeholders only.

## Logging

Application logs are written to the console and to a rotating file at
`%LOCALAPPDATA%\MeetingCopilot\logs\meeting-copilot.log`. The file rotates at
5 MB and retains three previous files. Transcript text, audio content, secret
values, `.env` contents, and API keys are not logged.

## Test

```powershell
python -m pytest
```
