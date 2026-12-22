# M14: Save the transcript to a text file

## Goal
Optionally write everything heard from the other side, and the user's own mic turns, to a readable `.txt` file. Off by default. No Claude calls needed.

Mocks: `M14-M15-mocks.html`, screens 1–4.

## Behaviour
- **Settings › Transcript:** `Save transcripts by default` (off), `Folder` (default `Documents\Meeting Copilot\Transcripts`), `Browse…`.
- **Start screen:** `Save transcript to file` checkbox, preset from Settings, plus the folder and `Change…`. Both apply to this session only.
- **During a session:** a chip in the `Heard` header.
  - Off: `Save`. Click turns saving on.
  - On: `Saving ▾` with `Open file`, `Open folder`, `Stop saving`.
  - Failed: `Not saved ▾` with `Retry`, `Choose folder…`.
- Turning saving on mid-session writes all earlier lines of this session first.
- Stop then Start creates a new session and a new file. Pause adds no lines. `Clear` clears the screen and Claude context but not the transcript.
- Stopping and resuming saving in one session reuses the file and rewrites it in full, so there are no gaps or duplicates.

## File
- Name: `YYYY-MM-DD_HH-MM-SS_transcript.txt`, UTF-8 with BOM, CRLF. Never overwrite another session's file (add `_2`, `_3`).
- Created on the first line, so a silent session leaves no empty file.

```
[14:03:12] Them: Can you tell us about the pricing?
[14:03:20] Me: Sure, we have two plans.
```

The time is the local time the phrase started. Lines are in order of arrival, so a slow mic transcription can appear slightly late.

## Implementation
New `src/copilot/transcript.py`:
- `TranscriptRecorder` subscribes on the EventBus for one session.
  - `TranscriptFinal` → `Them`. Do not use `TurnCommitted` for this side: long turns are cut to `MAX_QUESTION_CHARS`.
  - `TurnCommitted` with `speaker == "ME"` → `Me`.
- Keeps every line in memory for the session (not limited by `retain_turns`).
- One writer thread does all file I/O: append and flush per line. The bus callback never blocks.
- `set_enabled(bool, folder)` handles the backfill.
- A write error publishes `ErrorEvent("transcript", …, True)`; lines stay in memory, and `Retry` rewrites the whole file. The session never stops because of it.

Config:

```toml
[transcript]
save_by_default = false
folder = ""   # empty = Documents\Meeting Copilot\Transcripts
```

Resolve Documents through `QStandardPaths` (it may be redirected to OneDrive). This setting is independent of `allow_transcript_logging` and `keep_sessions`; transcript files are never auto-deleted.

Also correct the README text that implies the session log holds the full transcript.

## Tests
- Both speakers, correct format, Cyrillic and Polish characters.
- Backfill; off then on gives no duplicates.
- A turn longer than 1000 characters is written whole.
- Unwritable folder: error state, session continues, Retry writes everything.
- Disabled: no file or folder is created.

## Done when
A real call with saving on produces a file with every line shown on screen.

## Out of scope
Speaker names or diarization, summaries, other formats.
