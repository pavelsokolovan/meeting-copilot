import struct
from collections import deque

import pytest

from copilot.audio.base import AUDIO_FRAME_BYTES, AUDIO_FRAME_SAMPLES
from copilot.vad import Utterance, VADSegmenter


class ScriptedClassifier:
    def __init__(self, decisions):
        self.decisions = deque(decisions)

    def is_speech(self, frame):
        return self.decisions.popleft() if self.decisions else False


class AlwaysSpeech:
    def is_speech(self, frame):
        return True


def pcm(level=0):
    return struct.pack(f"<{AUDIO_FRAME_SAMPLES}h", *([level] * AUDIO_FRAME_SAMPLES))


def test_short_speech_bursts_do_not_start_an_utterance():
    segmenter = VADSegmenter(
        ScriptedClassifier([True, True, False, True, True]),
        vad_silence_ms=20,
    )
    for _ in range(5):
        assert segmenter.process(pcm()) == []
    assert segmenter.flush() == []


def test_subthreshold_burst_is_retained_in_the_next_utterance_preroll():
    decisions = [True, True, False, True, True, True]
    frames = [pcm(index + 1) for index in range(len(decisions))]
    segmenter = VADSegmenter(ScriptedClassifier(decisions))

    for frame in frames:
        segmenter.process(frame)
    result = segmenter.flush()

    assert len(result) == 1
    assert result[0].t_start == pytest.approx(0.06)
    assert result[0].frame_count == len(frames)
    assert result[0].pcm16 == b"".join(frames)


def test_start_preroll_silence_end_and_stream_timestamps():
    decisions = [False] * 10 + [True] * 25 + [False] * 35
    segmenter = VADSegmenter(
        ScriptedClassifier(decisions),
        vad_silence_ms=700,
        clock=lambda: 50.0,
    )
    result = []
    for decision in decisions:
        result.extend(segmenter.process(pcm(1000 if decision else 0)))

    assert len(result) == 1
    utterance = result[0]
    assert utterance.t_start == pytest.approx(0.2)
    assert utterance.t_end == pytest.approx(0.7)
    assert utterance.speech_duration_s == pytest.approx(0.5)
    assert utterance.frame_count == 45
    assert len(utterance.pcm16) == AUDIO_FRAME_BYTES * 45


def test_next_utterance_pre_roll_uses_unconsumed_silence_without_overlap():
    decisions = [True] * 25 + [False] * 35 + [True] * 25
    frames = [pcm(index + 1) for index in range(len(decisions))]
    segmenter = VADSegmenter(
        ScriptedClassifier(decisions),
        vad_silence_ms=700,
    )
    results = []
    for frame in frames:
        results.extend(segmenter.process(frame))
    results.extend(segmenter.flush())

    assert len(results) == 2
    assert results[0].frame_count == 35
    assert results[1].frame_count == 35
    assert results[1].t_start == pytest.approx(1.2)
    assert results[0].pcm16[-10 * AUDIO_FRAME_BYTES:] != results[1].pcm16[:10 * AUDIO_FRAME_BYTES]


def test_forced_cut_preserves_every_frame_exactly_once():
    segmenter = VADSegmenter(
        AlwaysSpeech(),
        vad_silence_ms=700,
        max_utterance_s=0.1,
    )
    frames = [pcm(level) for level in [1000, 100, 800, 0, 500, 300, 900, 200, 700]]
    utterances = []
    for frame in frames:
        utterances.extend(segmenter.process(frame))
    utterances.extend(segmenter.flush())

    assert len(utterances) > 1
    assert b"".join(item.pcm16 for item in utterances) == b"".join(frames)


def test_flush_ends_open_utterance_and_ignores_invalid_frame_size():
    segmenter = VADSegmenter(AlwaysSpeech())
    with pytest.raises(ValueError, match="Expected 640 bytes"):
        segmenter.process(b"short")

    for _ in range(25):
        segmenter.process(pcm(1000))
    assert len(segmenter.flush()) == 1
    assert segmenter.flush() == []


def test_utterance_carries_speech_arrival_and_stream_boundaries():
    arrivals = iter([float(value) for value in range(60)])
    decisions = [True] * 25 + [False] * 35
    segmenter = VADSegmenter(
        ScriptedClassifier(decisions),
        vad_silence_ms=700,
        clock=lambda: 100.0,
    )
    results = []
    for decision in decisions:
        results.extend(
            segmenter.process(
                pcm(1000 if decision else 0),
                arrived_at=next(arrivals),
            )
        )

    assert isinstance(results[0], Utterance)
    assert results[0].speech_end_monotonic == 24.0
    assert results[0].segment_closed_monotonic == 100.0
