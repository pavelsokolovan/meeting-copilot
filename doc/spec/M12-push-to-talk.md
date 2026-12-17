# M12 — Push-to-Talk: Your Speech as "You" Turns

**Product:** Meeting Copilot
**Milestone:** M12
**Foundation:** M11, repo commit `ac3dda8`
**Target:** Windows 10/11 x64, PySide6
**Commit as:** `doc/spec/M12-push-to-talk.md`
**Status:** Draft for owner review. Check **(owner decision)** items before coding.

---

## 0. Inspection basis

Read in full or in the relevant parts: `session.py`, `runtime.py`, `events.py`, `detect/pipeline.py`, `llm/context.py`, `llm/prompts.py`, `stt/manager.py`, `stt/whisper_backend.py`, `stt/deepgram_backend.py`, `stt/usage.py`, `audio/loopback.py`, `audio/devices.py`, `ui/overlay.py`, `ui/footer.py`, `ui/transcript.py`, `ui/viewmodel.py`, `ui/bridge.py`, `config.py`, `session_log.py`, `manual.py`.

Tests and the app were **not run**. Items marked **[VERIFY]** need a check on real hardware.

## 1. Goal

While the user holds a mic button, record their voice. On release, transcribe it and add it to the Heard list as a "You" turn. Claude sees it as `ME:` context.

## 2. Scope

**In:** mic capture, one-shot transcription (Deepgram and local), `ME` turns, hold button in the existing footer row, row styling, config, prompts, tests, fix for manual-turn timestamps.

**Out:** live partials for your speech, continuous mic listening, global hold hotkey, echo cancellation, mic picker in Settings, saving audio.

## 3. Decisions

| # | Decision |
|---|---|
| D1 | The mic is open only while the button is held, plus a 300 ms tail |
| D2 | A `ME` turn never triggers detection or an answer, and never cancels one |
| D3 | "Ask last / 2 / 3" can target both `THEM` and `ME` turns |
| D4 | The button is in the existing footer row. No new row |
| D5 | One clip at a time. The button is disabled while transcribing **(owner decision)** |
| D6 | If Deepgram transcription of a clip fails, show an error and drop the clip. Do not load Whisper mid-call **(owner decision)** |
| D7 | The button works while listening and while paused. Pause affects only system audio **(owner decision)** |
| D8 | Audio stays in memory and is never written to disk by the app |

## 4. Flow

```
press   ─► flush pending THEM turn ─► reserve turn ID ─► open mic ─► buffer
release ─► 300 ms tail ─► close mic ─► check clip ─► transcribe ─► commit ME turn
```

Voice states: `idle → recording → transcribing → idle`.

The turn ID is reserved on press, so your reply stays above anything they say while it is being transcribed. A `THEM` final that arrives just after you press gets a later ID. This is accepted.

## 5. Configuration

```toml
[audio]
input_device = "default"     # or exact microphone name

[voice]
max_record_s = 60
min_record_s = 0.3
tail_ms = 300

[llm]
context_turns = 10           # was 6; now shared by THEM and ME
```

`AudioSettings.input_device` defaults to `"default"`, and `AppConfig.voice` is a new `VoiceSettings` with defaults. All models use `extra="forbid"`, so add the fields to `config.py`. Old config files stay valid.

## 6. Components

### 6.1 Input devices (`audio/devices.py`)

Add `enumerate_input_devices()` and `resolve_input_device(devices, selection)`:

- WASAPI host API only, `maxInputChannels > 0`, and not a loopback device.
- The default is the WASAPI `defaultInputDevice`.
- Reuse the `LoopbackDevice` dataclass for the result.
- No match raises `DeviceError` with the device name.

### 6.2 `MicRecorder` (new, `audio/mic.py`)

```python
class MicRecorder:
    async def record(self, release: asyncio.Event, max_s: float, tail_s: float) -> bytes
```

- Uses `LoopbackAudioSource(device)`, which opens any input device by index.
- Keep the default `emit_silence=True`. With `False`, `frames()` never advances `next_silence` during a gap and polls every 1 ms.
- Run `source.start()` through `asyncio.to_thread`, and start consuming `frames()` immediately.
- On release or `max_s`, keep reading for `tail_s`, then call `source.stop()`.
- Always stop the source in `finally`, including on cancellation.
- A release that arrives while the mic is still opening must be honoured. The `Event` covers this.

**[VERIFY]** A second PyAudio instance can open the mic while loopback capture runs.

### 6.3 Transcription

**`STTManager.transcribe_clip(pcm16) -> tuple[str, str]`** returns text and language, using the backend that is active at release time.

Do not hold the manager lock during transcription, or system audio will stall.

**Deepgram** (new, `stt/deepgram_clip.py`):

- Build the URL from `stt.deepgram_url`: same host and path, scheme `https`.
- `POST` a WAV built with the stdlib `wave` module. `Content-Type: audio/wav`, `Authorization: Token <key>`.
- Parameters: `model`, `smart_format=true`, `punctuate=true`, `mip_opt_out=true`.
- Fixed language: `language=<session language>`.
- Auto-detect on: `language=multi` with `language_hint` for `en`, `pl`, `ru`, `uk`, as the stream does.
- Read `results.channels[0].alternatives[0].transcript`. In multi mode take the first entry of `languages` if it is one of the four, else the session language. **[VERIFY]** this response field with a real request.
- Use `urllib.request` in `asyncio.to_thread` with a 10 s timeout. No new dependency.

**Usage accounting:** add the clip duration to `STTManager._total_streamed_seconds` and save through `DeepgramUsageStore`. Do not write to the store from anywhere else, or the manager's next save overwrites it. Count the clip once the request has been sent, even if it then fails. A save failure shows a recoverable error.

**Local:** add `WhisperBackend.transcribe_clip(pcm16, language)`:

- Run on the existing single-worker executor, so two inferences never run at once.
- Build an `Utterance` from the clip and reuse `_transcribe_sync` / `_transcribe_auto_sync`.
- Apply `guard.drop_reason`.

A local clip waits behind any utterance already being transcribed.

### 6.4 `VoiceController` (new, `voice.py`)

Owned by `ListeningSession`. Runs on the core loop, with one task per clip.

```python
start() -> bool        # False if not idle or the session is not ready
release() -> None      # sets the release event
close() -> None        # async: cancel and discard
reset() -> None        # Clear session: discard the current clip
```

The clip task reserves the turn, records, checks, transcribes and commits. Checks before transcription:

- shorter than `min_record_s`: notice "Too short"
- peak frame RMS / 32768 below 0.002: notice "No sound from microphone"

Keep a generation counter. `reset()` increments it, and a result from an older generation is dropped.

**Shutdown order:** `await voice.close()` must run **before** system audio and STT stop, in `stop()`, `abort()` and the start of `_cleanup()`. Otherwise the Whisper executor can shut down under a pending clip.

`CoreRuntime` gets `start_voice()` and `stop_voice()`, submitted to the core loop without the command lock.

### 6.5 Events (`events.py`)

- `TurnCommitted`: add `speaker: Literal["THEM", "ME"] = "THEM"` as the last field, and add `"voice"` to `outcome`.
- Voice state uses `StatusChanged("voice", state, detail)`. States: `recording`, `transcribing`, `idle`. A notice travels in `detail` with `idle`.
- Failures use `ErrorEvent("voice", message, True)`.

`MissRecorder` only tracks `dropped` and `unclear`, so it needs no change.

### 6.6 `TurnAggregator` (`detect/pipeline.py`)

```python
def reserve_user_turn(self) -> tuple[int, float]       # (turn_id, t_start)
def commit_user_turn(self, turn_id, text, lang, t_start, t_end) -> None
```

- `reserve_user_turn` calls `_flush()` first, then takes the next ID.
- `commit_user_turn` calls `context.add_turn("ME", ...)`, appends to `_turns`, and publishes `TurnCommitted(speaker="ME", outcome="voice")`.
- It must not call `classify` or `_emit`, or change `_last_turn` or `_last_turn_lang`.
- An unused reserved ID leaves a gap. This is harmless.

**Timestamp fix:** `_ask_text_on_loop` uses `time.monotonic()` as `t_start`, but the UI adds `t_start` to the session start time. Store `self._origin = self._clock()` in `start()`, and use `self._clock() - self._origin` for manual and voice turns.

Known limit: `THEM` times are stream time, which lags after Pause. Order is by turn ID, so only the shown time can differ.

### 6.7 Prompts

Add to each file in `prompts/`:

> Lines starting with `ME:` are what the user has already said aloud. Build on them. Do not repeat them or treat them as questions to answer.

Note: the Force answer hotkey reuses the last `THEM` turn ID, so a reply you gave after that turn is not in its context.

## 7. UI

### 7.1 `HoldButton` (`ui/footer.py`)

Do not use `pressed` / `released`: Qt emits `released` when the cursor slides off a held button.

```python
class HoldButton(QPushButton):
    hold_started = Signal()
    hold_ended = Signal()
    _holding = False

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and not self._holding:
            self._holding = True
            self.setDown(True)
            self.hold_started.emit()

    def mouseMoveEvent(self, e):
        pass

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.end_hold()

    def end_hold(self):
        if self._holding:
            self._holding = False
            self.setDown(False)
            self.hold_ended.emit()
```

Call `end_hold()` on `hideEvent`, Stop, session error, and when the window is deactivated.

### 7.2 Footer layout

- Order: Ask last line, 2, 3, Start, Type…, **Mic**, Pause, Stop.
- Fixed width 68 px. Paint the mic icon as `PauseButton` paints its icon.
- Lower the `ask_last_button` stretch from 5 to 3.
- Visible only while listening or paused. Disabled while transcribing and in demo mode.
- Keep it out of the `movable` tuple in `set_compact`, so it stays in the first row below 420 px.
- Tooltip: "Hold to record your reply".

| State | Button | Live transcript line |
|---|---|---|
| idle | mic icon | their partial text, as now |
| recording | red, `0:03` timer | "● Recording your voice, release to finish" |
| transcribing | dimmed | "Transcribing your reply…" |
| notice | mic icon | notice text for 2 s |

The voice text takes priority over their partial text. `_on_partial`, `_render_partial_coalesced` and `_render` all write `partial_label`, so route all three through one helper.

### 7.3 Heard list

- `TurnRow`: add `speaker`. `TurnListModel.apply` copies it and maps outcome `voice`.
- `TurnRowWidget` for `ME`: "You ·" before the text, primary color, tinted background. Ask and selection are supported just like `THEM` rows.
- Add `speaker` to `turns_key` in `_render`.
- `_default_typed_language` and `_language_for_turn_ids` support both `THEM` and `ME` rows.
- The bridge needs no new signal: `TurnCommitted` and `StatusChanged` are already bridged.

## 8. Errors

| Case | Behaviour |
|---|---|
| No mic, or device not found | Recoverable error with the device name |
| Mic blocked by Windows privacy settings | Error or "No sound", with a hint to check Settings → Privacy → Microphone |
| Mic removed while recording | Discard the clip, show error |
| Timeout or HTTP error | Show "Could not transcribe your reply" (no response body or key in logs) |
| Empty transcript | Notice "Nothing recognised" |
| Stop or Quit during a clip | Discard silently |
| Clear session during a clip | Discard silently |

No voice error may stop the listening session.

## 9. Privacy

- Session log record `voice_turn`: duration, backend, latency and `text`. `SessionLog` already strips `text` unless transcript logging is allowed.
- With Deepgram, your voice is sent to the cloud. Say this in the README.

## 10. Implementation order

1. Timestamp fix and its test.
2. Config, input devices, `MicRecorder`, `tools/record_mic.py`. Test with your headset.
3. Clip transcription and usage accounting.
4. `reserve_user_turn` / `commit_user_turn`, events, prompts.
5. `VoiceController`, session and runtime wiring.
6. Button, live line, row styling.
7. README and acceptance run.

## 11. Tests

Use fake audio sources, a fake HTTP opener and a fake model. No hardware or network.

| Area | Cases |
|---|---|
| Recorder | release before mic opens; `max_s` cut; tail kept; source stopped on cancel |
| Deepgram clip | URL and parameters for fixed and auto language; WAV header; timeout; empty result |
| Usage | clip seconds survive the next stream usage save |
| Whisper | clip uses the same executor; guard applied |
| Aggregator | `ME` never emits `QuestionDetected`; "Ask last" skips it; a later question has `ME:` in history; order kept when `THEM` speaks during transcription |
| Controller | too short; silent; reset drops a late result; stop during transcription |
| UI | slide-off keeps recording; hide ends the hold; `ME` row has no Ask; partial text does not overwrite recording status; mic stays in row one at 360 px |

## 12. Acceptance on Windows 10

1. With a headset, hold, speak one sentence in each of `en`, `pl`, `ru`, `uk` (language set to match), release. Each appears once as "You".
2. Ask their last line afterwards. The answer takes your reply into account.
3. Your speech never starts an answer by itself.
4. Loopback keeps transcribing while you hold the button. **[VERIFY]** with a Bluetooth headset, which may switch audio profile when the mic opens.
5. The Windows mic indicator is off when the button is not held.
6. Repeat steps 1–3 with `backend = "local"` and note the delay.
7. Twenty quick presses in a row leave no stuck state.

With speakers instead of a headset, the mic also picks up the other side. Document this in the README.
