# M1 — Audio Capture and WAV Pipeline

**Product:** Meeting Copilot  
**Milestone:** M1 — Audio  
**Source of truth:** `Meeting Copilot — Implementation Plan`  
**Foundation:** `doc/spec/M0-python-application-skeleton.md` and the existing M0 implementation  
**Target platform:** Windows 10 x64  
**Python:** 3.11  
**Status:** Implementation specification for GitHub Copilot

---

## 1. Purpose

M1 implements the first real, visible product capability: capturing the audio played by the computer, converting it into the canonical format required by later speech-to-text milestones, and recording/replaying WAV files.

At the end of M1, a developer must be able to:

1. enumerate available WASAPI loopback devices;
2. select the default output device or a configured device;
3. capture system output without capturing the user's microphone;
4. convert captured audio into 16 kHz, mono, signed PCM16 frames;
5. record those frames into a standard WAV file;
6. replay a WAV file through the same audio-source contract, without an audio device;
7. verify the captured sample by listening to the WAV file in an ordinary audio player.

M1 is an audio milestone, not an end-to-end meeting assistant milestone. It must remain independently testable and useful before STT exists.

## 2. Source-plan decisions to preserve

The original implementation plan is authoritative. Preserve these decisions:

| Concern | Decision |
|---|---|
| OS | Windows 10 x64 |
| Runtime | Python 3.11 |
| Audio capture | PyAudioWPatch, WASAPI loopback |
| Source | Default output device by default; allow selecting another output device |
| Canonical format | 16,000 Hz, mono, PCM16 |
| Canonical frame duration | 20–30 ms; use 20 ms as the internal default |
| Resampling | soxr (or scipy only if a documented implementation reason requires it) |
| Architecture | Modular `audio` package; headless core and EventBus remain independent of UI |
| Replay | WAV file source for deterministic testing |
| Developer tools | `list_devices.py`, `record_loopback.py`, `replay.py` |
| Testing | pytest; fake capture adapter and generated WAV fixtures; real hardware check is a separate manual acceptance step |

Do not replace PyAudioWPatch/WASAPI with microphone capture, browser capture, a virtual audio cable requirement, or a cloud audio service.

Do not introduce a GUI, STT, VAD, LLM, networking, or meeting orchestration in M1.

## 3. Scope

### 3.1 Included

- Audio source contract.
- Canonical audio format constants and validation.
- Device enumeration and default-device resolution.
- WASAPI loopback capture of the selected output device.
- Native-channel downmixing and resampling to canonical PCM16.
- Stable fixed-size frame delivery.
- Bounded buffering between the PortAudio callback and the consumer.
- WAV file source using the same output contract.
- WAV recording of canonical frames.
- CLI tools for device listing, recording and replay.
- Unit tests, fake-device tests, WAV fixture tests and Windows manual acceptance instructions.
- Minimal README and dependency/setup updates.

### 3.2 Explicitly excluded

Do not implement:

- Deepgram, WebSocket, or any other STT provider.
- faster-whisper, VAD, speech segmentation or transcription.
- Question detection or rolling conversation context.
- Claude/Anthropic calls.
- PySide6 overlay, tray, hotkeys or settings window.
- Audio capture from the user's microphone.
- Speaker diarization.
- Per-application audio capture.
- WebSocket bridge, Electron or Tauri.
- Installer or packaging.
- A persistent background service or an always-running application loop.

Do not add placeholder classes for future milestones unless a concrete M1 requirement needs the abstraction.

## 4. Existing M0 integration contract

M0 already provides:

- `src/copilot/config.py` with `AppConfig.audio.output_device` and `AppConfig.audio.sample_rate`;
- `src/copilot/events.py` with the `AudioLevel` event;
- `src/copilot/event_bus.py` with an application-owned EventBus;
- `src/copilot/logging_utils.py` for application logging;
- `src/copilot/core.py` and `python -m copilot` for deterministic foundation startup.

M1 must reuse these facilities. Do not duplicate configuration parsing, EventBus, or logging.

### Configuration rules

- `audio.output_device = "default"` selects the default WASAPI loopback device.
- Any other value is interpreted as the exact device name returned by device enumeration.
- If an exact name matches multiple devices, fail with an actionable ambiguity error. Do not silently select an arbitrary device.
- `audio.sample_rate` is the canonical output rate and must be 16000 for this milestone. Do not change the default.
- Device indices are runtime identifiers only. Do not persist a device index in `config.toml`; resolve the configured name on each run.
- M1 must not add audio-specific keys to the configuration unless implementation discovers a requirement that cannot reasonably be met by the existing fields. If a new setting is necessary, explain it before adding it and add validation/tests.

Normal `python -m copilot` startup must continue to work without opening an audio device or importing/loading the native audio backend. Audio hardware initialization belongs to explicit tools or a later user-initiated runtime flow.

## 5. Package structure

Add only the files needed for working M1 behavior. The expected structure is:

```text
src/copilot/
  audio/
    __init__.py
    base.py          # AudioSource protocol and canonical frame contract
    devices.py       # device metadata, enumeration and resolution
    resample.py      # downmix, resampling and PCM16 framing
    loopback.py      # PyAudioWPatch WASAPI implementation
    file_source.py   # WAV-backed AudioSource

tools/
  list_devices.py
  record_loopback.py
  replay.py

tests/
  audio/
    test_audio_contract.py
    test_resample.py
    test_devices.py
    test_file_source.py
    test_loopback.py
    test_wav_recorder.py
```

Names may be adjusted to match the existing code style, but responsibilities must remain separate. Do not move or rename existing M0 modules.

Add the audio dependencies as an appropriate optional dependency group in `pyproject.toml`, for example an `audio` extra. Keep the M0 runtime install lightweight: importing `copilot`, loading config, running the EventBus tests and executing `python -m copilot` must not require PyAudioWPatch or initialize PortAudio. Use a Windows platform marker for the Windows-only capture dependency if needed. The implementation must document the exact install command for Windows.

Required audio libraries from the source plan:

- `PyAudioWPatch` — WASAPI loopback capture and device enumeration.
- `numpy` — sample conversion and channel operations where needed.
- `soxr` — resampling.

Do not add SciPy, soundcard, PyTorch, or other audio stacks without explaining why the planned dependencies cannot satisfy the requirement.

## 6. Audio contract

### 6.1 Canonical audio format

Every `AudioSource` exposed to later pipeline stages must deliver:

| Property | Required value |
|---|---|
| Sample rate | 16,000 samples/second |
| Channels | 1 (mono) |
| Sample encoding | signed 16-bit little-endian PCM |
| Frame duration | 20 ms by default |
| Samples per frame | 320 |
| Bytes per frame | 640 |

Define these values once in the audio package. Avoid scattering magic numbers across capture, conversion, recording and tests.

A frame is raw PCM bytes, not a WAV header or container fragment. WAV headers are written only by the recorder.

### 6.2 AudioSource protocol

Provide a small asynchronous-consumer contract compatible with the original plan:

```python
class AudioSource(Protocol):
    sample_rate: int  # always 16000 for M1 sources

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def frames(self) -> AsyncIterator[bytes]: ...
```

The exact implementation may use an abstract base class if it materially improves lifecycle safety, but do not add a framework.

Contract requirements:

- `start()` begins the source and is safe to call only in a documented lifecycle state.
- `frames()` yields canonical PCM16 mono frames.
- Every yielded frame has exactly 640 bytes, except that end-of-file behavior must be explicitly defined. Prefer not to yield a padded partial final frame.
- `stop()` requests prompt termination, releases resources and is safe to call more than once.
- End-of-stream is normal for a WAV source; device failure is an actionable error for loopback.
- The consumer must not need to know whether frames came from WASAPI or a WAV file.
- Do not use a global audio source singleton.
- Do not import Qt, STT, Deepgram, faster-whisper or Anthropic from the audio package.

Document whether `frames()` may be consumed only once per start cycle. Tests must enforce the chosen lifecycle contract.

### 6.3 Timing and frame delivery

- Use 20 ms as the canonical frame duration (320 samples).
- The capture callback may receive blocks of a different size. Buffer and split/aggregate converted output into canonical frames.
- Do not assume one PortAudio callback equals one canonical frame.
- WAV replay should support real-time pacing so later streaming consumers see realistic timing.
- A fast/no-wait replay option may be provided for manual inspection and tests, but real-time replay is the default behavior of the replay tool.
- Use a monotonic clock for pacing and elapsed-time metrics.

## 7. Resampling and conversion

The loopback device typically supplies a native sample rate and multiple channels (commonly 48 kHz stereo). Convert it to the canonical format before it leaves the source.

### Requirements

1. Read the actual selected device's sample rate and channel count. Do not hardcode 48 kHz or stereo.
2. Downmix multi-channel input to mono. For ordinary stereo, average left and right channels. For more channels, use a documented deterministic downmix; do not silently select only the first channel.
3. Resample from the actual input rate to 16,000 Hz.
4. Convert to signed 16-bit little-endian PCM.
5. Clip values to the valid PCM16 range before conversion; avoid integer overflow and wraparound.
6. Handle callbacks/chunks that do not align with the resampling ratio or canonical frame boundaries.
7. Preserve continuity across chunks. Do not independently reset a streaming resampler for every callback if that creates discontinuities or dropped/duplicated samples.
8. Buffer converted samples and emit exact 320-sample frames.
9. Handle empty input and silence without exceptions.
10. Validate unsupported input formats and report a useful error rather than interpreting arbitrary bytes as samples.

Use soxr's streaming API or an equivalent stateful strategy for live capture. A batch conversion helper may be used for complete WAV files if it shares the same numerical conversion rules.

### Tests

Use deterministic generated signals, not real microphone recordings:

- 48 kHz stereo sine wave converted to 16 kHz mono;
- a different supported sample rate;
- mono input;
- silence;
- samples near positive and negative full scale;
- multiple irregular input chunk sizes;
- chunk boundaries that split a resampling window;
- output frame length and PCM16 range;
- total output sample count within a documented resampler tolerance.

Tests must not assert exact floating-point sample equality across different soxr versions. Assert format, duration/sample-count tolerance and signal properties instead.

## 8. Device discovery and selection

Implement device enumeration behind a small adapter so it can be tested without a Windows audio device.

Each returned device descriptor should expose only useful, stable information, such as:

- runtime device index;
- device name;
- host API / WASAPI indication;
- input channel count for the loopback endpoint;
- native/default sample rate;
- whether it is the resolved default loopback device.

### Requirements

- Enumerate WASAPI loopback-capable devices, not ordinary microphone inputs.
- Identify the default output loopback device using PyAudioWPatch's WASAPI facilities.
- Display a clear marker for the default device in `tools/list_devices.py`.
- Support selection by `default` or exact configured device name.
- Detect missing, unavailable and ambiguous names with actionable messages.
- Do not assume device indices remain stable after a reboot, docking change or headphone connection.
- Do not persist discovered device lists.
- Always close the PyAudio instance used for enumeration, including error paths.
- Do not open a long-running audio stream merely to list devices.

The device enumeration API and exact PyAudioWPatch calls must be verified against the installed package on Windows during implementation. Keep the package-specific calls inside the adapter; tests should exercise the adapter contract with fakes.

## 9. WASAPI loopback capture

Implement `LoopbackAudioSource` using PyAudioWPatch and the selected WASAPI loopback endpoint.

### Capture behavior

- Capture the selected output device (what is played through speakers/headphones), not the microphone.
- Obtain the device's actual sample rate, channel count and supported sample format.
- Convert callback data through the shared conversion pipeline.
- Use the PortAudio callback thread only to transfer captured data into a bounded, thread-safe queue and update lightweight counters. Do not perform expensive resampling, file I/O, logging or consumer callbacks in the PortAudio callback.
- A consumer on the application side drains the queue, converts samples and yields canonical frames.
- Keep the callback non-blocking.
- Bound the queue to a documented duration/capacity (approximately one second is a reasonable starting point).
- Define an explicit overflow policy. Prefer dropping the oldest queued block to preserve low latency, increment a dropped-block/sample counter and emit a rate-limited warning from the consumer/logging side. Never allow unbounded memory growth.
- Handle callback status flags and device errors without crashing the process.
- On stop, stop and close the stream and terminate the PyAudio instance exactly once.
- Ensure pending consumers are unblocked when stop is requested.
- Do not silently reconnect forever. Device removal or unrecoverable stream failure must become a clear source error. Automatic device-change recovery is not required in M1.

### Silence behavior

The source plan notes that WASAPI loopback may not deliver frames when no sound is playing.

- Keep the consumer lifecycle responsive during silence.
- If the backend produces no samples, the source may emit zero-filled canonical frames at the expected cadence to keep a streaming consumer alive.
- If silence frames are generated, document the policy and test it.
- Do not create an unbounded busy loop while waiting for audio.
- Do not treat silence as a device failure.

### Resource safety

All paths must close native resources, including failures during stream opening, conversion, iteration cancellation and explicit stop. Use context-manager support where it simplifies reliable cleanup, but preserve the required `start/stop/frames` contract.

## 10. WAV source and recorder

### 10.1 WAV recorder

Create a small recorder that consumes any `AudioSource` and writes canonical frames to a standard WAV file.

Requirements:

- Use the standard-library `wave` module unless a concrete limitation is found.
- Write PCM (uncompressed), 1 channel, 2-byte sample width, 16,000 Hz.
- Write only complete canonical frames.
- Close/finalize the WAV header on normal stop and on exceptions.
- Create parent directories only when the user explicitly supplies a path requiring them; do not silently write into the repository.
- Do not overwrite an existing recording by default. Require an explicit overwrite flag or fail with a clear message.
- Do not log audio bytes, transcript content or other captured content.
- Report output path, duration and dropped-frame/block counters where available.
- Keep recorder logic independent of PyAudioWPatch so a WAV source or fake source can be recorded in tests.

### 10.2 WAV file source

Implement `WavFileSource` behind the same `AudioSource` contract.

Requirements:

- Read WAV files using the standard-library `wave` module.
- Support uncompressed PCM WAV input. Validate the WAV header and reject compressed or unsupported encodings clearly.
- Convert supported sample rates and channel counts to canonical 16 kHz mono PCM16 using the shared conversion implementation.
- Do not load an arbitrarily large WAV file entirely into memory. Process it in chunks with stateful conversion or a bounded strategy.
- Yield exactly 640-byte frames, except that a trailing partial frame is discarded (document this choice) or handled by an explicitly tested alternative.
- Real-time mode paces frames at 20 ms intervals.
- Fast mode yields frames as quickly as the consumer can accept them.
- Stop and cancellation release the file handle promptly.
- An empty or malformed WAV file must produce a clear result/error, not a hang.

### 10.3 WAV acceptance

A recorded WAV must open in a standard Windows audio player and sound like the original system output. Its header must report:

- Channels: 1
- Sample rate: 16,000 Hz
- Sample format: 16-bit PCM
- Duration: approximately equal to the recording duration (within normal stop/frame-boundary tolerance)

## 11. Developer tools and visible progress

M1 must provide visible progress without requiring a GUI.

### 11.1 List devices

Command:

```powershell
python tools/list_devices.py
```

Expected behavior:

- Print the available WASAPI loopback devices.
- Mark the default output device.
- Show enough format metadata to understand the selected source.
- Exit non-zero with a concise actionable message if enumeration fails.
- Release all native resources before exit.

### 11.2 Record loopback

Command:

```powershell
python tools/record_loopback.py --seconds 15 --output .\recordings\sample.wav
```

Expected behavior:

- Load the existing M0 configuration (default `config.toml`, with an optional explicit config path if useful).
- Resolve `audio.output_device`.
- Start loopback capture and record for the requested duration.
- Print the selected device and target duration before capture.
- Show a simple elapsed-time / captured-duration indicator in the console; do not print audio content.
- Stop and finalize the WAV file even if the user presses Ctrl+C.
- Print the resulting path, duration and canonical WAV format.
- Never overwrite an existing file without an explicit `--overwrite` option.
- Exit non-zero on configuration, device, stream or write errors.

### 11.3 Replay WAV

Command:

```powershell
python tools/replay.py .\recordings\sample.wav
```

Expected behavior:

- Read the WAV through `WavFileSource`.
- Use real-time pacing by default.
- Print basic metadata and replay progress (duration / frames), not sample data.
- Support an explicit fast mode, e.g. `--fast`, for quick processing.
- Exit cleanly at end-of-file and release resources.

The replay tool does not need to play audio through the speakers. Its M1 purpose is to verify the canonical source contract and demonstrate that a WAV can feed the future pipeline. Listening to the saved recording in Windows Media Player or another audio player is the manual playback-quality check.

Keep CLI argument parsing straightforward. Do not add Click/Typer unless already required elsewhere.

## 12. Logging, diagnostics and privacy

Reuse the existing `copilot` logger and M0 logging setup.

Log useful lifecycle and diagnostic information:

- selected device name and host API;
- input sample rate and channel count;
- canonical output format;
- source start/stop;
- recording path and duration;
- queue overflow/drop counters;
- recoverable and fatal device errors.

Do not log:

- raw PCM data;
- WAV contents;
- microphone audio;
- API keys or environment variables;
- meeting conversation content (M1 has no transcript).

Avoid logging once per audio frame. Use counters and periodic/rate-limited summaries.

Recording is an explicit user action. The tool must display a short reminder that capturing other participants' audio may require their consent and must comply with local law, meeting-platform rules and organizational policy. Do not implement hidden/background recording.

## 13. Testing strategy

Most M1 tests must run on any development machine without Windows, a physical audio device, network access, API keys or a GPU. Only the real WASAPI acceptance test is Windows/hardware-dependent.

### 13.1 Automated tests

Use pytest and temporary directories/files. Add tests alongside each increment.

**Audio contract**
- canonical constants;
- frame byte length;
- lifecycle behavior;
- source termination and cancellation.

**Conversion**
- mono/stereo and supported channel layouts;
- 48 kHz to 16 kHz;
- silence and full-scale clipping;
- irregular callback sizes and chunk continuity;
- exact canonical frame size.

**Device discovery**
- fake device adapter;
- default device resolution;
- exact-name resolution;
- missing and ambiguous device errors;
- adapter cleanup on exceptions.

**Loopback**
- fake PortAudio/PyAudioWPatch adapter;
- callback enqueues without blocking on conversion;
- queue capacity and overflow policy;
- stop unblocks the consumer;
- startup/open failures release resources;
- callback/device errors are surfaced.

**WAV**
- generated PCM WAV fixtures;
- expected header format for recorded files;
- correct duration and frame count;
- WAV source output is canonical;
- unsupported/compressed/malformed files fail clearly;
- empty file behavior;
- real-time and fast replay behavior;
- recorder closes/finalizes on normal stop and exceptions;
- existing output is not overwritten without explicit permission.

Tests must not require a checked-in real meeting recording. Generate synthetic WAV fixtures in tests.

### 13.2 Manual Windows acceptance

Run on Windows 10 x64 with Python 3.11 and a real output device:

1. Install the project and audio extra using the README instructions.
2. Run `python tools/list_devices.py`; verify the expected WASAPI loopback endpoint and default marker.
3. Play a short YouTube sample or a permitted test meeting through the selected output device.
4. Run the 15-second recording command.
5. Open the resulting WAV in a standard audio player and confirm it is audible and intelligible.
6. Inspect its properties: mono, 16 kHz, 16-bit PCM.
7. Replay it through `python tools/replay.py`; confirm normal end-of-file behavior.
8. Repeat with headphones or another output device if available.
9. Stop recording with Ctrl+C and confirm the WAV header is still valid.
10. Confirm no microphone input was captured when the output device was silent.

Do not use a real meeting recording unless participants have been informed and the capture is permitted.

### 13.3 Existing M0 regression checks

The following must continue to pass after every M1 increment:

```powershell
python -m pytest
python -m copilot
```

The normal application startup must not need an audio device. Tests for M0 configuration, EventBus, events and logging must remain green.

## 14. Agile implementation increments

Implement one increment at a time. Each increment must be runnable, testable and independently reviewable. Do not implement all M1 increments in one batch.

### Increment 1.1 — Audio contract and deterministic WAV source

**Implement**
- Audio package and canonical format constants.
- `AudioSource` protocol.
- WAV source for canonical PCM WAV files.
- Generated WAV fixtures and source lifecycle tests.
- A minimal replay CLI that reports metadata and consumes frames.

**Acceptance criteria**
- WAV source yields 16 kHz mono PCM16 frames of 640 bytes.
- End-of-file, stop and cancellation behavior are deterministic.
- Tests require no audio device.
- `python tools/replay.py <fixture.wav>` works.
- Existing M0 tests and `python -m copilot` still work.

**Visible progress**
- A WAV file can already be replayed through the planned audio-source interface, without STT or hardware.

### Increment 1.2 — Conversion and canonical framing

**Implement**
- Shared downmix/resampling/PCM16 conversion.
- Stateful chunk handling.
- Fixed 20 ms frame assembly.
- Conversion tests for multiple sample rates, channels, silence and irregular chunk sizes.
- WAV source support for the documented uncompressed PCM input formats and rates.

**Acceptance criteria**
- Arbitrary supported input chunks produce canonical 640-byte frames.
- Chunk boundaries do not reset the streaming resampler or lose samples beyond documented tolerance.
- Silence and clipping are handled safely.
- Tests run without physical audio devices.

**Visible progress**
- A non-canonical WAV can be fed through the same canonical PCM16 frame contract.

### Increment 1.3 — Device discovery and selection

**Implement**
- PyAudioWPatch adapter.
- WASAPI loopback device enumeration.
- Default device resolution.
- Exact configured-name resolution.
- `tools/list_devices.py`.
- Fake-adapter tests.

**Acceptance criteria**
- Device list can be produced on Windows.
- Default device is marked correctly.
- Missing/ambiguous selections fail with actionable errors.
- Device enumeration resources are always released.
- Unit tests run without Windows audio hardware by using fakes.

**Visible progress**
- Developer can run `python tools/list_devices.py` and see available loopback devices.

### Increment 1.4 — Live WASAPI loopback source

**Implement**
- `LoopbackAudioSource`.
- Callback-to-bounded-queue handoff.
- Native format conversion through the shared resampler.
- Silence handling and overflow diagnostics.
- Resource-safe start/stop/error behavior.
- Fake capture adapter tests.

**Acceptance criteria**
- Loopback source implements the same `AudioSource` contract as WAV source.
- Callback does not perform conversion or blocking work.
- Queue is bounded and overflow is observable.
- Stop and failure paths release resources and unblock consumers.
- Fake-adapter tests pass without physical devices.
- Windows manual smoke test captures system output, not microphone input.

**Visible progress**
- Live output-device audio can be consumed as canonical PCM16 frames by a small diagnostic command or recorder.

### Increment 1.5 — WAV recording and end-to-end M1 verification

**Implement**
- Source-independent WAV recorder.
- `tools/record_loopback.py`.
- Ctrl+C cleanup and overwrite protection.
- README updates for installation, device listing, recording and replay.
- Full regression and Windows acceptance run.

**Acceptance criteria**
- A 15-second loopback sample is recorded as valid 16 kHz mono PCM16 WAV.
- The WAV plays correctly in an ordinary Windows audio player.
- The same file can be read by `WavFileSource`.
- Recorder closes/finalizes files on normal stop and Ctrl+C.
- Automated tests pass.
- Existing M0 startup and tests remain unchanged and pass.
- README commands match actual behavior.

**Visible progress**
- A developer can record a real Zoom/YouTube sample, listen to the WAV, and replay it through the audio pipeline.

## 15. Definition of Done

M1 is complete only when:

- [ ] All M1 increments are implemented and reviewed.
- [ ] The `AudioSource` contract is documented and tested.
- [ ] WASAPI loopback captures the selected output device on Windows 10 x64.
- [ ] Captured samples are converted to 16 kHz mono PCM16.
- [ ] Frames have the canonical 20 ms / 640-byte size.
- [ ] Device enumeration and default/exact-name selection work.
- [ ] WAV recording creates valid canonical PCM WAV files.
- [ ] WAV replay works without an audio device.
- [ ] Queue overflow, silence, stop, cancellation and device errors have defined behavior.
- [ ] Automated tests pass without physical audio hardware.
- [ ] Manual Windows recording and playback acceptance passes.
- [ ] Existing M0 tests and `python -m copilot` still pass.
- [ ] README and dependency instructions match the implementation.
- [ ] No secrets, real meeting audio, or local recordings are committed.
- [ ] No STT, VAD, LLM, UI or unrelated future milestone behavior was introduced.
- [ ] A meaningful Git commit is created after review/approval.

Do not mark M1 complete merely because the code compiles or mocked tests pass. The real Windows loopback recording and audible WAV acceptance are mandatory.

## 16. Instructions for GitHub Copilot Agent

Treat this document, the original `Meeting Copilot — Implementation Plan`, and the existing M0 implementation as the implementation contract.

1. Inspect the complete repository and read this specification before coding.
2. Inspect current Git status. Do not overwrite, reset, discard or reformat unrelated user changes.
3. Check the current M0 tests and startup behavior before making changes.
4. Before coding, report a concise plan for **Increment 1.1 only**, including files to create/change and verification commands.
5. Implement Increment 1.1 only. Do not begin 1.2 until 1.1 is reviewed and approved.
6. Run the relevant tests and commands. Do not claim Windows hardware verification when running on another OS or without a real loopback device.
7. Fix failures before reporting completion.
8. Report:
   - implementation summary;
   - files created/changed;
   - exact commands run;
   - test results;
   - visible behavior demonstrated;
   - platform-specific checks not performed;
   - deviations or unresolved issues.
9. Stop and wait for explicit approval before starting the next increment.
10. Keep the normal M0 application startup independent of audio hardware.
11. Do not add STT, VAD, LLM, UI, microphone capture, network services or future milestone functionality early.
12. If this specification conflicts with the original implementation plan or the existing M0 architecture, identify the conflict and ask for clarification instead of silently changing the architecture.

## 17. M1 completion outcome

A developer can list WASAPI loopback devices, capture system output from a selected device, convert it into canonical 16 kHz mono PCM16 frames, record a standard WAV file, listen to that file in a normal audio player, and replay it through the same `AudioSource` interface without any physical audio device.

The result is a tested audio foundation for M2 (Deepgram STT), not yet a live transcription application.
