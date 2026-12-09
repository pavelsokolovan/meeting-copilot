"""Audio capture and WAV pipeline contracts."""

from .base import (
    AUDIO_FRAME_BYTES,
    AUDIO_FRAME_DURATION_MS,
    AUDIO_FRAME_SAMPLES,
    CANONICAL_CHANNELS,
    CANONICAL_SAMPLE_RATE,
    CANONICAL_SAMPLE_WIDTH,
    AudioSource,
)
from .resample import ConversionError, StreamingPCMConverter
from .wav_recorder import RecorderError, WavRecorder

__all__ = [
    "AUDIO_FRAME_BYTES",
    "AUDIO_FRAME_DURATION_MS",
    "AUDIO_FRAME_SAMPLES",
    "CANONICAL_CHANNELS",
    "CANONICAL_SAMPLE_RATE",
    "CANONICAL_SAMPLE_WIDTH",
    "AudioSource",
    "ConversionError",
    "StreamingPCMConverter",
    "RecorderError",
    "WavRecorder",
]
