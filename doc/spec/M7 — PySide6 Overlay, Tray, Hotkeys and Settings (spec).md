# M7 — PySide6 Overlay, Tray, Hotkeys and Settings

**Product:** Meeting Copilot\
**Milestone:** M7 — UI overlay\
**Source of truth:** `doc/meeting-copilot-plan.md` (§2, §4.6, §5, §6, §7, §8, §10, §11)\
**Foundation:** M0–M6 implementation (HEAD `7ae2b34`) and `doc/spec/M0`…`M6`\
**Target:** Windows 10 x64, Python 3.11\
**Commit as:** `doc/spec/M7-ui-overlay.md`\
**Status:** Ready for implementation once the owner answers O1–O4 (section 4)

---

## 0. Inspection basis

| Source | Status |
| --- | --- |
| Plan `doc/meeting-copilot-plan.md` | Read in full |
| Specs `doc/spec/M0`, `M1`, `M2`, `M3`, `M4`, `M5`, `M6` | Read in full |
| `src/copilot/**`, `tests/**`, `tools/**`, `prompts/*.md`, `config.toml`, `pyproject.toml`, `README.md` | Read (from a `git ls-files` export at `7ae2b34`) |
| `.gitignore`, `.env.example`, `knowledge/`, `checkpoints/`, `batch-report.yaml` | **Not in the export; not read** |
| Test run | **Not run here.** M6 reports 273 passed, 2 xfailed (Linux, Python 3.12). Re-run before changing anything |
| PySide6, `keyring`, Win32 hotkey behavior | **Not verified** on Windows. Items marked **\[VERIFY\]** need a check on the target machine |

Specs live in `doc/spec/`, not `specification/`.

### Findings that drive M7

1. **No application orchestrator exists.** All wiring (audio → `STTManager` → `TurnAggregator` → `AnswerService`) lives in `tools/answer.py` and `tools/transcribe.py` with console print handlers. `core.py` only initializes; `python -m copilot` exits. M6 decision D8 deferred the orchestrator to M7.
2. `AudioLevel` is defined in `events.py` but **nothing publishes it**.
3. **Runtime changes are not supported by M4–M6 objects:** `AnswerService` fixes `prompts` and a document snapshot at `start()`; `TurnAggregator` and STT fix the language at start; `SessionContext` has `add_*`/`clear` but **no remove**; `AnswerService.regenerate()` reuses the *stored* prompt, so it would ignore a mode change.
4. **No pause mechanism** exists anywhere.
5. **No session-state signal.** `StatusChanged` free-text `detail` is the only status channel (M4 details such as `backend=local; reason=…` are not a typed contract).
6. **Thread rules differ per API** (the UI must respect them): `TurnAggregator.trigger_manual()`, `AnswerService.cancel()` and `regenerate()` are thread-safe; `STTManager.switch_backend()` is a coroutine for the core loop; `TurnAggregator.start()` and `AnswerService.start()` need the running core loop.
7. `__main__.py` has no argument parsing, and `tests/test_app_startup.py` requires bare `run_application()` to exit 0 headless.
8. Whisper's `ThreadPoolExecutor` thread is non-daemon, so a quit can wait for one inference.

## 1. Purpose

Plan §7: *Full flow visible on screen during a real call.*

At the end of M7 a user can start the app, press Start, and see on a small always-on-top overlay: what the other side says (live), the detected question, and Claude's streamed answer. They can pause, force or cancel an answer, regenerate it shorter or longer, switch mode and language, add session notes, change settings, and drive the app from the tray and global hotkeys. M7 adds the **orchestrator** the earlier milestones deferred, so the same core can later serve a WebSocket bridge (M10) unchanged.

## 2. Scope

**Included:** headless session runtime and thread-safe command facade; pause; audio-level events; small amendments to M4–M6 APIs (3.3); Qt event bridge and a Qt-free view-model; overlay window; tray; global hotkeys; session-notes dialog; settings dialog with persisted user overrides; API-key storage (Credential Manager); `python -m copilot --overlay`; demo tool; tests; README.

**Excluded:** session JSONL log, "Log" button, debug latency overlay, CPU tuning, 60-minute soak (M8); packaging (M9); WebSocket bridge and Electron/Tauri (M10); microphone/`ME:` turns; per-app capture; changing STT, VAD, detection rules or prompts; **any feature that hides the overlay from screen capture** (see D10).

## 3. Plan decisions preserved

| Concern | Decision (plan §2, §4.6) |
| --- | --- |
| Toolkit | PySide6 (Qt 6) |
| Window | frameless, always-on-top, semi-transparent (`ui.opacity`), draggable, resizable, remembers position and size |
| Header | status dot (listening / idle / error), STT badge (`Deepgram` / `Local`), mode dropdown, language dropdown `pl/en/ru/uk` |
| Panes | HEARD (live partial, last question highlighted); ANSWER (streaming, adjustable font `ui.font_size`) |
| Footer | Pause, Regenerate, Shorter, Copy (+ Longer, plan §4.5) |
| Tray | show/hide, pause, quit |
| Hotkeys | toggle overlay, force-answer, cancel answer, copy answer, pause |
| Settings | output device, STT backend, Whisper model, language, LLM model, mode, font size, opacity, API keys (`keyring` or `.env`) |
| Threads | core on one background `asyncio` thread; UI on the Qt main thread; events cross by Qt signals |
| Rule | UI never blocks; the UI only handles events and sends commands |
| Banner | on cloud→local switch show "Using local STT — higher latency" |

## 4. Decisions

| # | Decision |
| --- | --- |
| D1 | The EventBus is synchronous and runs handlers on the publisher's thread. A `QtEventBridge` subscribes on the core thread and only emits Qt signals (queued to the GUI thread). Widgets never touch the bus, the manager or the service |
| D2 | Orchestration is **headless** (`session.py`, `runtime.py`, no Qt import). The UI talks to it through one thread-safe `CoreRuntime` facade |
| D3 | The app starts **idle**. Nothing listens until the user presses Start (or the tray item). Each Start from idle shows the consent reminder used by the CLI tools |
| D4 | **Pause** = push 60 silence frames (1.2 s, lets Deepgram/Whisper close the open utterance), then stop pushing frames while still draining the audio source so the loopback queue does not overflow. Stream time excludes paused periods |
| D5 | **Mode** changes apply immediately. **Language** changes restart the listening pipeline (STT, detector, conversation context reset; session notes kept). **Device, STT backend, Whisper model, LLM model** apply on the next Start |
| D6 | `config.toml` is **never rewritten** (`tomllib` cannot write, and comments would be lost). Settings persist as overrides in `%LOCALAPPDATA%\MeetingCopilot\ui-settings.json`, applied on top of `config.toml` |
| D7 | Session state uses `StatusChanged("session", state, detail)` with states `idle`, `starting`, `listening`, `paused`, `stopping`, `error`. **No new event types** and no field changes |
| D8 | A pure-Python **view-model** reduces events to display state. Qt widgets only render it, so almost all behavior is testable without a display |
| D9 | The overlay never takes keyboard focus or activates itself on new content (it must not steal focus from Zoom/Meet). Keyboard control is through global hotkeys |
| D10 | The overlay is a normal window and **is visible in screen sharing**. M7 adds no capture-exclusion (`SetWindowDisplayAffinity`) or other concealment. This keeps the tool consistent with plan §11 (consent, no covert use). Users who share their screen can place the overlay on a second monitor |
| D11 | M7 does not change process priority or CPU affinity (M8). `tools/transcribe.py` keeps its own below-normal setting |
| D12 | API keys resolve in the order environment → `.env` → Windows Credential Manager (`keyring`) |

### Open decisions for the owner (the agent must ask, not guess)

- **O1 — Entry point.** Recommended: `python -m copilot --overlay`; bare `python -m copilot` stays headless (existing tests require exit 0). Alternative: bare command opens the UI and tests use a flag.
- **O2 — Hotkey mechanism.** Plan says `keyboard` or `pynput` (global keyboard hooks). Recommended: Win32 `RegisterHotKey`. It receives only the registered combinations (no key logging), needs no dependency, is less likely to trigger antivirus heuristics (plan §10), and the `keyboard` package is unmaintained. Cost: Windows-only and a combination can be taken by another app (reported in the UI).
- **O3 — Credential Manager in M7.** Plan §4.6 allows "keyring or `.env`". Recommended: include it (increment 7.6). Dropping it leaves the dialog showing key status and the `.env` instructions only.
- **O4 — "Log" footer button.** Recommended: omit in M7; it needs the session log (M8).

## 5. Architecture and threads

```
Qt main thread                         core thread (asyncio loop)
──────────────                         ───────────────────────────────────────
Overlay / Tray / Dialogs               ListeningSession
  ▲ Qt signals (queued)                  ControlledAudioSource → pump_audio
  │                                      → STTManager → TranscriptFinal
QtEventBridge ◀── EventBus ◀─────────────   → TurnAggregator → QuestionDetected
  │  (handlers only emit signals)            → AnswerService (Claude stream)
  ▼                                    CoreRuntime facade
ViewModel (pure) ───── commands ────▶  (run_coroutine_threadsafe / call_soon_threadsafe)
```

Subscription order matters (M6 §7.5): the bridge subscribes **before** any session starts, so the UI sees `QuestionDetected` before `AnswerStarted` and each `TranscriptFinal` before its question.

## 6. Package structure and dependencies

```
src/copilot/
  session.py          # ControlledAudioSource, ListeningSession (async, per Start/Stop)
  runtime.py          # CoreRuntime: loop thread + thread-safe command facade
  user_settings.py    # ui-settings.json: window geometry + overrides (no Qt)
  secrets.py          # + keyring fallback and key helpers (7.9)
  ui/
    app.py            # run_overlay(foundation): QApplication, wiring, shutdown
    bridge.py         # QtEventBridge
    viewmodel.py      # pure state reducer (no Qt)
    overlay.py  tray.py  hotkeys.py  context_dialog.py  settings_dialog.py  styles.py
tools/ui_demo.py      # scripted events into the real overlay (no audio, no network)
tests/ui/  tests/test_session.py  tests/test_runtime.py  tests/test_user_settings.py
```

```toml
ui = ["PySide6>=6.7,<7", "keyring>=25"]   # [VERIFY installed versions]
```

Install: `python -m pip install -e ".[dev,audio,stt-local,stt-cloud,llm,ui]"`.

`import copilot`, `copilot.session`, `copilot.runtime`, `python -m copilot` and all non-UI tests must not import `PySide6`, `keyring` or Win32 APIs. `ctypes.windll` is touched only inside functions in `ui/hotkeys.py`. Extend the lazy-import tests.

## 7. Contracts

### 7.1 Session runtime (`session.py`)

**`ControlledAudioSource`** wraps any `AudioSource` (loopback in the app, fakes in tests) and implements the same protocol, so `pump_audio` is reused unchanged.

- `pause()` / `resume()` (thread-safe flags). On pause it yields 60 zero frames (D4), then consumes and discards inner frames until resume.
- `stop()` stops the inner source and ends `frames()`.
- Every 100 ms of frames it calls `on_level(rms)` with the maximum frame RMS in that window, **normalized to 0.0–1.0** (`vad.frame_rms / 32768`). The session publishes `AudioLevel(rms)`. Document the unit in `events.py`.

**`ListeningSession`** owns one Start→Stop cycle.

`start()`:

1. Publish `StatusChanged("session", "starting", "")`.
2. Create a fresh `ConversationContext(config.llm.context_turns)`, `TurnAggregator`, and (if an Anthropic key exists) `AnswerService`; load the mode prompt. No key or no SDK → publish `StatusChanged("llm", "disabled", reason)`; transcription and detection still run.
3. Wire the gate exactly as `tools/answer.py` does: `AnswerStarted` → `notify_answer_started`; `AnswerDone` and `AnswerAborted` → `notify_answer_done`.
4. Resolve the device in an executor (`enumerate_devices` is a blocking native call).
5. `await manager.start(language)` (Whisper model load or Deepgram connect; `STTManager` publishes its own status events).
6. `aggregator.start()`, `service.start()`, create the pump task, publish `session: listening`.

Any failure cleans up in reverse order, then publishes `ErrorEvent("session", safe_message, False)` and `StatusChanged("session", "error", safe_message)`. Messages already carry actionable commands (for example the model download command) and never contain keys. A pump exception ends the session the same way; a normal end of the source returns to `idle`.

`stop()` (graceful, used by Stop and by language restart): publish `stopping`; `controlled.stop()`; await the pump (it calls `manager.stop()`, so queued transcripts still publish) for up to 10 s, then cancel it; `aggregator.close()`; `await service.drain()` for up to 15 s so a final answer can finish; `service.close()`; publish `idle`.

`abort()` (used by quit): cancel the pump (`manager.abort()`), `aggregator.close()`, `service.close()`; no waiting.

### 7.2 `CoreRuntime` facade (`runtime.py`)

One background thread with one event loop. All methods are safe from any thread and return immediately.

| Method | Returns | Behavior |
| --- | --- | --- |
| `start_thread()`, `shutdown(timeout_s=5)` | `bool` | start the loop; `abort()` the session, stop the loop, join. `False` if the thread did not exit in time |
| `start_listening()`, `stop_listening()` | `Future` | serialized by an `asyncio.Lock` with `restart`; start while active is a no-op |
| `restart(language=None, config=None)` | `Future` | `stop()` then `start()` with the new language or config |
| `pause()`, `resume()` | — | forward to `ControlledAudioSource`; publish `session: paused/listening` |
| `force_answer()` | `Future[bool]` | `TurnAggregator.trigger_manual()` |
| `cancel_answer()` | — | `AnswerService.cancel()` |
| `regenerate(style)` | `Future[bool]` | `AnswerService.regenerate(style)` |
| `set_mode(mode)` | — | reload `prompts/<mode>.md`, `AnswerService.set_prompt` |
| `set_documents(docs)` | — | `AnswerService.set_documents(docs)` (from the notes dialog) |
| `switch_backend(target)` | `Future` | `STTManager.switch_backend`; errors become `ErrorEvent` |
| `list_devices()` | `Future` | loopback devices for the settings dialog |
| `active_backend()` | `str \| None` | `STTManager.active_backend` |

The facade takes an `AppConfig`, the config path, the `EventBus`, the `SessionContext`, and injectable factories for the audio source, STT manager and LLM client (fakes in tests).

### 7.3 Amendments to M4–M6 code (increment 7.0)

| Change | Reason | Tests |
| --- | --- | --- |
| `SessionContext.remove(index)` | notes dialog needs to remove one item | remove, size update, bad index |
| `AnswerService.set_prompt(prompt)` and `set_documents(docs)` (plain assignment, any thread) | mode and notes changes without a restart | next question uses the new values; an in-flight answer keeps its snapshot |
| `AnswerService.regenerate()` builds the request with the **current** prompt and documents (history and question stay stored) | otherwise a mode change is ignored | existing regenerate test still passes; new test for changed mode |
| `AudioLevel` unit documented as normalized 0–1 | M7 starts publishing it | — |

Do not change any other event, signature or behavior.

### 7.4 Events to display (`viewmodel.py`)

`QtEventBridge` subscribes to `AudioLevel`, `TranscriptPartial`, `TranscriptFinal`, `QuestionDetected`, `AnswerStarted`, `AnswerDelta`, `AnswerDone`, `AnswerAborted`, `StatusChanged`, `ErrorEvent` and re-emits each as a Qt signal. On any `stt` status event it also reads `runtime.active_backend()` on the core thread and emits it, so the badge never depends on parsing `detail` text.

| Event | View-model effect |
| --- | --- |
| `session` idle / starting / listening / paused / stopping / error | dot colour, button enablement, error message |
| `stt` loading / connecting | status "Loading model…" / "Connecting to Deepgram…" |
| `stt` reconnecting / switching | status "Reconnecting…" / "Switching STT…" |
| `stt` ready, selected | badge from the emitted active backend; if it is `local` but the configured backend is not `local`, show the banner "Using local STT — higher latency" (tooltip = `detail`) until the session ends |
| `llm` disabled | ANSWER placeholder with the reason |
| `TranscriptPartial` | **replace** the partial line (never append) |
| `TranscriptFinal` | append to HEARD (keep at most 8 lines or 1,500 characters), clear the partial |
| `QuestionDetected` | set the highlighted question strip: text and reason chip (`?`, `keyword`, `all`, `manual`) |
| `AnswerStarted` | clear ANSWER, status "Answering…", enable Cancel |
| `AnswerDelta` | append when `question_id` is the current one |
| `AnswerDone` | finish; show one timing line (first token, total); if `timings["truncated"]` add "cut at max\_tokens" |
| `AnswerAborted` | `superseded`: nothing (a new answer follows); `cancelled`: keep text, mark "(cancelled)"; `failed`: keep text, mark "(failed)"; `refused`: "Claude declined to answer" |
| `ErrorEvent` recoverable | one-line message for 8 s |
| `ErrorEvent` not recoverable | persistent message and red dot until the next Start |
| `AudioLevel` | level meter; if below 0.002 for 20 s while listening, show "No system audio detected — is the call playing on the selected output device?" |

HEARD and ANSWER text is cleared when listening starts from idle and is never persisted.

### 7.5 Overlay window (`overlay.py`)

- Flags: frameless, always-on-top, does-not-accept-focus; shown without activation (D9). Opacity from `ui.opacity` via `setWindowOpacity`. **\[VERIFY\]** mouse selection and the buttons still work with these flags on Windows 10.
- Default size 440×420, minimum 320×240, default position top-right of the primary screen. Drag by the header; resize by edge or corner grip. Geometry is saved on move/resize (debounced) and restored only if it intersects a connected screen.
- Header: status dot, level meter, backend badge (click toggles Local/Deepgram via `switch_backend`; tooltip "Audio is sent to Deepgram (cloud)" when cloud), mode dropdown (5 modes), language dropdown, Start/Stop, Notes, Settings, hide.
- Banner row (fallback notice and transient/persistent errors), then HEARD pane (partial line in italics, question strip), then ANSWER pane (plain text; leading ` -  ` shown as ` •  `), then footer: Pause/Resume, Regenerate, Shorter, Longer, Copy, last timing line.
- Controls are disabled when they cannot apply (for example Regenerate before any question, all header controls while `starting` or `stopping`).
- No focus stealing, no `raise_()` or `activateWindow()` on events. Hiding the window never stops listening.
- Styling constants in `styles.py` (dark translucent theme). Font size from `ui.font_size` in points, adjustable in Settings.

### 7.6 Tray (`tray.py`)

`QSystemTrayIcon` with an icon painted in code (no binary assets). Menu: Show/Hide, Start/Stop listening, Pause/Resume, Notes…, Settings…, Quit. Double-click toggles the overlay. The icon tint follows the status dot. Quit runs the shutdown sequence in 7.11.

### 7.7 Global hotkeys (`hotkeys.py`)

Implemented with Win32 `RegisterHotKey` on the Qt main thread and a `QAbstractNativeEventFilter` for `WM_HOTKEY` (O2). Each hotkey maps to one runtime command or UI action. A combination another app already owns is reported once in the overlay and the rest keep working; hotkeys are unregistered on quit.

```toml
[ui.hotkeys]
toggle_overlay = "ctrl+shift+f8"
force_answer   = "ctrl+shift+f9"
cancel_answer  = "ctrl+shift+f10"
copy_answer    = "ctrl+shift+f11"
pause          = "ctrl+shift+f12"
```

Validation (config loader): lowercase tokens joined by `+`; at least one modifier (`ctrl`, `alt`, `shift`, `win`); exactly one key (`a`–`z`, `0`–`9`, `f1`–`f24`, `space`); no duplicates; `""` disables a hotkey. **`ctrl+alt+<letter or digit>` is rejected**: on keyboard layouts with AltGr (for example the Polish programmer layout) Windows sends AltGr as Ctrl+Alt, so such a hotkey would fire while typing characters like ą or ó. Bare `Esc` is **not** a global hotkey (it would cancel answers while the user types elsewhere); "cancel answer" is a dedicated combination.

### 7.8 Session notes dialog (`context_dialog.py`)

Implements the M6 handover: a multi-line paste field with "Add pasted text", "Add file…" (`.txt`, `.md`; the file is read where it lives and not copied), a list of added items with Remove, and "used / 40,000 characters". `SessionContextError` messages appear inline. The text "Nothing is saved to disk; notes are cleared when the app closes" is shown. On every change the dialog passes a **snapshot tuple** of documents to `runtime.set_documents` (the `SessionContext` itself is touched only on the GUI thread).

### 7.9 Settings, persistence and keys

**Dialog fields:** audio output device (from `list_devices()`, plus `default`), `stt.backend`, `stt.local.model` (note: the model must already be downloaded), `stt.language`, `llm.model`, `llm.mode`, `llm.user_language`, `ui.font_size`, `ui.opacity`, API keys, and a read-only line "Cloud usage: X of Y minutes (approximate)" from `DeepgramUsageStore` (a corrupt ledger shows its message).

**Application:** font size, opacity and mode apply immediately; language restarts listening (D5); everything else shows "applies when listening restarts" and offers a restart if listening.

**`ui-settings.json`** (`%LOCALAPPDATA%\MeetingCopilot\`, path injectable for tests, atomic write like the usage ledger):

```json
{ "schema_version": 1,
  "window": { "x": 1400, "y": 80, "width": 440, "height": 420 },
  "overrides": { "llm": { "mode": "sales" }, "ui": { "font_size": 18 } } }
```

Only the dialog fields above may appear in `overrides`. The merged result is revalidated with `AppConfig`; an invalid override is ignored with a recoverable `ErrorEvent`, never a crash. A corrupt file is renamed to `ui-settings.json.corrupt` and defaults are used. The file contains no text, notes or keys.

**Keys (`secrets.py`):** lookup order environment → `.env` → Credential Manager under service `MeetingCopilot` (names `DEEPGRAM_API_KEY`, `ANTHROPIC_API_KEY`); `keyring` is imported lazily. Add `set_api_key`, `delete_api_key` and `api_key_source(name)` (`environment`, `.env`, `credential manager`, `not set`). The dialog shows only the source, never the key, and its entry field is a password field. Because a global environment variable wins, the dialog warns when the active source is not the one just saved. A missing package or backend gives a clear message. Keys are read at the next Start. Both `STTManager` and the LLM startup pick up the new order with no further change because they call these helpers.

### 7.10 Entry point

`python -m copilot --overlay [--config PATH]` calls `initialize_application`, then `ui.app.run_overlay(foundation)`. If PySide6 is missing it prints `python -m pip install -e ".[ui]"` and exits 2. Without `--overlay`, behavior is unchanged. The first start shows the consent reminder; the overlay and tooltips state that cloud STT sends audio to Deepgram and that questions, history and notes go to Anthropic.

### 7.11 Shutdown

Quit: unregister hotkeys → save geometry → `runtime.shutdown(5)` (abort path) → hide tray → exit. If the core thread does not finish in 5 s (a Whisper inference in progress) the app exits anyway and logs the duration only.

## 8. Configuration

Only addition: `[ui.hotkeys]` (7.7) with the defaults shown, so existing config files stay valid. Add it to `config.toml` with a comment. `ui.opacity` and `ui.font_size` keep their current meaning.

## 9. Logging, privacy, latency

- Log state changes, durations, counts and error classes only. **Never** log transcript, question, answer, notes, document names or keys. Route Qt messages to the `copilot.ui` logger at WARNING and above.
- The overlay can show sensitive text on a shared screen (D10). The first-start reminder says so.
- Latency contribution (for the M8 harness): stamp `t_bridge_emit` when the bridge emits `AnswerDelta` and `t_ui_first_text` when the first delta of an answer is painted; log the difference. **Working target (unproven):** under 50 ms at p95. Not an automated test.
