# M2 — Cloud Speech-to-Text (Deepgram streaming)

**Product:** Meeting Copilot  
**Milestone:** M2 — Deepgram STT  
**Source of truth:** `doc/meeting-copilot-plan.md`  
**Foundation:** the M0, M1 and M3 specs in `doc/spec/` and the code at commit `f3f276f`  
**Target platform:** Windows 10 x64  
**Python:** 3.11  
**Status:** Implementation specification for GitHub Copilot

---

## 1. Purpose

Local Whisper (M3) is too slow for live use on the target CPU. M2 adds Deepgram Nova-3 streaming as the low-latency backend behind the existing `STTBackend` interface.

At the end of M2 a developer can:

1. put `DEEPGRAM_API_KEY` in `.env`;
2. see live partial and final transcripts of system audio in `pl`, `en`, `ru` or `uk`;
3. replay a WAV file through Deepgram at real-time pace;
4. receive the same `TranscriptPartial` / `TranscriptFinal` events that later milestones consume;
5. compare measured Deepgram and local latency on the same sample.

## 2. Decisions

M2 is built after M3. This supersedes the "deepgram is not implemented" and "auto = local" behavior in the M3 spec.

| Decision | Detail |
|---|---|
| Transport | Raw WebSocket with `websockets`, as in the plan. No Deepgram SDK |
| Model and language | `stt.deepgram_model` (`nova-3`) with a fixed `stt.language` |
| `auto` | Chooses once at startup: Deepgram if a key exists and the cloud extra is installed, else local |
| Runtime fallback to local | **M4**, not M2 |
| Usage budget and persisted counter | **M4**. M2 only counts and logs streamed seconds |

### Differences from the plan (owner to confirm)

| Plan says | M2 does | Reason |
|---|---|---|
| `KeepAlive` every ~8 s | Every 4 s without audio | Deepgram docs ask for 3–5 s; the connection times out at 10 s |
| `wss://api.deepgram.com` | Default `wss://api.eu.deepgram.com` | Same key and price; processing stays in the EU and should be closer to Poland |
| Nothing about model training | Send `mip_opt_out=true` | By default Deepgram retains audio to improve its models |
| `multi` does not cover Polish or Ukrainian | Still use a fixed language | The statement is outdated: `multi` now lists both. A fixed language is cheaper and the session language is known |

## 3. Existing implementation: what M2 builds on

| Item | State | M2 action |
|---|---|---|
| `stt/base.py` `STTBackend`, `STTBackendError` | `start`, `push`, `stop` | Reuse unchanged |
| `stt/__init__.py` `create_stt_backend` | Returns `WhisperBackend`; rejects `deepgram` | Extend selection; return type becomes `STTBackend` |
| `stt/pump.py` `pump_audio` | Calls `abort()` and `push_lossless()` if present | No change. Deepgram implements `abort`, not `push_lossless` |
| `audio/` sources | 20 ms / 640-byte frames; loopback emits silence frames | No change |
| `events.py` | `TranscriptPartial(text, lang, t)`, `TranscriptFinal(text, lang, t_start, t_end)` | Do not change fields |
| `config.py` | `extra="forbid"` | Add one optional key (§6) |
| `tools/transcribe.py` | Prints finals only; WAV runs fast and lossless | Extend (§11) |
| `.env.example`, `.gitignore` | Already cover `DEEPGRAM_API_KEY` and `.env` | No change |
| `python -m copilot` | Initializes and exits | Keep |

## 4. Scope

**Included:** Deepgram backend, message-to-event mapping, key loading, backend selection, keepalive, reconnect, error handling, latency measurement, tool updates, tests, README.

**Excluded:** `stt/manager.py` and fallback (M4), usage budget file (M4), question detection and merging of finals (M5), LLM (M6), UI, keyring and settings dialog (M7), diarization, microphone capture, `multi` mode, keyterm prompting, Flux models, packaging.

## 5. Package structure and dependencies

```text
src/copilot/
  secrets.py                 # key lookup
  stt/
    __init__.py              # selection
    deepgram_backend.py      # connection, sender, receiver, lifecycle
    deepgram_messages.py     # pure: JSON messages -> transcript actions
tests/
  test_secrets.py
  stt/
    test_deepgram_messages.py
    test_deepgram_backend.py
    test_selection.py        # update
```

```toml
stt-cloud = [
    "websockets>=14,<18",
    "python-dotenv>=1.0",
]
```

Install: `python -m pip install -e ".[dev,audio,stt-local,stt-cloud]"`.

`import copilot`, `import copilot.stt` and `python -m copilot` must not import `websockets` or `dotenv`. Extend `tests/test_stt_lazy_imports.py`.

## 6. Configuration and secrets

Add to `SttSettings`, with a default so existing config files stay valid:

```toml
[stt]
deepgram_url = "wss://api.eu.deepgram.com/v1/listen"
```

The value must start with `wss://`, so the key is never sent unencrypted.

**Key lookup:** the `DEEPGRAM_API_KEY` environment variable first, then `.env` in the config file's directory. Read with `dotenv_values`; do not modify `os.environ`. A blank value means missing.

The key never appears in logs, events, exceptions, `repr` output or the URL. Do not enable DEBUG logging for `websockets`, because it prints request headers.

## 7. Backend selection

| `stt.backend` | Key and extra present | Key or extra missing |
|---|---|---|
| `local` | local | local |
| `deepgram` | Deepgram | `STTSelectionError` naming what is missing |
| `auto` | Deepgram | local, with `StatusChanged("stt", "selected", <reason>)` |

In M2, `auto` with a key but no network or a rejected key **fails with a clear error**. It does not switch to local. The workaround is `backend = "local"`.

## 8. Backend contract

`DeepgramBackend.name == "deepgram"`. The constructor accepts an injectable connector, clock and sleep function for tests.

| Method | Behavior |
|---|---|
| `start(language)` | Validate language, connect (§9, §10), start sender and receiver tasks, return when open. May be called again after `stop` |
| `push(frame)` | Accept exactly 640 bytes. Add to a bounded buffer and return. Never wait for the network |
| `stop()` | Send remaining audio, send `{"type":"CloseStream"}`, read until the server closes (5 s limit), flush any pending final. Safe to call twice |
| `abort()` | Cancel tasks and close the socket without waiting for results |

After a terminal failure, `push` raises `STTBackendError`; `stop` and `abort` still clean up without raising.

Publish all events from the asyncio loop thread.

## 9. Streaming protocol

Header: `Authorization: Token <key>`.

| Query parameter | Value |
|---|---|
| `model` | `stt.deepgram_model` |
| `language` | `pl`, `en`, `ru` or `uk` (never `ua`) |
| `encoding`, `sample_rate`, `channels` | `linear16`, `16000`, `1` |
| `interim_results` | `true` |
| `endpointing` | `300` |
| `utterance_end_ms` | `1000` |
| `vad_events` | `true` |
| `smart_format`, `punctuate` | `true`, `true` (M5 relies on `?`) |
| `mip_opt_out` | `true` |

**Sending**

- Batch 5 frames (100 ms, 3200 bytes) per binary message. Send a partial batch after 100 ms, and on stop.
- Send silence frames too. Endpointing needs them. Assume all sent audio is billed.
- If nothing was sent for 4 s, send `{"type":"KeepAlive"}` as a **text** message. Never send an empty binary message.
- The buffer holds at most 10 s (500 frames). On overflow drop the oldest, count it, and publish a rate-limited recoverable `ErrorEvent`.
- Use `ping_interval=5`, `ping_timeout=5` so a dead network is noticed quickly.

**Receiving**

| Message | Action |
|---|---|
| `Results` | See §9.1 |
| `UtteranceEnd` | Emit the pending final, if any |
| `SpeechStarted` | Ignore |
| `Metadata` | Log `request_id` and duration |
| `Error` | Log type and variant only (it may echo content); publish a recoverable `ErrorEvent` |
| Unknown or invalid JSON | Count, log without the body, continue |

### 9.1 Building utterances (`deepgram_messages.py`)

Deepgram splits one utterance into several finalized segments. Keep a buffer of finalized segments.

1. `is_final=false`: publish `TranscriptPartial` with **buffer + interim text**. A consumer replaces the previous partial, never appends.
2. `is_final=true`: add a non-empty segment to the buffer.
3. `speech_final=true` (even with empty text): emit one `TranscriptFinal` from the buffer and clear it.
4. `UtteranceEnd`: same as 3. With an empty buffer do nothing, which prevents duplicates.
5. If the buffer covers 15 s or more, emit it, so noise cannot hold a final back.
6. On stop, reconnect or failure, emit what is in the buffer.

Never publish empty text. Normalize whitespace. Do not apply the Whisper hallucination guard.

**Timestamps** use the M3 meaning: seconds of stream time since `start()` (pushed frame index × 0.02).

- `t_start`: start of the first word in the buffer; `t_end`: end of the last word.
- `TranscriptPartial.t`: end of the audio covered by that result. Document this in `events.py`.
- Deepgram times restart on each connection. Map them back to pushed frame indexes, including across reconnects and dropped frames. `KeepAlive` messages do not advance Deepgram time.

## 10. Errors and reconnect

| Failure | Retry | Result |
|---|---|---|
| HTTP 401 / 403 | No | "Deepgram rejected the API key" |
| HTTP 402 | No | "Deepgram credit exhausted" |
| HTTP 400, close 1008 | No | Configuration or audio-format error |
| HTTP 429, 5xx, network error, timeout, close 1011, unexpected close | Yes | Backoff 0.5, 1, 2 s |

- Open timeout is 10 s. The same rules apply to the first connection and reconnects.
- At most 3 retries. Reset the counter after 60 s of stable connection.
- While reconnecting, `push` keeps buffering (10 s limit). Send the buffered audio first on the new connection.
- Finalized text is kept. Unfinalized interim text may be lost; log that a gap occurred.
- Terminal failure: `ErrorEvent("stt", …, recoverable=False)`, then `StatusChanged("stt", "failed", …)`.
- Log the `dg-request-id` and `dg-error` response headers when present.

**Status states:** `connecting`, `ready` (backend, model, language, host), `reconnecting` (attempt number), `stopped` (streamed seconds, dropped frames), `failed`.

## 11. Developer tool (`tools/transcribe.py`)

```powershell
python tools/transcribe.py --live --backend deepgram --language en
python tools/transcribe.py --wav .\local\stt-samples\pl.wav --backend deepgram --language pl
```

- New `--backend local|deepgram|auto`, overriding the config for this run.
- Print the resolved backend at startup. For Deepgram also print: "Audio is sent to Deepgram (cloud)."
- Print partials as `~ (lang) text`, only when the text changes. `--no-partials` hides them.
- Keep the existing final line format.
- With Deepgram, WAV input is always paced in real time; say so on screen. Local behavior is unchanged.
- `--model` applies to local only; using it with Deepgram is an argument error.
- Exit codes: 0 success, 2 configuration, key, connection or terminal STT error (including one during `stop`), 130 Ctrl+C.
- Transcript text goes to the console only.

## 12. Latency, usage and privacy

**Latency** is measured from the arrival in `push` of the frame at the last word's end to the publication of `TranscriptFinal`. Keep arrival times for the last 60 s. Call `latency_callback` before publishing, as the local backend does.

**Working target (unproven estimate):** p50 ≤ 1 s, p95 ≤ 2 s. It leaves about 1 s of the plan's end-to-end target (p50 ≤ 2 s, p95 ≤ 3 s) for the LLM. Record measured values; this is not an automated test.

**Usage:** expose `streamed_seconds` (audio actually sent, including silence) and log it at stop. The console at Deepgram remains the authority on credit.

**Privacy:** never log audio, transcript text, raw server messages or the key. The README must state that Deepgram mode sends all captured system audio to a third party, including other apps' sounds, and that participant consent may be required.

## 13. Testing

Automated tests use a fake connection and a controlled clock. They need no key, network or audio device.

| Area | Cases |
|---|---|
| Messages | partial replaces; multi-segment utterance; `speech_final` with empty text; `UtteranceEnd` without duplicate; 15 s cap; Cyrillic and Polish text |
| Protocol | URL parameters, auth header, 100 ms batching, KeepAlive timing, CloseStream on stop |
| Lifecycle | `push` does not block on a stalled socket; overflow; stop drains; abort; double stop; restart |
| Errors | each row in §10; retry limit and reset; timestamps after reconnect |
| Secrets | environment beats `.env`; blank is missing; key absent from `repr`, logs, events and exceptions |
| Selection | every cell in §7 |
| Tool | WAV pacing with Deepgram, exit codes |

Add one test against a local `websockets` server to check the real library calls (headers, close, error status). That test connects to the backend directly, so the `wss://` config rule stays strict.

```powershell
python -m pytest -q
```

All 90 existing tests must stay green (update the two selection tests whose behavior changes).

### Manual Windows acceptance

Use permitted samples in the ignored `local/stt-samples/` directory. Record results without committing transcripts.

| ID | Steps | Pass |
|---|---|---|
| M2-START | `python -m copilot` and the lazy-import test | Starts without key or network |
| M2-NOKEY | `--backend deepgram` with no key | Exit 2, names `DEEPGRAM_API_KEY`, no traceback |
| M2-BADKEY | A wrong key | Exit 2, "rejected", no retries, key not printed |
| M2-LANG | One WAV each for `pl`, `en`, `ru`, `uk` | Understandable finals with punctuation; note main errors |
| M2-LIVE | `--live`, a video with pauses | Partials update, finals follow pauses, Ctrl+C exits 130 |
| M2-SILENCE | Pause all audio for 60 s, then resume | Connection stays open and transcription resumes |
| M2-NET | Disconnect the network for 2 s, then for 30 s | First recovers; second fails clearly without a crash |
| M2-COMPARE | Same WAV with `local` and `deepgram` | p50/p95 latency and quality noted in README |
| M2-SOAK | 30 minutes live | No crash, bounded memory; streamed minutes match the Deepgram console roughly |
| M2-PRIVACY | Search the log for a spoken phrase and the key | Neither appears |

## 14. Increments

Implement one at a time. Each ends with passing tests and a review.

| Increment | Implement | Accepted when |
|---|---|---|
| 2.1 Setup and selection | dependency group, `deepgram_url`, `secrets.py`, §7 with a stub backend | selection and secrets tests pass |
| 2.2 Message mapping | `deepgram_messages.py` | message tests pass |
| 2.3 Connection | `deepgram_backend.py` without reconnect | fake and local-server tests pass; a real WAV produces finals |
| 2.4 Resilience | §10, overflow, timestamp mapping | error tests pass |
| 2.5 Tool and handover | `transcribe.py`, latency, README | manual acceptance passes and results are recorded |

## 15. Definition of Done

- [ ] All increments reviewed.
- [ ] Live partials and finals in all four languages on Windows 10 (plan's M2 criterion).
- [ ] Keepalive and reconnect verified.
- [ ] `push` never blocks capture or the event loop.
- [ ] Measured latency recorded and compared with local.
- [ ] Local mode still works offline.
- [ ] Automated tests pass without key, network or hardware.
- [ ] README matches actual commands and states the cloud data flow.
- [ ] No keys, recordings or transcripts tracked by Git.

## 16. Instructions for GitHub Copilot Agent

1. Read the plan, the M0, M1 and M3 specs, this document and the current code.
2. Check Git status and run existing tests first. Preserve unrelated changes.
3. Verify Deepgram parameters and messages against the current docs ([Live audio](https://developers.deepgram.com/reference/speech-to-text/listen-streaming), [KeepAlive](https://developers.deepgram.com/docs/audio-keep-alive), [errors](https://developers.deepgram.com/docs/stt-troubleshooting-websocket-data-and-net-errors)) and the installed `websockets` API.
4. Present a short plan for one increment, implement only that, then wait for approval.
5. Report files changed, commands run, test results, checks not performed and deviations.
6. Do not claim Windows or real-service verification that was not performed. Never ask for the API key in chat or commit it.
7. If this document conflicts with the plan or the code, report it and ask.
