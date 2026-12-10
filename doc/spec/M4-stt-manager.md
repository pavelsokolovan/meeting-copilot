# M4 — STT Manager, Runtime Fallback and Usage Budget

**Product:** Meeting Copilot  
**Milestone:** M4 — STT manager  
**Source of truth:** `doc/meeting-copilot-plan.md`  
**Foundation:** current `main` implementation plus M0–M3 specifications in `doc/spec/`  
**Target platform:** Windows 10 x64  
**Python:** 3.11  
**Status:** Implementation specification for GitHub Copilot

---

## 1. Purpose

M0–M3 provide the application foundation, canonical audio pipeline, Deepgram streaming backend and local faster-whisper backend. M4 adds the runtime coordinator that owns backend selection and lifecycle.

At the end of M4, the existing audio source can feed one stable manager interface. In `auto` mode the manager prefers Deepgram when it is configured and usable, switches to local Whisper when cloud STT is unavailable or its configured usage budget is reached, and keeps the application alive. The caller continues pushing the same canonical frames and receives transcript/status/error events through the existing EventBus.

M4 is headless. It must not add question detection, LLM calls, UI, hotkeys or a new audio pipeline.

## 2. Source-plan decisions to preserve

The implementation plan defines:

- `stt.backend = "auto" | "deepgram" | "local"`;
- Deepgram as the preferred low-latency path and faster-whisper as the free/offline fallback;
- automatic local fallback when the Deepgram key is missing, cloud connection/authentication fails, the network is unavailable, or the configured Deepgram usage budget is exhausted;
- a manual local/cloud switch;
- a persisted cumulative usage counter in a small JSON file;
- `StatusChanged` on backend transitions, with the audio queue continuing to flow;
- one asyncio loop for the orchestrator and Deepgram; local inference remains in the existing worker thread.

The original plan calls the budget a soft usage limit. It is an application-side streamed-audio counter, **not** an authoritative reading of account credit or billing. The Deepgram console remains authoritative.

## 3. Current implementation inspected

M4 must extend rather than replace the current implementation:

| Existing item | Current behavior | M4 requirement |
|---|---|---|
| `STTBackend` in `stt/base.py` | `start(language)`, `push(pcm16)`, `stop()`; implementations also support `abort()` | Keep this provider contract stable |
| `WhisperBackend` | Local VAD, bounded utterance queue, worker-thread inference, final events | Reuse unchanged except for narrowly required lifecycle fixes |
| `DeepgramBackend` | Streaming WebSocket, reconnect attempts, bounded frame buffer, `streamed_seconds`, terminal failure state | Reuse; expose sent-audio usage to manager reliably |
| `create_stt_backend` in `stt/__init__.py` | One-time selection; `auto` chooses cloud only when key and cloud extra exist, otherwise local | Retain as a low-level factory or refactor behind manager; do not duplicate selection rules |
| `pump_audio` | Starts one backend, pushes frames, stops/aborts it | Add/use manager-compatible lifecycle without changing AudioSource contract |
| `StatusChanged`, `ErrorEvent` | Existing typed events | Reuse; do not rename or change fields |
| `get_deepgram_api_key` | Environment first, then config-adjacent `.env` | Reuse; never expose key in diagnostics |
| `SttSettings` | Contains backend, language, Deepgram model/URL/budget and local settings | Add only settings genuinely required by this milestone |

The current `auto` selection is startup-only. A failed Deepgram stream is not yet replaced by Whisper at runtime, and there is no persisted usage ledger. M4 implements those missing responsibilities.

## 4. Scope

### Included

1. An `STTManager` implementing the same `start/push/stop/abort` surface expected by the audio pump.
2. Runtime selection for `auto`, `deepgram` and `local`.
3. Runtime Deepgram-to-local fallback without terminating the audio pipeline.
4. Manual backend switching through a manager API (the UI/hotkey is a later milestone).
5. Persistent cumulative Deepgram streamed-audio usage.
6. Automatic fallback at the configured soft budget.
7. Status/error events that make selection, transition and failure observable.
8. Deterministic unit tests using fake backends, fake clocks and temporary usage files.
9. README updates describing behavior, storage, privacy and limitations.

### Explicitly excluded

- Question detection, utterance merging and rolling context (M5).
- Claude/Anthropic integration (M6).
- PySide6 controls, tray, settings dialog and global hotkeys (M7).
- A UI-specific toggle or banner; M4 publishes events only.
- Changing Deepgram or Whisper transcription algorithms, VAD thresholds or model defaults.
- Speaker diarization, microphone capture, new audio formats or a new queueing framework.
- Reading actual Deepgram account credit/billing from a provider API.
- Automatically retrying Deepgram indefinitely after switching to local.
- Changing the app entry point into a permanent event loop.

## 5. Design and public contract

Add `src/copilot/stt/manager.py` and keep provider implementations behind the existing `STTBackend` protocol.

Suggested public API (names may be adjusted to match repository conventions, but behavior is binding):

```python
class STTManager:
    async def start(self, language: str) -> None: ...
    async def push(self, pcm16: bytes) -> None: ...
    async def stop(self) -> None: ...
    async def abort(self) -> None: ...
    async def switch_backend(self, target: Literal["deepgram", "local"]) -> None: ...
    @property
    def active_backend(self) -> str | None: ...
```

The manager receives validated `SttSettings`, the existing `EventBus`, config path/key lookup dependencies as needed, and injectable backend factories/usage store/clock for tests. Do not make it depend on UI classes.

- `start(language)` resolves the configured mode and starts exactly one provider.
- `push(frame)` accepts the canonical 640-byte PCM16 frame and forwards it to the active provider.
- `stop()` gracefully drains/stops the active provider and persists final usage.
- `abort()` aborts the active provider, discards pending work according to the provider contract, and persists usage already sent.
- `switch_backend(target)` performs an explicit runtime transition while preserving the manager lifecycle.
- Calling `start` twice while active raises an actionable manager lifecycle error. `stop`/ `abort` when inactive are safe no-ops. Restart after a completed stop/abort is supported.

Only the manager owns provider selection and transition policy. Consumers should not inspect concrete backend classes or create their own fallback logic.

## 6. Selection policy

Apply the following policy at session start:

| Configured backend | Conditions | Selected provider |
|---|---|---|
| `local` | Always | Local Whisper |
| `deepgram` | Key and cloud extra available | Deepgram; setup/connection errors are surfaced, no silent fallback |
| `deepgram` | Key or cloud extra missing | Clear non-recoverable setup error |
| `auto` | Key and cloud extra available and usage below budget | Try Deepgram |
| `auto` | Key missing | Local Whisper |
| `auto` | Cloud extra missing | Local Whisper |
| `auto` | Persisted usage at/above budget | Local Whisper |
| `auto` | Deepgram startup/handshake/network failure | Start local Whisper |

The manager must use the existing secret lookup precedence. Never log the key, include it in an event, or include it in an exception.

If Deepgram fails during `start` in auto mode, clean up any partially initialized cloud backend before starting local. If local startup also fails (for example, the model is not downloaded), propagate a clear fatal STT error; do not claim that transcription is active.

For `deepgram` explicitly selected in config, preserve the current strict behavior: report failure to the caller rather than silently switching providers. This makes an explicit operator choice distinguishable from `auto`.

## 7. Runtime fallback and continuity

In `auto` mode, switch from Deepgram to local when any of these occurs:

- `push` reports a terminal `STTBackendError` after the Deepgram backend has exhausted its own bounded reconnect policy;
- the Deepgram receiver publishes/records a terminal failure and the next manager operation observes it;
- the cloud backend becomes unusable due to a network/connection failure;
- the usage budget is reached.

Do not fallback for ordinary recoverable diagnostics such as a dropped frame or a single malformed/unknown server message while the backend remains healthy. Do not fallback for invalid input frame size or a programming error.

### Transition sequence

Transitions must be serialized on the manager's asyncio loop (use an `asyncio.Lock` or equivalent):

1. Mark the manager as transitioning; reject no valid audio frame and do not create a second active provider.
2. Stop the Deepgram provider gracefully when possible so already-sent audio can produce final transcript events. On a terminal/broken connection, use its abort/cleanup path if graceful stop cannot complete.
3. Synchronize its final `streamed_seconds` delta into the usage ledger.
4. Construct and start the local backend. Model loading happens before the manager reports local as ready.
5. Set the active provider to local and publish a `StatusChanged` event describing the reason for the switch.
6. Continue forwarding subsequent frames to local.

The audio source and its canonical 20 ms frames remain unchanged. The pump must call the manager, not replace the source. Calls to `push` that arrive during a transition must be serialized and delivered in order after the new provider is ready; do not silently discard frames. Avoid an unbounded transition buffer. Since manager operations share one event loop, awaiting the transition lock is preferred over introducing a second queue.

If local startup fails, leave the manager in a clear failed/inactive state, publish a non-recoverable `ErrorEvent`, and propagate the failure. Never report a successful fallback when Whisper is not ready.

The manager must not automatically switch back to Deepgram mid-session. A future session in `auto` mode may select it again if the budget permits.

## 8. Manual switching

Expose `switch_backend("local")` and `switch_backend("deepgram")` on the manager.

- Switching to the already active provider is an idempotent no-op.
- Switching local → Deepgram requires a currently available key and cloud extra. If unavailable, keep local active and return/raise a clear error.
- Switching local → Deepgram explicitly is allowed even if the soft budget has been reached; publish a status detail that makes the manual budget override visible. The usage counter continues increasing. This is a deliberate manual override, not auto-mode behavior.
- Switching Deepgram → local is always allowed and should stop/flush the cloud backend gracefully where possible.
- A manual switch failure must not leave two active providers. Keep the old provider active if it is still healthy; otherwise transition to a failed state and report the failure.
- Preserve the configured language across switches.
- No UI, hotkey, CLI command or persistent preference change is required in M4. The API is the integration point for M7.

## 9. Deepgram usage ledger

### 9.1 Meaning of usage

Count **audio seconds actually sent to Deepgram**, including silence frames, not wall-clock session duration and not merely frames offered to `push`. The current Deepgram backend exposes `streamed_seconds` based on successfully sent 20 ms frames. Reuse this metric.

The persisted value is cumulative for this local installation and does not reset at process start or at a new meeting. It is a soft guardrail against the configured `stt.deepgram_budget_minutes`.

### 9.2 Storage

Persist a small JSON document outside the repository, under the application's per-user data directory. On Windows prefer `%LOCALAPPDATA%\\MeetingCopilot\\deepgram-usage.json`; provide a deterministic platform-neutral fallback for tests/non-Windows development. Allow the path to be injected in tests.

Suggested shape:

```json
{
  "schema_version": 1,
  "total_streamed_seconds": 1234.56,
  "updated_at": "2026-12-10T12:34:56Z"
}
```

Requirements:

- Missing file means zero usage.
- Validate schema version and non-negative finite numeric usage.
- Write atomically: create a temporary sibling file, flush/close it, then replace the target with `Path.replace` (or equivalent).
- Create the parent directory when needed.
- Never store API keys, transcripts, audio or meeting metadata.
- Persist frequently enough that a process crash cannot lose more than a small amount of recently sent audio. Prefer syncing the delta from `DeepgramBackend.streamed_seconds` after each `push` and at every lifecycle/transition boundary; do not add a polling thread.
- Avoid double counting: maintain a per-backend-session last-seen streamed-seconds value and add only positive deltas. Reset that baseline for each new Deepgram backend session.
- A corrupt/unsupported ledger must not silently reset usage to zero. In auto mode fail closed to local and publish a recoverable diagnostic; explicit Deepgram selection must report that the usage ledger cannot be trusted. Document the repair/reset procedure without automatically deleting the file.
- The configured budget is in minutes; compare `total_streamed_seconds >= deepgram_budget_minutes * 60`.

### 9.3 Budget behavior

When auto mode reaches the budget during a live session, finish accounting for the frames already sent, gracefully stop Deepgram, then start local Whisper. The next frame is sent to local. Publish the transition reason and current usage/budget in human-readable units (minutes); do not expose credentials.

The limit is approximate at frame/batch boundaries and must be described as a soft budget. The Deepgram console is the source of truth for billing/credit.

## 10. Events and diagnostics

Reuse the existing event dataclasses and do not change their fields.

Recommended status states/details:

| Situation | Event |
|---|---|
| Initial resolution | `StatusChanged("stt", "selected", "backend=…; reason=…")` |
| Provider startup | Preserve provider's existing `connecting/loading` and `ready` events |
| Cloud → local transition begins | `StatusChanged("stt", "switching", "from=deepgram; to=local; reason=…")` |
| Transition completed | `StatusChanged("stt", "ready", "backend=local; reason=…")` (or a distinct `switched` state if consistent) |
| Transition failure | `ErrorEvent("stt", safe_message, recoverable=False)` and failed status |
| Normal stop | Preserve provider stopped event; manager may publish final manager state |

Do not publish duplicate status events merely to mirror every provider event. Ensure observers can identify the active provider and the reason for fallback.

Error classification:

- Authentication/authorization/payment failures (HTTP 401/402/403), exhausted retries, DNS/network outage and terminal socket failures: auto fallback.
- Missing key/cloud dependency: local selection in auto; explicit cloud request fails clearly.
- Missing local dependency/model: fatal when local is selected or fallback is attempted.
- Recoverable queue-overflow and per-message diagnostics: do not trigger fallback unless provider declares itself terminal.
- Invalid configuration/frame size and unexpected programming exceptions: propagate; do not disguise them as network failure.

Messages/details must be concise and safe. Never include API keys, authorization headers, raw WebSocket payloads or transcript/audio content.

## 11. Configuration

Keep existing keys and defaults unless implementation proves a specific gap:

```toml
[stt]
backend = "auto"                 # auto | deepgram | local
language = "pl"                  # pl | en | ru | uk
deepgram_model = "nova-3"
deepgram_url = "wss://api.eu.deepgram.com/v1/listen"
deepgram_budget_minutes = 25000

[stt.local]
model = "small"
compute_type = "int8"
cpu_threads = 4
vad_silence_ms = 700
max_utterance_s = 15
```

The current configuration model already validates a positive integer budget. Do not add a second budget setting or silently change the existing default. If a separate persistence-path setting is proposed, justify it; default storage should be in the per-user data directory and injectable for tests.

## 12. Developer integration

The current `tools/transcribe.py` selects a backend directly and runs `pump_audio`. M4 should route normal `--backend auto` execution through the manager so the feature can be exercised before the UI exists.

- Keep `--backend local` and `--backend deepgram` behavior explicit and predictable.
- If the CLI permits overriding configured backend, preserve that override when constructing manager settings.
- Print the selected/active provider and transition messages from status events, but never print credentials.
- Keep transcript text in the console only, not application logs or usage JSON.
- Keep WAV replay deterministic. Do not silently drop frames during provider transitions; preserve lossless WAV behavior if the existing tool offers it.
- Do not turn normal `python -m copilot` startup into a long-running audio session.

README must explain auto selection, fallback conditions, manual API availability (no UI yet), usage ledger location, soft-budget semantics, how to install both STT extras, and that Deepgram receives captured system audio when active.

## 13. Testing strategy

All automated tests must run without a real API key, network, audio device or downloaded Whisper model. Use fake implementations of the existing backend protocol and temporary paths.

| Area | Required cases |
|---|---|
| Usage store | missing file = zero; valid read/write; cumulative across instances; atomic replacement; invalid JSON; unsupported schema; negative/NaN/infinite values; filesystem write error |
| Accounting | counts sent seconds only; includes silence; delta synchronization does not double count; new provider session resets baseline; stop/abort/transition flush final delta |
| Initial selection | all three config modes; auto without key; auto without cloud extra; auto at/over budget; explicit Deepgram missing key/extra; explicit local |
| Startup fallback | Deepgram connect/auth/network failure in auto starts local; failed partial cloud startup is cleaned up; local startup failure is fatal and visible |
| Runtime fallback | terminal Deepgram failure observed on push switches to local; next frame is delivered exactly once; no duplicate/lost frames at transition; recoverable non-terminal error does not switch |
| Budget fallback | budget reached mid-session switches to local; exact boundary and one-frame-over boundary; no more cloud frames after transition; persisted usage causes next session auto to start local |
| Manual switch | local → cloud; cloud → local; same backend no-op; unavailable cloud leaves local active; manual over-budget override is visible; failure does not leave two active providers |
| Lifecycle | start twice; stop twice; abort; restart; provider cleanup on cancellation; lock serializes concurrent switch/push requests |
| Events/privacy | selection and switch reasons published; safe errors; no key, transcript or audio in logs/events/ledger |
| Regression | existing M0–M3 tests remain green; lazy imports remain intact; `python -m copilot` still starts without optional STT dependencies |

Run focused and full tests:

```powershell
python -m pytest -q tests\\stt
python -m pytest -q
python -m copilot
```

Do not require a live Deepgram service for automated tests. Keep live acceptance separate.

## 14. Manual Windows acceptance

Use Python 3.11 x64 on Windows 10, an already downloaded local Whisper model, an active output device, and a permitted test audio source. Obtain any participant consent required by local law, organizational policy and meeting-platform rules.

| ID | Procedure | Pass condition |
|---|---|---|
| M4-START | Run the existing full test suite and `python -m copilot` | Tests pass; normal startup remains headless and exits successfully |
| M4-AUTO-NOKEY | Remove/unset `DEEPGRAM_API_KEY`; run live transcription with `backend=auto` | Local backend starts and reports why it was selected |
| M4-AUTO-CLOUD | Configure a valid key and both extras; run a permitted live sample | Deepgram selected; partial/final events continue to appear |
| M4-BADKEY | Use a deliberately invalid key with `backend=auto` | Cloud startup rejects it; local starts without process crash; key is never printed |
| M4-NETWORK | During an auto session, interrupt network long enough for Deepgram's bounded retries to fail | Manager switches to local; capture/transcription continues after local model is ready |
| M4-BUDGET | In a temporary test config set a very small budget; run a session that crosses it | Deepgram stops at the soft limit; local receives subsequent frames |
| M4-PERSIST | Stop and restart with the same usage file | Counter is cumulative; auto chooses local if budget is already reached |
| M4-MANUAL | Exercise manager API in a small test harness to switch local/cloud and back | One provider active at a time; status events explain transitions |
| M4-PRIVACY | Search application logs and usage JSON after a sample session | No key, audio bytes, transcript text or meeting content present |

Record actual results, OS/Python version, backend, model and usage values. Do not claim a Windows/network/manual acceptance pass based only on unit tests.

## 15. Agile implementation increments

Implement one increment at a time. Each increment must be runnable/testable and independently reviewable. Do not implement all M4 work in one pass.

| Increment | Implement | Acceptance / visible progress |
|---|---|---|
| 4.0 — Baseline and contract | Run current tests; inspect actual provider lifecycle/error semantics; agree manager API and usage-store schema; add focused tests/fakes where useful | Existing suite green; no production behavior change |
| 4.1 — Usage ledger | Add JSON usage store with atomic persistence and validation; unit tests | A small test/helper can read cumulative seconds from a temporary ledger; no provider switching yet |
| 4.2 — Manager and initial selection | Add manager wrapper, factory injection, initial `auto/deepgram/local` selection and lifecycle delegation | Fake-backend tests prove selection; CLI reports selected provider |
| 4.3 — Runtime fallback | Serialize transitions; handle Deepgram terminal failures; preserve frame flow; start local and publish events | Fake failure mid-stream switches to local; following frames arrive once |
| 4.4 — Budget and manual switching | Account actual sent seconds; auto budget fallback; public manual switch API | Tiny test budget triggers visible switch; manual local/cloud toggle works in test harness |
| 4.5 — CLI integration and handover | Route `tools/transcribe.py` through manager; README; Windows acceptance | Live network-loss/bad-key test switches to local without crash; full regression suite green |

At the end of each increment, report changed files, commands run, test results, checks not performed and deviations. Stop for review/approval before the next increment.

## 16. Definition of Done

- [ ] `STTManager` is the single orchestration boundary for STT provider lifecycle.
- [ ] `auto` prefers Deepgram when configured/available and uses local for missing key/extra, terminal cloud failure or exhausted soft budget.
- [ ] Explicit `deepgram` does not silently fall back.
- [ ] Explicit manual switching is available through the manager API.
- [ ] Usage counts successfully streamed Deepgram audio seconds and persists across sessions.
- [ ] Budget transition does not crash the app or silently lose/reorder valid input frames.
- [ ] Exactly one provider is active at a time.
- [ ] Status/error events describe selection and transitions without leaking secrets/content.
- [ ] Automated tests pass without network, credentials, audio hardware or downloaded models.
- [ ] Existing M0–M3 tests and lazy-import guarantees remain green.
- [ ] README and CLI describe actual behavior accurately.
- [ ] Windows acceptance results are recorded honestly; unperformed checks are not marked passed.

## 17. Instructions for GitHub Copilot Agent

1. Read the original plan, M0, M1, M2 and M3 specifications, this document, README and the current implementation before coding.
2. Inspect Git status and run the complete existing test suite before changes. Preserve unrelated work.
3. Check current Deepgram backend lifecycle and exact installed WebSocket API. Do not infer terminal state from arbitrary recoverable `ErrorEvent` messages.
4. Present a short implementation plan for **Increment 4.0 only**, including files and verification commands.
5. Implement Increment 4.0 only. Do not proceed to 4.1 without explicit approval.
6. For later increments, keep each change small, tested and reviewable; update README alongside behavior changes.
7. Keep optional provider dependencies lazy. `import copilot`, `python -m copilot` and hardware-independent tests must not require `websockets`, `faster_whisper`, `ctranslate2`, `webrtcvad`, audio hardware or credentials.
8. Never ask for an API key in chat or commit credentials, audio, transcripts, model files or local usage data.
9. Report exact commands, test counts/results, Windows/manual checks not performed, deviations and unresolved issues.
10. If the original plan, an earlier spec and the current code conflict, identify the exact conflict and ask rather than silently changing product architecture.

---

## 18. Handover

M4 is complete when the same audio pipeline can be driven through one manager that transparently coordinates Deepgram and local Whisper, keeps a durable soft usage counter, supports explicit operator switching, and survives cloud failure without a process crash. The next milestone (M5) can then consume transcript events without knowing which STT provider produced them.
