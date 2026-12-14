# M8 — Hardening (spec)

Prepared for Pavlo · 14 December 2026 · based on commit 40df95b

## 1. Goal and inspection basis

**Done when:** a 1-hour call runs without a crash or a silent stop, and latency targets are measured and met.

M0–M7c are in the repo. On Linux, the test suite gave 399 passed and 2 xfailed. Nothing was run on Windows or with real audio, so the findings below come from reading the code.

| # | Finding | Effect in a 1-hour call |
| --- | --- | --- |
| F1 | An inactive loopback stream raises `LoopbackError`, which ends the session | Unplugging headphones stops listening |
| F2 | A default output change is not detected | Possible silent capture of the wrong device |
| F3 | `STTManager._sync_usage` saves the usage ledger (with `fsync`) after nearly every 100 ms batch, on the core loop | About 10 disk writes per second; one failed save stops cloud STT |
| F4 | `DeepgramBackend` sender and receiver tasks are not supervised | An unexpected exception can leave a dead stream with no error |
| F5 | Sender and receiver can both report one failed socket, and `_reconnect` does not check whether it was already replaced | Double reconnect |
| F6 | `OverlayWindow._render` runs fully on every `AudioLevel` and partial, restyling and resetting row fonts | Avoidable CPU use during the call |
| F7 | No global exception hooks or native crash dump | A crash may leave no trace |
| F8 | Only the local backend measures speech-end latency in a usable way; the session passes no `latency_callback` | No end-to-end numbers |

## 2. Scope

**Included:** crash diagnostics, audio recovery, STT hardening, latency metrics, session log, CPU tuning, soak test, README.

**Excluded:** packaging (M9), WebSocket bridge (M10), microphone turns, per-app capture, new detection rules or prompts, automatic running notes.

## 3. Decisions to confirm

Implementation should use the recommendation unless you change it.

| ID | Question | Recommendation |
| --- | --- | --- |
| D1 | Log transcript and answer text? | Only if `privacy.allow_transcript_logging = true` (stays `false` by default). Timings are always logged, without text |
| D2 | How to detect a new default output device? | Reopen loopback after 30 s of no device audio. No new dependency; detection is delayed |
| D3 | Audio during a Deepgram to local switch | Accept the gap, log its length, show the banner |
| D4 | Process priority | `below_normal` for the whole app, configurable |
| D5 | Latency target for manual Ask (your default, since `auto_answer = false`) | Click to first text: p50 ≤ 1.5 s, p95 ≤ 2.5 s (proposed, unproven) |
| D6 | `merge_window_s = 1.5` for turns without `?` | Keep it, report these turns separately, then tune from data |

## 4. Error handling and recovery

### 4.1 Crash diagnostics (`diagnostics.py`, new)

- Install `sys.excepthook`, `threading.excepthook`, the asyncio loop exception handler and `faulthandler` (to `logs/crash.log`).
- Log exception type and stack frames, never the message or local values, which may hold transcript text or keys.
- Call it from `initialize_application`.
- Show one recoverable banner for a non-fatal background error.

### 4.2 Audio recovery (F1, F2)

Add `audio/resilient.py` with `ResilientAudioSource`, an `AudioSource` wrapping `LoopbackAudioSource`. STT, detection and the LLM keep running while it reopens.

- On `LoopbackError`: close, re-enumerate, resolve the configured device, reopen. Back off 1, 2, 4, 8 s, then every 8 s, for at most 60 s. After that, end the session with a clear error.
- Yield silence frames at real-time pace while reopening, so the stream clock and the STT connection stay valid.
- If `output_device = "default"` and no device audio arrives for 30 s, reopen once and repeat every 30 s of silence. Generated silence does not count as device audio.
- If a named device is missing, keep retrying that device. Do not silently switch to another.
- Close all PyAudio instances before reopening, otherwise the device list may be stale. Verify this on Windows first.
- Publish `StatusChanged("audio", "reconnecting" | "ready", device_name)`.
- Stop and pause must interrupt a backoff at once.

### 4.3 STT hardening (F3–F5)

- **Usage ledger:** save at most every 10 s, and always on stop, abort, switch and fallback. Run the save with `asyncio.to_thread`. A hard kill can then lose up to 10 s of accounting, which is acceptable for a soft budget.
- A failed periodic save retries at the next interval. After 3 consecutive failures, keep today's behavior and stop cloud STT.
- **Task supervision:** add a done callback to sender and receiver. An unexpected exit sets the terminal reason `retry_limit`, so `auto` falls back to local.
- **Reconnect:** pass the failed socket to `_reconnect` and return if `self._socket` is already a different one.
- **Gap accounting:** log the duration of every reconnect and backend switch, plus dropped frames and utterances.

### 4.4 UI and LLM

- An LLM failure never ends the session (keep current behavior; add a test with 5 consecutive failures).
- Write a test that inserts a transcript row out of order. `TranscriptList.update_rows` moves a widget with `takeItem`, which may delete it in Qt. Fix only if the test reproduces it.

## 5. Latency metrics

### 5.1 Timestamps

All values use `time.monotonic()`.

| Name | Set by |
| --- | --- |
| `t_speech_end` | STT backend. Local: `speech_end_monotonic`. Deepgram: arrival time of the frame at `t_end` |
| `t_final` | STT backend, when `TranscriptFinal` is published |
| `t_question` | `TurnAggregator`, when `QuestionDetected` is emitted |
| `t_request` | Manual action (click or hotkey), or equal to `t_question` in auto mode |
| `t_llm_first_token` | `AnswerService` |
| `t_ui_first_text` | Overlay, after the first delta is rendered |

Add optional `speech_end_mono` and `final_mono` fields, default `None`, to `TranscriptFinal`, and carry them into `QuestionDetected`. Remove the unused `latency_callback` path once tools no longer need it.

### 5.2 Collector (`metrics.py`, new)

- Subscribe to the bus and join events by `turn_id` and `question_id`. Add a small `AnswerPainted(question_id, t)` event from the overlay.
- Write one record per answer to `sessions/<id>.metrics.jsonl`, including aborted ones: ids, language, backend, mode, detect reason, trigger (`auto`/`manual`), stage durations, tokens, retries, outcome. No text.
- Regenerate, Shorter and Longer are marked `regenerate` and excluded from percentiles.
- Missing timestamps (typed question) are `null`, never zero.

### 5.3 Report (`tools/latency_report.py`, new)

Print count, p50 and p95 per backend and group:

| Group | Measure | Target |
| --- | --- | --- |
| Auto, Deepgram | speech end to first text | p50 ≤ 2 s, p95 ≤ 3 s |
| Auto, local | speech end to first text | p50 ≤ 4 s, p95 ≤ 6 s |
| Manual | click to first text | D5 |
| Transcript | speech end to final | report only |

Split auto results into turns ending with `?` (flushed at once) and others (wait `merge_window_s`). The second group may miss the Deepgram target, especially for Ukrainian. Require at least 20 answers per group before calling a target met.

## 6. Session log (`session_log.py`, new)

- Location: `%LOCALAPPDATA%\MeetingCopilot\sessions\YYYYMMDD-HHMMSS.jsonl`, one per Start to Stop. A language restart may open a new file.
- Records: `session_start`, `turn`, `question`, `answer`, `status`, `error`, `session_end`, each with a wall-clock time and `schema_version`.
- Text fields exist only when D1 allows. Never log notes or document contents, prompts, partials, audio or keys. Error records hold component and recoverable flag, plus the already safe UI message.
- Write on a separate thread with a bounded queue (1000 records) and flush each line. A full queue or a disk error drops records, warns once and never affects the session.
- `session_end` summarizes duration, questions, answers, failures, reconnects, dropped frames and tokens.
- UI: a **Save transcript log** switch in Settings, and **Open logs folder** in the menu. Changes apply at the next Start.
- `tools/export_session.py` turns a JSONL file into Markdown.
- Keep the last 30 sessions (`privacy.keep_sessions`).

## 7. CPU tuning while Zoom runs

1. **Render less (F6):** `AudioLevel` updates only the level bar and warning state. Coalesce partials to one repaint per 100 ms. Set row fonts only when the font changes.
2. **Priority (D4):** add `[performance] process_priority = "below_normal" | "normal"`, set with `ctypes`, no-op outside Windows.
3. **Whisper threads:** benchmark 2, 4 and half of logical cores with `tools/bench_whisper.py` while a Zoom test meeting runs. Choose the fastest setting that keeps Zoom audio and video smooth.
4. **Measure:** `tools/soak.py --pid <pid>` samples CPU, memory and thread count every 5 s to CSV. Add `psutil` to the `dev` extra.

Starting budgets, to be adjusted after the first measurement:

| Measure | Budget |
| --- | --- |
| Average app CPU, Deepgram | < 10% of total |
| Average app CPU, local | < 50% of total |
| Memory growth after minute 5 | < 50 MB |
| Dropped loopback blocks | 0 with Deepgram |

## 8. README

The README is organized by milestone. Reorganize it by user task:

1. What it does, with a screenshot, and consent and privacy notes
2. Requirements and install (one command with all extras)
3. API keys and first run (`python -m copilot --overlay`)
4. During a call: Start, notes, Ask, hotkeys
5. Settings and `config.toml` reference
6. Logs, session files and where data is sent
7. Troubleshooting: no sound, device change, local fallback, slow answers, hotkey conflicts
8. Developer tools and tests

Move the milestone manual test steps to `doc/testing.md`.

## 9. Implementation order

One commit per step, tests green after each. Expect about 2 days; the plan's 1 day is tight.

| Step | Content |
| --- | --- |
| M8.1 | Crash diagnostics |
| M8.2 | STT hardening (4.3) |
| M8.3 | Audio recovery (4.2) |
| M8.4 | Timestamps, metrics collector, report |
| M8.5 | Session log, export, UI switch |
| M8.6 | Render and priority tuning, soak tool |
| M8.7 | Soak run, README, record results |

## 10. Tests

All automated tests use fakes and an injected clock, with no network or audio device.

- Audio: source fails then recovers; 60 s limit; stop during backoff; silence reopen; named device missing.
- Ledger: throttled saves; save on stop and switch; 3 failures stop cloud STT.
- Deepgram: dead task triggers fallback; two failure reports cause one reconnect.
- Metrics: event joining, missing values, aborted answers, percentile math.
- Session log: no text when disabled; no notes ever; full queue and disk error are harmless; retention.
- UI: `AudioLevel` does not rebuild rows; partials are coalesced.

## 11. Acceptance on Windows 10

- [ ] 60-minute Zoom or Meet run with Deepgram: no crash, no silent stop, budgets in section 7 recorded
- [ ] 60-minute run with `backend = "local"`: same checks
- [ ] Unplug and replug headphones, and change the default device: capture returns without pressing Start
- [ ] Disconnect the network for 2 minutes: falls back to local, session continues
- [ ] Invalid Anthropic key: transcription continues with a clear message
- [ ] Latency report has at least 20 answers per tested group, with p50 and p95 written into the README or `doc/testing.md`
- [ ] With transcript logging off, a search of the logs finds no spoken phrase

A missed latency target does not block the hardening code. Record it with the slowest stage and decide the next change from that.
