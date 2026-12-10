# M3 — Local Speech-to-Text (VAD + faster-whisper)

**Product:** Meeting Copilot  
**Milestone:** M3 — Local STT  
**Source of truth:** `doc/meeting-copilot-plan.md`  
**Foundation:** `doc/spec/M0-python-application-skeleton.md`, `doc/spec/M1-audio.md` and the existing implementation  
**Target platform:** Windows 10 x64, CPU only  
**Python:** 3.11  
**Status:** Implementation specification for GitHub Copilot

---

## Start here: fix first, then build M3

**Increment 3.0 is blocking.** Do not start 3.1 until all three fixes below are done, reviewed and passing.

### Fix 1 — PortAudio status flags must not stop capture

**Problem:** `LoopbackAudioSource._callback` stores any non-zero `status` as `_callback_error`, and `frames()` then raises. A simple input overflow, likely while Whisper loads the CPU, ends the session.

**Required:**
- Count status flags in the callback and keep queuing the data. Log them outside the callback, rate limited.
- Raise `LoopbackError` only for real failures: an exception in the callback, or a stream that is no longer active while the source is still running.
- Check stream activity when no data arrives, so a removed device is not hidden by endless silence frames.

**Done when:** tests with a fake stream show that an overflow flag keeps capture running and is counted, and that an inactive stream raises an error.

### Fix 2 — WAV replay must yield and must not drift

**Problem:** with `real_time=False`, `WavFileSource.frames()` never yields to the asyncio loop. With `real_time=True`, every oversleep is carried into the next deadline.

**Required:**
- Fast mode calls `await asyncio.sleep(0)` periodically (at least every 50 frames).
- Real-time mode schedules frame `n` against `start + n * 20 ms`, including flushed frames.

**Done when:** a concurrent task makes progress during fast replay, and a test with a controlled clock shows no accumulated delay.

### Fix 3 — Remove the committed recording

**Problem:** `recordings/sample-fixed.wav` (14.8 s) was committed in `e597009`. The M1 Definition of Done excludes local recordings.

**Required (agent):**
- Add `recordings/` to `.gitignore`.
- Run `git rm --cached recordings/sample-fixed.wav`, which keeps the local file.

**Required (repository owner):** listen to the file. If it contains other people's voices, remove it from history too. Removing it in a new commit is not enough.

```powershell
# Run in a fresh clone, after backing up. Needs: pip install git-filter-repo
git filter-repo --invert-paths --path recordings/sample-fixed.wav
git remote add origin https://github.com/pavelsokolovan/meeting-copilot
git push --force --all
git push --force --tags
```

A history rewrite changes commit hashes. Delete or re-clone old copies. Forks and GitHub's cached views may keep the file; GitHub Support can purge cached data. The agent must **not** rewrite history or force-push.

**Done when:** the file is untracked, new recordings are ignored, and the owner has decided about history.

## Decisions adopted for M3

| Decision | Consequence |
|---|---|
| M2 (Deepgram) is deferred, so M3 introduces the `STTBackend` interface | Deepgram must later fit the interface without consumer changes; M4 waits for M2 |
| Models are downloaded only by an explicit setup command, never during a session | Runtime uses `local_files_only=True`; this narrows the plan's "download on first run" |
| `backend = "auto"` uses the local engine for now | `deepgram` gives a clear "not implemented" error; the config default stays `auto` |
| Latency target: p50 ≤ 3 s from end of speech to final text (p95 ≤ 5 s) | An **unproven estimate** derived from the plan's end-to-end target, until benchmarked on the target CPU |

---

## 1. Purpose

M3 turns canonical audio from M1 into final transcripts, fully on the local machine.

At the end of M3 a developer can:

1. download a Whisper model once, as an explicit setup step;
2. transcribe a WAV file with the network disconnected;
3. transcribe live system output (Zoom, Meet, YouTube) in the console in `pl`, `en`, `ru` or `uk`;
4. see `TranscriptFinal` events published on the EventBus;
5. benchmark Whisper models on their CPU and choose one from measured numbers.

## 2. Milestone order

M2 (Deepgram) is **deferred**, not cancelled. Only the local backend is implemented now.

Consequences:

- The `STTBackend` interface, planned for M2, is introduced here. It must be able to hold a Deepgram backend later without changes to consumers.
- M4 (STT manager and fallback) stays blocked until M2 exists.
- The closing line of the M1 spec, which names M2 as the next step, is superseded for ordering only.

## 3. Source-plan decisions to preserve

| Concern | Decision |
|---|---|
| Engine | `faster-whisper`, CPU, `compute_type="int8"` |
| Default model | `small` (multilingual); benchmark `base`, `medium`, `large-v3-turbo` |
| VAD | `webrtcvad-wheels`, mode 2 or 3, 20 ms frames |
| Segmentation | start after about 3 speech frames; end after 600–800 ms silence; 15 s cap; about 200 ms pre-roll |
| Languages | fixed per session: `pl`, `en`, `ru`, `uk`; no auto-detection |
| Decoding | `beam_size=1`, `temperature=0`, `condition_on_previous_text=False`, `vad_filter=False` |
| Threading | inference in a `ThreadPoolExecutor` with 1 worker; never blocks the asyncio loop |
| CPU use | `cpu_threads` about half the logical cores; slightly lowered process priority |
| Output | events on the existing EventBus; headless core |

## 4. Existing implementation: what M3 builds on

- `copilot.audio`: `AudioSource`, `LoopbackAudioSource`, `WavFileSource`, and 20 ms / 640-byte PCM16 mono frames at 16 kHz.
- `config.py`: `stt.backend`, `stt.language`, `stt.local.{model, compute_type, cpu_threads, vad_silence_ms, max_utterance_s}`. **No new configuration keys are needed.**
- `events.py`: `TranscriptPartial`, `TranscriptFinal`, `StatusChanged`, `ErrorEvent`. Do not change their fields.
- `event_bus.py`: synchronous and thread-safe. Handlers run on the publisher's thread.
- `python -m copilot` initializes and exits. M3 keeps this behavior.

Reuse these. Do not duplicate framing, resampling, configuration or logging.

## 5. Prerequisite fixes (Increment 3.0)

See **Start here** at the top of this document.

## 6. Scope

### Included

- `STTBackend` interface.
- Streaming VAD segmentation.
- faster-whisper backend with hallucination guard.
- Backend selection for the local path only.
- Audio-to-STT pump with bounded backlog.
- Model download, transcription and benchmark tools.
- Latency and real-time-factor measurement.
- Tests, README and dependency updates.

### Excluded

- Deepgram, WebSockets, API keys, `.env` loading.
- `stt/manager.py`, fallback rules, usage budget (M4).
- Pseudo-partials. The local backend emits no `TranscriptPartial` in M3.
- Question detection, merging of finals, context (M5).
- LLM (M6), UI and hotkeys (M7), session JSONL log (M8).
- Silero VAD, diarization, microphone capture, language auto-detection, GPU support.

## 7. Package structure and dependencies

```text
src/copilot/
  vad.py                  # frame classifier + utterance segmenter
  stt/
    __init__.py           # create_stt_backend(settings, event_bus)
    base.py               # STTBackend protocol
    whisper_backend.py    # model loading, queue, worker, events
    guard.py              # hallucination filters
    pump.py               # AudioSource -> STTBackend
tools/
  download_model.py
  transcribe.py
  bench_whisper.py
tests/
  test_vad.py
  stt/
    test_whisper_backend.py
    test_guard.py
    test_pump.py
    test_selection.py
```

Add an optional dependency group:

```toml
stt-local = [
    "faster-whisper>=1.2,<2",
    "webrtcvad-wheels>=2.0.14",
    "numpy>=2.0",
]
```

Windows install: `python -m pip install -e ".[dev,audio,stt-local]"`.

Importing `copilot`, running `python -m copilot` and running the M0/M1 tests must not import `faster_whisper`, `ctranslate2` or `webrtcvad`. Import them lazily.

## 8. Contracts

### 8.1 STTBackend

```python
class STTBackend(Protocol):
    name: str
    async def start(self, language: str) -> None: ...
    async def push(self, pcm16: bytes) -> None: ...
    async def stop(self) -> None: ...
```

- `start` loads the model (in the worker thread) and returns when ready. It may be called again after `stop`.
- `push` accepts one canonical 640-byte frame. Other lengths raise an error. It must return quickly and never wait for inference.
- `stop` flushes the open utterance, waits for queued transcriptions, publishes their results, then releases the worker. Safe to call twice.
- A separate abort path (used on Ctrl+C) discards queued utterances. A running inference cannot be interrupted and is allowed to finish.
- Results are published as events, not returned.

### 8.2 Backend selection

| `stt.backend` | M3 behavior |
|---|---|
| `local` | local backend |
| `auto` | local backend, with a `StatusChanged` detail saying Deepgram is not implemented yet |
| `deepgram` | clear error: not implemented; set `backend = "local"` |

Keep the default `auto` in `config.toml`, as in the plan.

### 8.3 Events

| Event | When |
|---|---|
| `StatusChanged("stt", "loading", …)` | model load begins |
| `StatusChanged("stt", "ready", …)` | detail: backend, model, compute type, language |
| `TranscriptFinal` | one per accepted utterance, in speech order |
| `StatusChanged("stt", "stopped", …)` | after stop |
| `ErrorEvent("stt", message, recoverable)` | one failed utterance or dropped backlog: `True`; model cannot load: `False` |

`t_start` and `t_end` are seconds of **stream time** since `start()` (pushed frame index × 0.02), excluding pre-roll and trailing silence. They are not wall-clock times. Document this in `events.py`.

Publish from the asyncio loop thread, not from the inference worker.

## 9. VAD and segmentation

Separate the per-frame decision from the state machine, so tests can inject a scripted classifier:

```python
class SpeechClassifier(Protocol):
    def is_speech(self, frame: bytes) -> bool: ...
```

The production classifier wraps `webrtcvad.Vad(2)` at 16 kHz. Mode, pre-roll and minimum length are named constants.

| Rule | Value |
|---|---|
| Start | 3 consecutive speech frames |
| Pre-roll | 10 frames (200 ms) before the triggering frames |
| End | `vad_silence_ms` of continuous non-speech (default 700) |
| Trailing silence kept | at most 200 ms |
| Hard cap | `max_utterance_s` (default 15) |
| Forced cut point | lowest-RMS frame in the last 2 s before the cap; the remainder starts the next utterance |
| End of stream | flush the open utterance |

A speech sound of only 1–2 frames must not start an utterance. No audio may be lost or duplicated at a forced cut. Silence is never sent to Whisper.

## 10. faster-whisper backend

### 10.1 Model loading

- `WhisperModel(model, device="cpu", compute_type=…, cpu_threads=…, local_files_only=True)`.
- `tools/download_model.py` is the only code that downloads a model (`--model`, default from config).
- A missing model produces an error that names the download command.
- Load at `start()`, before capture begins.

The plan mentions download on first run and also a download step in setup. M3 chooses the explicit step, so a session never starts a large download by surprise and offline behavior is predictable.

### 10.2 Transcription

- Convert PCM16 to `float32` in `[-1.0, 1.0]`.
- Call `transcribe(audio, language=…, task="transcribe", beam_size=1, temperature=0.0, condition_on_previous_text=False, vad_filter=False)`.
- `transcribe` returns a **lazy generator**. Consume it fully inside the worker thread; otherwise inference runs on the event loop.
- Join segment texts and normalize whitespace.

### 10.3 Backlog

- `push` runs only VAD and hands finished utterances to a bounded queue (3 waiting utterances).
- On overflow drop the **oldest** waiting utterance, count it and publish a recoverable `ErrorEvent`. For a live assistant, fresh speech matters more than complete history.
- File transcription must not drop: the pump waits for space instead (an explicit `lossless` option).

### 10.4 Hallucination guard (`guard.py`, pure functions)

Drop a result when any of these is true:

- speech span (first to last voiced frame) is under 0.4 s; check this before inference;
- text is empty or only punctuation;
- every segment has `no_speech_prob > 0.6`;
- the **whole** normalized text equals a blocklist entry.

Initial blocklist: `Thanks for watching`, `Napisy stworzone przez społeczność Amara.org`, `Продолжение следует`, `Субтитры сделал DimaTorzok`, `Дякую за перегляд`. Never match substrings, and do not list ordinary replies such as "Thank you".

Log the drop reason and duration, not the text.

## 11. Developer tools

### 11.1 Transcribe

```powershell
python tools/transcribe.py --wav .\recordings\sample.wav --language pl
python tools/transcribe.py --live --language en
```

- Exactly one of `--wav` or `--live`.
- Optional: `--config`, `--model`, `--language`; overrides apply to this run only.
- One line per final: `[t_start–t_end] (lang, latency) text`.
- WAV input runs lossless and fast by default; `--realtime` paces it like a live call.
- `--live` uses the configured loopback device and shows the same consent reminder as the recorder.
- Ctrl+C stops cleanly and exits with code 130. Configuration, device or model errors exit with 2.
- On Windows, live mode sets the process to below-normal priority.
- The tool subscribes to the EventBus; it does not read backend internals to get text.

Transcript text goes to the console only. It is **not** written to the application log.

### 11.2 Benchmark

```powershell
python tools/bench_whisper.py --models base,small --wav .\local\stt-samples\en.wav --language en --threads 2,4
```

- Segment the file once with the production VAD, then run every model and thread count on the same utterances.
- Report load time, p50 and p95 seconds per utterance, total real-time factor, logical core count.
- Judge by **seconds per utterance**. Whisper processes a padded 30 s window, so short utterances cost much more than their duration suggests.
- Only downloaded models are tested; others are reported as skipped.
- Record the chosen model and results in the README.

## 12. Latency and logging

Per utterance, with a monotonic clock:

- `t_speech_end`: arrival of the last voiced frame;
- `t_segment_closed`: VAD ends the utterance;
- `t_infer_start` and `t_final`.

Log durations only: VAD wait, queue wait, inference, and total `t_speech_end → t_final`.

**Working target (unproven estimate):** p50 ≤ 3 s and p95 ≤ 5 s from speech end to final text. This is derived from the plan's local end-to-end target (p50 ≤ 4 s, p95 ≤ 6 s) by leaving about 1 s for the LLM. It is a measured result to report, not an automated test. If it is missed, record the numbers and try `base` or a different thread count before changing the design.

Never log audio bytes or transcript text.

## 13. Testing

Automated tests use a scripted VAD and fake Whisper model. They require the
development/audio dependencies but do not require audio hardware, network
access or a downloaded Whisper model.

| Area | Cases |
|---|---|
| Segmenter | start threshold, pre-roll, silence end, trailing trim, forced cut with no lost samples, flush, timestamps |
| Backend | `push` does not block during slow inference, result order, backlog drop, lossless mode, stop drains, abort discards, double stop, restart |
| Errors | missing model, missing package, one failed inference does not end the session |
| Guard | each rule, all four languages, legitimate short sentences kept |
| Pump | WAV source to events, final utterance flushed at end of file, cancellation stops source and backend |
| Selection | `local`, `auto`, `deepgram` |
| Regression | Fixes 1 and 2; all existing tests; lazy imports |

Run the suites independently to identify regressions:

```powershell
# PortAudio status flags and inactive-stream detection
python -m pytest -q tests\audio\test_loopback.py

# Fast WAV event-loop fairness and fixed real-time deadlines
python -m pytest -q tests\audio\test_file_source.py

# VAD thresholds, pre-roll, silence trim, cut continuity and timestamps
python -m pytest -q tests\test_vad.py

# Backend guard, selection, queue/lifecycle, pump and lazy imports
python -m pytest -q tests\stt tests\test_stt_lazy_imports.py

# Full regression suite
python -m pytest -q
```

Real-model validation is a manual acceptance test below; normal automated
tests never download or load a real model.

### Manual Windows acceptance setup

Use Python 3.11 x64 on Windows 10, a permitted WAV sample for each language,
and an active system-output device for live tests. Obtain any required
participant consent before recording or capturing meeting audio. Keep samples
only in the ignored `local/stt-samples/` directory; do not commit samples or
transcripts. The Ukrainian sample may be named `ua.wav`; the CLI language
argument remains `uk`, the Ukrainian language code expected by Whisper. `ua`
is Ukraine's country code, not the STT language code.

From the repository root in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev,audio,stt-local]"
```

Download each model that will be tested while online. The default model is
`small`; `base` is needed for the benchmark example:

```powershell
python tools\download_model.py --model small
python tools\download_model.py --model base
```

After downloads, disconnect the network for tests M3-OFFLINE and M3-LANG-*.
The transcription backend uses `local_files_only=True`, so it must not try to
download a model during a session.

### Separate acceptance tests

Run each case separately and record its result, model, language, and any
diagnostic message. Do not save raw transcript output in the repository.

#### M3-START — Startup without loading STT dependencies

1. Run `python -m pytest -q tests\test_stt_lazy_imports.py tests\test_app_startup.py`.
2. Run `python -m copilot`.
3. Confirm both commands exit with code 0 and startup reports configuration
   and EventBus initialization.
4. Confirm the application starts without model files and without a live audio
   device.

**Pass:** startup succeeds; the guarded-import test confirms `faster_whisper`,
`ctranslate2` and `webrtcvad` were not imported.

#### M3-ERROR — Missing model gives actionable setup instructions

1. With the optional dependencies installed, choose a model name that has not
   been downloaded, for example `m3-model-not-downloaded`.
2. Run
   `python tools\transcribe.py --wav .\local\stt-samples\en.wav --model m3-model-not-downloaded --language en`.
3. Confirm the command exits with code 2.
4. Confirm the error names
   `python tools\download_model.py --model m3-model-not-downloaded`.
5. Confirm there is no traceback and no attempt to fetch the model.

**Pass:** failure is explicit, offline-safe and tells the operator how to
prepare the model.

#### M3-OFFLINE — WAV transcription with the network disconnected

1. Download `small` as described above, then disconnect Wi-Fi/Ethernet.
2. Run
   `python tools\transcribe.py --wav .\local\stt-samples\en.wav --model small --language en`.
3. Confirm it exits with code 0 and prints one final line for each accepted
   utterance in `[start–end] (language, latency) text` form.
4. Confirm there is no download attempt and no transcript text appears in the
   application log.
5. Repeat once with `--realtime`; confirm it completes while pacing the WAV
   source rather than replaying as fast as possible.

**Pass:** the same audio transcribes after network disconnection, with finals
delivered through the EventBus and no surprise model download.

#### M3-LANG-PL — Polish recognition

1. Use a permitted Polish WAV at
   `.\local\stt-samples\pl.wav`. It should contain clear speech, a question,
   and a pause; keep a private expected-text reference for comparison.
2. With the network disconnected, run
   `python tools\transcribe.py --wav .\local\stt-samples\pl.wav --model small --language pl`.
3. Confirm the final lines report `(pl, ...)`.
4. Compare the output with the expected text and record the main recognition
   errors without committing the transcript.

**Pass:** the tool completes offline and produces understandable Polish
finals; record accuracy issues as observations, not as a fabricated pass.

#### M3-LANG-EN — English recognition

1. Use a permitted English WAV at
   `.\local\stt-samples\en.wav` containing clear speech, a question and a pause.
2. Run
   `python tools\transcribe.py --wav .\local\stt-samples\en.wav --model small --language en`.
3. Confirm final lines report `(en, ...)`; compare with the private expected
   text and note the main errors.

**Pass:** the tool completes offline and produces understandable English
finals.

#### M3-LANG-RU — Russian recognition

1. Use a permitted Russian WAV at
   `.\local\stt-samples\ru.wav` containing clear speech, a question and a pause.
2. Run
   `python tools\transcribe.py --wav .\local\stt-samples\ru.wav --model small --language ru`.
3. Confirm final lines report `(ru, ...)`; compare with the private expected
   text and note the main errors.

**Pass:** the tool completes offline and produces understandable Russian
finals.

#### M3-LANG-UA — Ukrainian recognition

1. Use a permitted Ukrainian WAV at
   `.\local\stt-samples\ua.wav` containing clear speech, a question and a
   pause.
2. Run
   `python tools\transcribe.py --wav .\local\stt-samples\ua.wav --model small --language uk`.
3. Confirm final lines report `(uk, ...)`; compare with the private expected
   text and note the main errors.

**Pass:** the tool completes offline and produces understandable Ukrainian
finals.

#### M3-BENCH — Compare model and thread configurations

1. Ensure `base` and `small` are already downloaded and select one permitted,
   representative sample, such as `.\local\stt-samples\en.wav`.
2. Run
   `python tools\bench_whisper.py --models base,small --wav .\local\stt-samples\en.wav --language en --threads 2,4`.
3. Confirm the report lists logical cores, VAD utterance count, load time,
   p50/p95 seconds per utterance and total real-time factor for every model /
   thread pair.
4. Confirm any unavailable model is reported as skipped rather than
   downloading it.
5. Record the measured values and hardware in the README benchmark table.
   Choose a model/thread count from measured seconds per utterance and call
   smoothness; do not infer a result from model size alone.

**Pass:** all tested configurations use the same VAD utterances, no model is
downloaded by the benchmark, and results are recorded without claiming
measurements that were not run.

#### M3-LIVE — Live loopback smoke test

1. Confirm the configured Windows output device is the intended loopback
   device. Start a permitted audio/video sample with clear speech and pauses.
2. Run `python tools\transcribe.py --live --language en`.
3. Confirm the consent reminder and selected device are displayed.
4. Confirm final transcript lines appear after utterances; M3 does not emit
   pseudo-partials.
5. Confirm the call audio remains smooth. Check the console for recoverable
   dropped-utterance errors and the application log for rate-limited
   PortAudio status summaries; do not log transcript text.
6. Press Ctrl+C and confirm clean shutdown with exit code 130.

**Pass:** live audio produces finals without a crash, error messages are
visible when applicable, and stopping does not leave capture running.

#### M3-SOAK — Ten-minute live stability test

1. Use a permitted test call/sample and notify participants as required.
2. Start `python tools\transcribe.py --live --language en` and note the Python
   process working set at start.
3. Observe for 10 minutes. Check once per minute that capture continues,
   output audio remains smooth, and the process working set does not grow
   continuously without bound.
4. Note PortAudio status summaries, dropped callback blocks and dropped STT
   utterances. Treat drops as diagnostics to investigate, not as passing
   unnoticed.
5. Stop with Ctrl+C and confirm clean shutdown.

**Pass:** no crash, no continuing unbounded memory growth, smooth call audio,
and any dropped audio / utterances are visible and recorded.

#### M3-PRIVACY — Local artifacts and transcript logging

1. Run a transcription containing a distinctive phrase that is not sensitive.
2. Search the application log at
   `%LOCALAPPDATA%\MeetingCopilot\logs\meeting-copilot.log` for that phrase.
3. Run `git ls-files recordings local` and confirm no local samples,
   recordings, models or transcripts are tracked.
4. Run `git check-ignore .\recordings\sample.wav .\local\stt-samples\en.wav`
   and confirm both paths are ignored.

**Pass:** transcript text appears only in the console, and local audio / model
artifacts remain outside Git.

## 14. Increments

Implement one at a time. Each ends with passing tests and a review.

| Increment | Implement | Accepted when |
|---|---|---|
| 3.0 Prerequisites (blocking) | Fixes 1–3 at the top | their "Done when" criteria pass; existing tests stay green |
| 3.1 Segmentation | `vad.py`, `stt/base.py`, dependency group | segmenter tests pass with scripted VAD |
| 3.2 Backend | `whisper_backend.py`, `guard.py`, selection, `download_model.py` | backend tests pass with fake model; a downloaded model loads on Windows |
| 3.3 WAV transcription | `pump.py`, `transcribe.py --wav` | a WAV is transcribed with the network disconnected |
| 3.4 Live transcription | `--live`, priority, backlog diagnostics | live system audio produces finals; Ctrl+C is clean |
| 3.5 Benchmark and handover | `bench_whisper.py`, latency summary, README | real-time factor and latency recorded; manual acceptance passes |

## 15. Definition of Done

- [ ] Fixes 1–3 completed before other M3 work.
- [ ] All increments reviewed.
- [ ] The same WAV audio is transcribed offline (plan's M3 criterion).
- [ ] Measured real-time factor and per-utterance latency are recorded (plan's M3 criterion).
- [ ] All four languages manually checked on Windows 10.
- [ ] Inference never blocks capture or the event loop.
- [ ] Backlog is bounded and drops are visible.
- [ ] Automated tests pass without hardware, network or model.
- [ ] `python -m copilot` still starts and exits without STT dependencies.
- [ ] README matches actual commands.
- [ ] No models, transcripts or recordings tracked by Git.

## 16. Instructions for GitHub Copilot Agent

1. Read the plan, the M0 and M1 specs, this document and the current code.
2. Check Git status and run existing tests before changing anything. Preserve unrelated changes.
3. Present a short plan for **Increment 3.0 only**, then implement it.
4. Report files changed, commands run, test results, checks not performed and deviations.
5. Wait for approval before the next increment.
6. Verify `faster-whisper` and `webrtcvad` APIs against the installed versions.
7. Do not claim Windows or real-model verification that was not performed.
8. If this document conflicts with the plan, report the conflict and ask.
