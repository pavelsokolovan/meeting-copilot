import pytest

from copilot.audio.base import (
    AUDIO_FRAME_BYTES,
    AUDIO_FRAME_DURATION_MS,
    AUDIO_FRAME_SAMPLES,
    CANONICAL_CHANNELS,
    CANONICAL_SAMPLE_RATE,
    CANONICAL_SAMPLE_WIDTH,
)


def test_canonical_audio_contract():
    assert CANONICAL_SAMPLE_RATE == 16_000
    assert CANONICAL_CHANNELS == 1
    assert CANONICAL_SAMPLE_WIDTH == 2
    assert AUDIO_FRAME_DURATION_MS == 20
    assert AUDIO_FRAME_SAMPLES == 320
    assert AUDIO_FRAME_BYTES == 640
