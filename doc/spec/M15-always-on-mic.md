# M15: Always-on microphone

Depends on: M12 (hold-to-talk). Works with M14, which needs no change.

Mocks: `M14-M15-mocks.html`, screens 1, 2, 5, 6.

## Goal
Add a mic mode that captures the user's speech without holding a button. `Hold to talk` stays the default.

## Behaviour
- Mode selector on the start screen and in Settings: `Hold to talk` | `Always on`. The `▾` beside the footer mic switches it mid-session.
- In Always on, clicking the mic mutes or unmutes. States: `On` (red), `Muted`, `Unavailable`.
- Pause mutes and releases the device; Resume restores the previous state. Stop closes it.
- Mic turns never trigger question detection (same as today).
- First time it is chosen: "Use a headset, or other people's voices are recorded as yours." with `OK`.

## Implementation
No second streaming connection. Cut mic audio into phrases and reuse `STTManager.transcribe_clip`.

New `src/copilot/mic_stream.py`, `ContinuousMicController`:
1. Read frames from the input device (same source class as `MicRecorder`).
2. Feed `VADSegmenter.process()` with `WebRtcSpeechClassifier`; call `flush()` on mute, mode switch and Stop.
3. Put each utterance in a queue; one worker transcribes them in order.
4. Commit each result as a `ME` turn.

Important: do **not** call `reserve_user_turn()`. It flushes the pending remote turn, so every time the user spoke ("mm-hm") the other side's question would be split. Add `TurnAggregator.commit_mic_turn(text, lang, t_start, t_end)`, which assigns the ID at commit time and flushes nothing.

Limits:
- Drop utterances shorter than `voice.min_record_s`.
- Queue at most 5. When full, drop the oldest and show "Mic transcription is falling behind".
- After a transcription failure, show a notice and continue. After 3 in a row, mute.
- On Stop, wait up to 5 s for queued phrases so the last words reach the transcript.

If `webrtcvad` is missing, disable Always on with a tooltip. Publish state as `StatusChanged("mic", …)`, separate from `"voice"`.

Config:

```toml
[voice]
mode = "hold"            # hold | always
vad_silence_ms = 700
max_phrase_s = 15
```

## Cost and performance
- Deepgram: billed for the phrases sent, counted in the existing usage budget.
- Local Whisper: shares the CPU with the other side's transcription. Measure with `tools/bench_whisper.py` and a real call; warn in the UI if the queue keeps growing.
- Many short `ME` turns use up `context_turns`. Join consecutive `ME` turns when building the LLM context.

## Tests
- Fake source and classifier: phrases segmented and committed in order.
- Speaking during a remote question does not split it or trigger detection.
- Mute, Pause, mode switch and Stop release the device.
- Queue overflow and repeated STT failures.
- Hold-to-talk behaves as before.

## Done when
A 30-minute headset call records both sides with no button presses, and remote question detection works as before.

## Out of scope
Echo cancellation, duplicate removal without a headset, a global mute hotkey.
