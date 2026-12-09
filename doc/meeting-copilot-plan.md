# Meeting Copilot — Implementation Plan

Windows 10 desktop app that listens to the **other side** of a Zoom / Google Meet call, transcribes it live, detects questions, asks an LLM (Claude) for a short answer, and shows question + answer in a small always-on-top overlay.

---

## 1. Goals and constraints

| Item | Decision |
|---|---|
| Platform | Windows 10 (x64) |
| Hardware | **No NVIDIA GPU** → CPU-only local inference |
| Languages | Polish (`pl`), English (`en`), Russian (`ru`), Ukrainian (`uk`) |
| Priorities | Quick response, free/cheap technologies |
| Language / stack | Python 3.11, modular (`audio`, `stt`, `llm`, `ui`) |
| STT backends | **Deepgram** Nova-3 streaming (free $200 credit, lowest latency) + **faster-whisper** (free, offline, fallback) |
| LLM | Claude, fast Haiku-class model with streaming (model name configurable) |
| First UI | PySide6 (Qt) overlay; later optional Electron/Tauri UI |
| First use cases | Sales assistant, language helper |

### Non-goals for the MVP
- Speaker diarization of multiple remote speakers
- Recording/transcribing your own microphone (optional later)
- Mac/Linux support
- Installer/auto-update

### Target latency (question ends → first answer text visible)
- **Deepgram path:** p50 ≤ 2 s, p95 ≤ 3 s
- **Local faster-whisper path (CPU):** p50 ≤ 4 s, p95 ≤ 6 s

---

## 2. Architecture

```
┌────────────┐  PCM16 16 kHz   ┌─────────────┐   events    ┌──────────────┐
│  audio     │ ───────────────▶│  stt        │────────────▶│  core        │
│ WASAPI     │   frames (20ms) │ Deepgram /  │ partial/    │ orchestrator │
│ loopback   │                 │ faster-     │ final text  │ + EventBus   │
└────────────┘                 │ whisper     │             └──────┬───────┘
                               └─────────────┘                    │
                                      ▲ fallback manager          │ question
                                      │                           ▼
                               ┌─────────────┐             ┌──────────────┐
                               │ question    │◀────────────│  llm         │
                               │ detector    │  context    │ Claude stream│
                               └─────────────┘             └──────┬───────┘
                                                                  │ answer deltas
                                                                  ▼
                                                           ┌──────────────┐
                                                           │  ui (PySide6)│
                                                           │  overlay     │
                                                           └──────────────┘
```

### Key design rule: headless core + event bus
The core (audio → stt → detector → llm) runs **without any UI** and publishes typed events on an in-process **EventBus**. The PySide6 overlay is just one subscriber. Later, a **WebSocket bridge** can expose the same events to an Electron/Tauri UI with no changes to the core.

### Threading model
| Component | Runs in |
|---|---|
| Audio capture callback | PyAudio callback thread → pushes frames to a thread-safe queue |
| Core orchestrator, Deepgram WebSocket, Claude streaming | One background thread with an `asyncio` event loop |
| faster-whisper inference | `ThreadPoolExecutor` (1 worker, so it never blocks the loop) |
| UI | Qt main thread; receives events through Qt signals (thread-safe) |

### Events (dataclasses)
- `AudioLevel(rms)` — for a "listening" indicator
- `TranscriptPartial(text, lang, t)`
- `TranscriptFinal(text, lang, t_start, t_end)`
- `QuestionDetected(text, reason)`  (reason: `punctuation | keyword | manual | all`)
- `AnswerStarted(question_id)`, `AnswerDelta(question_id, text)`, `AnswerDone(question_id, timings)`
- `StatusChanged(component, state, detail)` — e.g. `stt: deepgram→local`
- `ErrorEvent(component, message, recoverable)`

---

## 3. Project structure

```
meeting-copilot/
├─ pyproject.toml            # or requirements.txt
├─ config.toml               # user config (no secrets)
├─ .env                      # secrets: DEEPGRAM_API_KEY, ANTHROPIC_API_KEY (gitignored)
├─ .gitignore
├─ README.md
├─ prompts/
│  ├─ sales.md
│  ├─ language_helper.md
│  ├─ interview_practice.md
│  └─ notes.md
├─ knowledge/                # optional user docs (FAQ, product sheet, CV) used as LLM context
├─ src/copilot/
│  ├─ __main__.py            # entry point
│  ├─ config.py              # load/validate config (pydantic)
│  ├─ events.py              # event dataclasses + EventBus
│  ├─ core.py                # orchestrator
│  ├─ audio/
│  │  ├─ base.py             # AudioSource interface
│  │  ├─ loopback.py         # WASAPI loopback (PyAudioWPatch)
│  │  ├─ file_source.py      # WAV replay source (testing)
│  │  └─ resample.py         # downmix + resample to 16 kHz mono PCM16
│  ├─ vad.py                 # streaming VAD (webrtcvad) for local STT segmentation
│  ├─ stt/
│  │  ├─ base.py             # STTBackend interface
│  │  ├─ deepgram_backend.py
│  │  ├─ whisper_backend.py
│  │  └─ manager.py          # backend selection + automatic fallback
│  ├─ detect/
│  │  └─ question.py         # question detector (pl/en/ru/uk)
│  ├─ llm/
│  │  ├─ client.py           # Anthropic streaming client
│  │  ├─ prompts.py          # mode prompts + context builder
│  │  └─ context.py          # rolling conversation context
│  ├─ ui/
│  │  ├─ overlay.py          # main overlay window
│  │  ├─ settings.py         # settings dialog
│  │  ├─ tray.py             # system tray
│  │  └─ hotkeys.py          # global hotkeys
│  ├─ bridge/
│  │  └─ ws_server.py        # (later) WebSocket bridge for Electron UI
│  └─ logging_utils.py       # session log (JSONL) + timing metrics
├─ tools/
│  ├─ list_devices.py
│  ├─ record_loopback.py     # record N seconds of system audio to WAV
│  ├─ bench_whisper.py       # model/CPU benchmark
│  └─ replay.py              # run full pipeline on a WAV file
└─ tests/
```

---

## 4. Module specifications

### 4.1 `audio` — system audio capture

- **Library:** `PyAudioWPatch` (PyAudio fork with WASAPI loopback support on Windows). Alternative: `soundcard`.
- **Source:** loopback of the **default output device** (what you hear from Zoom/Meet). Allow choosing another output device in settings.
- **Native format:** loopback gives the device's native rate/channels (typically 48 kHz stereo). Convert to **16 kHz, mono, PCM16** (`soxr` or `scipy.signal.resample_poly`).
- **Frame size:** 20–30 ms frames (320–480 samples at 16 kHz) into the pipeline; the Deepgram backend may batch to ~100 ms per WebSocket message.
- **Interface:**

```python
class AudioSource(Protocol):
    sample_rate: int  # 16000
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def frames(self) -> AsyncIterator[bytes]: ...   # PCM16 mono
```

- **Edge cases to handle:**
  - Output device changes (user plugs in headphones) → detect and re-open loopback.
  - Silence: WASAPI loopback may deliver no frames when nothing plays; feed silence frames to keep streaming backends alive.
  - Other system sounds (notifications, music) are captured too → document "mute other apps during calls".
- **Tools:** `tools/list_devices.py`, `tools/record_loopback.py` (to verify capture works before anything else).

### 4.2 `vad` — voice activity detection (for the local backend)
- MVP: `webrtcvad-wheels` (light, no PyTorch). Mode 2 or 3, 20 ms frames.
- Utterance segmentation: start on ~3 consecutive speech frames; end after **600–800 ms** of silence; hard cap **15 s** per utterance (force-cut at a low-energy point).
- Keep ~200 ms of pre-roll so the first syllable is not cut.
- Later upgrade option: Silero VAD (ONNX) for better accuracy.

### 4.3 `stt` — swappable speech-to-text

**Interface**

```python
class STTBackend(Protocol):
    name: str
    async def start(self, language: str) -> None: ...
    async def push(self, pcm16: bytes) -> None: ...
    async def stop(self) -> None: ...
    # emits TranscriptPartial / TranscriptFinal on the EventBus
```

**Deepgram backend (primary, lowest latency)**
- Raw WebSocket (`websockets` library) to `wss://api.deepgram.com/v1/listen`, header `Authorization: Token <key>`.
- Query parameters: `model=nova-3`, `language=<pl|en|ru|uk>`, `encoding=linear16`, `sample_rate=16000`, `channels=1`, `interim_results=true`, `endpointing=300`, `utterance_end_ms=1000`, `vad_events=true`, `smart_format=true`.
- Handle messages: `Results` (use `is_final` and `speech_final`), `UtteranceEnd`, errors.
- Send `KeepAlive` every ~8 s during silence; send `CloseStream` on stop.
- **Language:** set per session from the UI dropdown. The `multi` mode does **not** cover Polish or Ukrainian, so do not rely on it.
- Reconnect with exponential backoff (max 3 tries) before declaring the backend failed.
- Verify exact parameter names against Deepgram's current docs when implementing.

**faster-whisper backend (free, offline, fallback)**
- Package `faster-whisper`, CPU, `compute_type="int8"`.
- Default model: `small` (multilingual). Benchmark `base` (faster, less accurate) and `medium`/`large-v3-turbo` (slower; may be too slow on CPU) with `tools/bench_whisper.py` and pick by measured real-time factor.
- Utterance-based processing: `vad` produces a complete utterance → transcribe in the worker thread → emit `TranscriptFinal`.
- Recommended call settings: `beam_size=1`, `temperature=0`, `condition_on_previous_text=False`, `language=<fixed>`, `vad_filter=False` (already segmented).
- `cpu_threads` = about half of the logical cores, so Zoom/Meet keep enough CPU; lower the process priority slightly.
- **Hallucination guard:** drop results where the utterance is < 0.4 s, `no_speech_prob` is high, or text matches a small blocklist ("Thanks for watching", empty/punctuation-only, etc.).
- Optional: pseudo-partials by re-transcribing the growing buffer every ~1.5 s (costly; off by default).
- Model files download on first run (cache in `%USERPROFILE%\.cache\huggingface`); add a "Download model" step in setup so the first call isn't blocked.

**`stt/manager.py` — selection and fallback**
- Config: `backend = "auto" | "deepgram" | "local"`.
- `auto`: use Deepgram; switch to local when:
  - no `DEEPGRAM_API_KEY`,
  - WebSocket handshake fails with auth/payment errors (401/402/403) or repeated connection failures,
  - network is down,
  - local **usage budget** is exhausted (soft counter of streamed minutes vs. `deepgram_budget_minutes` in config; the exact remaining credit is only visible in the Deepgram console).
- On switch: emit `StatusChanged`, show a small banner in the UI ("Using local STT — higher latency"), continue seamlessly (the audio queue keeps flowing).
- Manual toggle in UI/hotkey to force local or cloud.
- Persist cumulative minutes used in a small JSON file.

### 4.4 `detect/question.py` — question detection
Goal: answer only when the other side actually asks something.

Triggers (any one, on a **final** utterance):
1. Ends with `?`
2. Starts with / contains a question word (lists per language):
   - **pl:** czy, jak, dlaczego, co, kto, gdzie, kiedy, ile, jaki/jaka/jakie, który, po co, proszę powiedzieć, może pan/pani
   - **en:** what, how, why, when, where, who, which, can/could/would you, do/does/did, is/are, tell me, walk me through
   - **ru:** что, как, почему, когда, где, кто, какой, сколько, зачем, можете, расскажите
   - **uk:** що, як, чому, коли, де, хто, який, скільки, навіщо, можете, розкажіть
3. Mode `answer_all` (optional): any utterance ≥ N words.
4. **Manual:** hotkey forces an answer for the last utterance(s).

Details:
- Merge consecutive finals within ~1.5 s into one question (long questions split by pauses).
- Cooldown: ignore new triggers while an answer is streaming unless the new question is clearly different; new question cancels the old answer.
- Unit-tested with a table of example sentences per language.

### 4.5 `llm` — Claude streaming
- Official `anthropic` SDK, **async streaming** (`messages.stream`).
- Model: a fast Haiku-class model, set in `config.toml` (`llm.model`), so it can be changed without code changes.
- `max_tokens` ≈ 300; request **2–4 short bullets, ~60 words max**, in the **language of the question**.
- **Context:**
  - System prompt = mode prompt (from `prompts/*.md`) + optional knowledge snippets from `knowledge/`.
  - Messages = last ~6 utterances labeled `THEM:` (and `ME:` if the mic is enabled later) + the current question.
- **Prompt caching** for the static prefix (mode prompt + knowledge) — it only takes effect above the provider's minimum cacheable length, so check the docs and measure.
- **Cancellation:** a new question or the Esc hotkey cancels the in-flight request task.
- Timeouts and retry once on transient errors; on failure show a clear message in the overlay.
- Buttons/hotkeys: *Shorter*, *Longer*, *Regenerate* re-use the same context with a modified instruction.
- Metrics: time to first token, total time, tokens.

**Mode prompts (starting points)**
- `sales.md` — concise, factual answers using the provided product knowledge; never invent numbers; say "not in my notes" when unknown.
- `language_helper.md` — the other person speaks a foreign language: give a short translation of the question + a natural suggested reply in the user's target language.
- `interview_practice.md` — for mock interviews and practice sessions.
- `notes.md` — no answers, only running key points and action items.

### 4.6 `ui` — PySide6 overlay
- Frameless, always-on-top, semi-transparent, draggable/resizable window; remembers position and size.
- Layout:
  - Header: status dot (listening / idle / error), STT backend badge (`Deepgram` / `Local`), mode dropdown, language dropdown (`pl/en/ru/uk`).
  - **HEARD** pane: live partial transcript; last detected question highlighted.
  - **ANSWER** pane: streaming text, large readable font (size adjustable).
  - Footer buttons: Pause, Regenerate, Shorter, Copy, Log.
- System tray icon: show/hide, pause, quit.
- Global hotkeys (`keyboard` or `pynput`): toggle overlay, force-answer last utterance, cancel answer, copy answer, pause listening.
- Settings dialog: audio output device, STT backend (`auto/deepgram/local`), Whisper model, Deepgram language, LLM model, mode, font size, opacity, API keys (stored via `keyring` / Windows Credential Manager, or `.env`).
- UI never blocks: all heavy work stays in the core thread; UI only handles events.

### 4.7 Logging and session log
- Structured app log (`logging`) with rotation.
- **Session log** (JSONL + optional Markdown export): timestamp, utterance, detected question, answer, backend used, timings.
- Latency metric per question: `t_speech_end → t_final → t_llm_first_token → t_ui_first_text`. Shown in a debug overlay and logged.
- Setting to disable logging transcripts entirely (privacy).

---

## 5. Configuration (`config.toml` example)

```toml
[audio]
output_device = "default"        # or exact device name
sample_rate = 16000

[stt]
backend = "auto"                 # auto | deepgram | local
language = "pl"                  # pl | en | ru | uk
deepgram_model = "nova-3"
deepgram_budget_minutes = 25000  # soft limit for auto-fallback (adjust to your plan)

[stt.local]
model = "small"
compute_type = "int8"
cpu_threads = 4
vad_silence_ms = 700
max_utterance_s = 15

[detect]
mode = "questions"               # questions | answer_all
merge_window_s = 1.5

[llm]
model = "claude-haiku-5-5"       # change as needed
max_tokens = 300
context_turns = 6
mode = "sales"                   # sales | language_helper | interview_practice | notes

[ui]
opacity = 0.9
font_size = 16
```

Secrets only in `.env` / keyring: `DEEPGRAM_API_KEY`, `ANTHROPIC_API_KEY`.

---

## 6. Dependencies

```
PyAudioWPatch        # WASAPI loopback
numpy
soxr                 # fast resampling (or scipy)
webrtcvad-wheels     # VAD for local STT
websockets           # Deepgram streaming
faster-whisper       # local STT (CPU)
anthropic            # Claude streaming
pydantic             # config validation
python-dotenv
keyring
PySide6              # UI
keyboard             # global hotkeys (or pynput)
pytest, pytest-asyncio
```

Dev setup on Windows 10:
1. Install Python 3.11 (x64), create a venv, `pip install -r requirements.txt`.
2. Create accounts: Deepgram (free $200 credit, no card needed at signup) and Anthropic API key.
3. Put keys in `.env`.
4. Run `python tools/list_devices.py` and `python tools/record_loopback.py` to verify capture.
5. Run `python tools/bench_whisper.py` to choose the local model for your CPU.

---

## 7. Milestones

| # | Milestone | Main tasks | Done when | Est. |
|---|---|---|---|---|
| M0 | Skeleton | Repo, venv, config loader, EventBus, logging, `.gitignore`, README | `python -m copilot` starts and logs | 0.5 d |
| M1 | Audio | Loopback capture, resample to 16 kHz mono, device picker, WAV recorder, WAV replay source | A recorded Zoom/YouTube sample plays back correctly from the WAV | 1 d |
| M2 | Deepgram STT | STT interface, Deepgram WebSocket backend, language param, keepalive, reconnect | Live console transcript in pl/en/ru/uk with partials and finals | 1 d |
| M3 | Local STT | VAD segmentation, faster-whisper backend, hallucination guard, benchmark tool | Same audio transcribed offline; measured real-time factor recorded | 1–1.5 d |
| M4 | STT manager | Auto-fallback rules, usage counter, manual switch, status events | Disconnecting internet / using a bad key switches to local without crash | 0.5 d |
| M5 | Questions + context | Question detector (4 languages), merge logic, rolling context | Unit tests pass on a sentence table; correct triggers on sample calls | 0.5 d |
| M6 | LLM | Claude streaming, mode prompts, cancellation, timings | Question in → streamed bullets out in the question's language | 0.5–1 d |
| M7 | UI overlay | PySide6 overlay, tray, hotkeys, settings, status badges | Full flow visible on screen during a real call | 1.5–2 d |
| M8 | Hardening | Session log, error handling, latency metrics, CPU tuning while Zoom runs, README | 1-hour call without crash; latency targets met | 1 d |
| M9 | Packaging (opt.) | PyInstaller build, first-run model download | Runs on a clean Win10 machine | 1 d |
| M10 | Electron UI (opt.) | WebSocket bridge, Electron/Tauri front-end reuse of events | New UI works with the unchanged core | 2–3 d |

Rough total for M0–M8: **about 1.5–2 weeks of part-time work**.

---

## 8. Testing strategy

- **Replay mode:** `tools/replay.py` feeds a WAV file through the full pipeline in real time — repeatable tests without a live call.
- **Test audio set:** short clips in pl/en/ru/uk with questions, pauses, noise, and two speakers; keep expected transcripts for WER spot-checks.
- **Unit tests:** question detector (per-language table), context builder, fallback rules (mock backends), config loading.
- **Fake backends:** a mock STT and mock LLM for UI testing without network.
- **Latency harness:** logs the 4 timestamps per question; produce p50/p95 after each test session.
- **Soak test:** 60-minute run with Zoom/Meet open, monitoring CPU, RAM, and dropped audio frames.

---

## 9. Performance tips (CPU-only)

- Use `int8` and a fixed language; avoid auto-detect for speed and accuracy.
- Never transcribe silence — VAD first.
- Limit `cpu_threads` so video calls stay smooth; test with Zoom running.
- Prefer the Deepgram path for live use; treat local mode as slower but private/free.
- Keep prompts short; the LLM should output at most a few bullets.
- Pre-load the Whisper model at startup (not at first question).

---

## 10. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Local transcription too slow on your CPU | Benchmark early (M3); use `base` or `small`; lower `max_utterance_s`; rely on Deepgram while credits last |
| Loopback also captures other system sounds | Mute other apps; allow device selection; later explore per-app capture |
| Wrong language selected → poor transcripts | Visible language dropdown; hotkey to switch; later add language detection |
| Whisper hallucinations on silence/noise | VAD, minimum length, `no_speech_prob` filter, blocklist |
| Credit runs out mid-call | Soft usage counter + automatic fallback to local |
| LLM invents facts | Prompt "use only provided notes; say when unknown"; show answers as suggestions |
| Latency creep | Always log per-stage timings; keep answers short |
| API keys leaked | `.env` + keyring, `.gitignore`, never log keys |
| Antivirus false positives on packaged exe | Ship as a Python app first; sign/exclude later |
| Cloud data retention | Be aware audio goes to Deepgram and text to Anthropic; use local STT for sensitive calls; allow disabling logs |

---

## 11. Privacy, consent and rules

- Recording or transcribing other people may require their consent; follow local law and the rules of the meeting platform and your organization.
- Do **not** use the tool where assistance is prohibited (proctored exams, interviews that forbid AI help, etc.). Suitable uses: your own sales calls, language practice, note-taking, and meetings where participants know and agree.
- Consider showing a visible "AI assistant active" notice in meetings where you use it.

---

## 12. Future ideas (after the MVP)

- Optional mic stream (`ME:` vs `THEM:`) for better context and automatic meeting notes
- Silero VAD, streaming-like partials for local Whisper
- Per-application audio capture
- Knowledge base search (embeddings) over product docs / CV
- Post-call summary and action items
- Electron/Tauri UI via the WebSocket bridge
- Alternative LLM providers behind the same `llm` interface

---

## 13. First week checklist

- [ ] Day 1: M0 + M1 (skeleton, loopback capture, WAV recorder)
- [ ] Day 2: M2 (Deepgram live transcript in console)
- [ ] Day 3: M3 (faster-whisper + benchmark)
- [ ] Day 4: M4 + M5 (fallback + question detection)
- [ ] Day 5: M6 (Claude streaming answers)
- [ ] Day 6–7: M7 (overlay UI) and first real-call test
