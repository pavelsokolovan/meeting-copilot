"""Streaming WebRTC VAD and audio utterance segmentation."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import struct
import time
from typing import Callable, Protocol

from .audio.base import AUDIO_FRAME_BYTES, AUDIO_FRAME_DURATION_MS, AUDIO_FRAME_SAMPLES


VAD_MODE = 2
PRE_ROLL_FRAMES = 10
START_SPEECH_FRAMES = 3
MAX_TRAILING_SILENCE_FRAMES = 10
FORCED_CUT_LOOKBACK_FRAMES = 100


class SpeechClassifier(Protocol):
    def is_speech(self, frame: bytes) -> bool: ...


class VADUnavailableError(RuntimeError):
    """The optional WebRTC VAD dependency is not installed."""


class WebRtcSpeechClassifier:
    """Lazy wrapper for WebRTC VAD on canonical 16 kHz, 20 ms frames."""

    def __init__(self, mode: int = VAD_MODE) -> None:
        try:
            import webrtcvad
        except ImportError as exc:
            raise VADUnavailableError(
                'WebRTC VAD is unavailable. Install it with '
                'python -m pip install -e ".[stt-local]".'
            ) from exc
        self._vad = webrtcvad.Vad(mode)

    def is_speech(self, frame: bytes) -> bool:
        return self._vad.is_speech(frame, 16_000)


@dataclass(frozen=True, slots=True)
class _Frame:
    pcm16: bytes
    index: int
    speech: bool
    rms: float
    arrived_at: float


@dataclass(frozen=True, slots=True)
class Utterance:
    """A segmented utterance, with speech-only stream timestamps."""

    pcm16: bytes
    t_start: float
    t_end: float
    speech_duration_s: float
    speech_end_monotonic: float
    segment_closed_monotonic: float
    frame_count: int


def frame_rms(frame: bytes) -> float:
    """Return RMS amplitude for one canonical signed PCM16 frame."""
    if len(frame) != AUDIO_FRAME_BYTES:
        raise ValueError(f"Expected {AUDIO_FRAME_BYTES} bytes, got {len(frame)}")
    samples = struct.unpack(f"<{AUDIO_FRAME_SAMPLES}h", frame)
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


class VADSegmenter:
    """Convert fixed-size canonical audio frames into utterances."""

    def __init__(
        self,
        classifier: SpeechClassifier,
        *,
        vad_silence_ms: int = 700,
        max_utterance_s: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if vad_silence_ms <= 0:
            raise ValueError("vad_silence_ms must be greater than zero")
        if max_utterance_s <= 0:
            raise ValueError("max_utterance_s must be greater than zero")
        self.classifier = classifier
        self.silence_frames = max(
            1, math.ceil(vad_silence_ms / AUDIO_FRAME_DURATION_MS)
        )
        self.max_frames = max(
            1,
            math.ceil(
                max_utterance_s * 1000 / AUDIO_FRAME_DURATION_MS
            ),
        )
        self._clock = clock
        self._next_index = 0
        self._pre_roll: deque[_Frame] = deque(maxlen=PRE_ROLL_FRAMES)
        self._start_candidates: list[_Frame] = []
        self._active: list[_Frame] = []
        self._silence_run = 0

    def process(self, pcm16: bytes, *, arrived_at: float | None = None) -> list[Utterance]:
        """Process one canonical frame and return any completed utterances."""
        if len(pcm16) != AUDIO_FRAME_BYTES:
            raise ValueError(f"Expected {AUDIO_FRAME_BYTES} bytes, got {len(pcm16)}")

        speech = self.classifier.is_speech(pcm16)
        current = _Frame(
            pcm16=pcm16,
            index=self._next_index,
            speech=speech,
            rms=frame_rms(pcm16),
            arrived_at=self._clock() if arrived_at is None else arrived_at,
        )
        self._next_index += 1

        if not self._active:
            if speech:
                self._start_candidates.append(current)
                if len(self._start_candidates) == START_SPEECH_FRAMES:
                    pre_roll = [
                        _Frame(
                            pcm16=frame.pcm16,
                            index=frame.index,
                            speech=False,
                            rms=frame.rms,
                            arrived_at=frame.arrived_at,
                        )
                        for frame in self._pre_roll
                    ]
                    self._active = [*pre_roll, *self._start_candidates]
                    self._pre_roll.clear()
                    self._start_candidates.clear()
            else:
                self._pre_roll.extend(self._start_candidates)
                self._start_candidates.clear()
                self._pre_roll.append(current)
            return []

        self._active.append(current)
        if speech:
            self._silence_run = 0
        else:
            self._silence_run += 1

        if len(self._active) >= self.max_frames:
            return self._force_cut()
        if self._silence_run >= self.silence_frames:
            active = self._active
            utterance = self._make_utterance(active)
            carry = active[self._included_frame_count(active):]
            self._reset_active()
            self._pre_roll.extend(carry[-PRE_ROLL_FRAMES:])
            return [utterance] if utterance is not None else []
        return []

    def flush(self) -> list[Utterance]:
        """Flush an active utterance at end of stream."""
        if not self._active:
            self._start_candidates.clear()
            self._pre_roll.clear()
            return []
        utterance = self._make_utterance(self._active)
        self._reset_active()
        self._pre_roll.clear()
        return [utterance] if utterance is not None else []

    def _force_cut(self) -> list[Utterance]:
        if len(self._active) < 2:
            return []
        lookback_start = max(1, len(self._active) - FORCED_CUT_LOOKBACK_FRAMES)
        cut_index = min(
            range(lookback_start, len(self._active)),
            key=lambda index: self._active[index].rms,
        )
        first = self._make_utterance(self._active[:cut_index])
        remainder = self._active[cut_index:]
        self._active = remainder
        self._silence_run = 0
        for frame in reversed(remainder):
            if frame.speech:
                break
            self._silence_run += 1
        return [first] if first is not None else []

    def _make_utterance(self, frames: list[_Frame]) -> Utterance | None:
        voiced_positions = [
            position for position, frame in enumerate(frames) if frame.speech
        ]
        if not voiced_positions:
            return None

        first_voice_position = voiced_positions[0]
        last_voice_position = voiced_positions[-1]
        kept_end = self._included_frame_count(frames, last_voice_position)
        included = frames[:kept_end]
        first_voice = frames[first_voice_position]
        last_voice = frames[last_voice_position]
        t_start = first_voice.index * AUDIO_FRAME_DURATION_MS / 1000.0
        t_end = (last_voice.index + 1) * AUDIO_FRAME_DURATION_MS / 1000.0
        return Utterance(
            pcm16=b"".join(frame.pcm16 for frame in included),
            t_start=t_start,
            t_end=t_end,
            speech_duration_s=t_end - t_start,
            speech_end_monotonic=last_voice.arrived_at,
            segment_closed_monotonic=self._clock(),
            frame_count=len(included),
        )

    @staticmethod
    def _included_frame_count(
        frames: list[_Frame],
        last_voice_position: int | None = None,
    ) -> int:
        if last_voice_position is None:
            voiced_positions = [
                position for position, frame in enumerate(frames) if frame.speech
            ]
            if not voiced_positions:
                return 0
            last_voice_position = voiced_positions[-1]
        return min(
            len(frames),
            last_voice_position + 1 + MAX_TRAILING_SILENCE_FRAMES,
        )

    def _reset_active(self) -> None:
        self._active.clear()
        self._silence_run = 0
        self._pre_roll.clear()
        self._start_candidates.clear()
