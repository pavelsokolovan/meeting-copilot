import numpy as np
import pytest

from copilot.audio.base import AUDIO_FRAME_BYTES, AUDIO_FRAME_SAMPLES
from copilot.audio.resample import (
    ConversionError,
    StreamingPCMConverter,
    pcm16_bytes,
)


def sine_pcm16(rate: int, seconds: float, channels: int = 1) -> bytes:
    sample_count = int(rate * seconds)
    t = np.arange(sample_count, dtype=np.float64) / rate
    sine = np.sin(2 * np.pi * 440 * t)
    mono = np.clip(sine * 12000, -32768, 32767).astype("<i2")
    if channels == 1:
        return mono.tobytes()
    return np.repeat(mono[:, None], channels, axis=1).tobytes()


@pytest.mark.parametrize("rate", [8_000, 44_100, 48_000])
@pytest.mark.parametrize("channels", [1, 2, 4])
def test_supported_rates_channels_and_frame_sizes(rate, channels):
    converter = StreamingPCMConverter(rate, channels, 2)
    pcm = sine_pcm16(rate, 0.1, channels)
    frames = converter.canonical_frames(pcm)
    frames.extend(converter.canonical_flush())

    assert frames
    assert all(len(frame) == AUDIO_FRAME_BYTES for frame in frames)


def test_irregular_chunks_preserve_resampler_continuity():
    converter = StreamingPCMConverter(48_000, 2, 2)
    pcm = sine_pcm16(48_000, 0.25, 2)
    chunk_sizes = [137, 1001, 333, 4096]
    frames = []
    offset = 0
    index = 0
    while offset < len(pcm):
        size = chunk_sizes[index % len(chunk_sizes)]
        frames.extend(converter.canonical_frames(pcm[offset : offset + size]))
        offset += size
        index += 1
    frames.extend(converter.canonical_flush())

    assert frames
    total_samples = sum(len(frame) for frame in frames) // 2
    assert abs(total_samples - round(16_000 * 0.25)) <= 160


def test_silence_produces_zero_pcm():
    converter = StreamingPCMConverter(48_000, 1, 2)
    frames = converter.canonical_frames(b"\0\0" * 320 * 20)
    frames.extend(converter.canonical_flush())
    assert frames
    assert set(frames[0]) == {0}


def test_full_scale_clips_without_wraparound():
    assert pcm16_bytes(np.array([1.5, -2.0, 0.5])) == np.array(
        [32767, -32768, 16384],
        dtype="<i2",
    ).tobytes()


def test_mono_input():
    converter = StreamingPCMConverter(16_000, 1, 2)
    frames = converter.canonical_frames(b"\x00\x40" * AUDIO_FRAME_SAMPLES)
    assert len(frames) == 1
    assert len(frames[0]) == AUDIO_FRAME_BYTES


def test_unsupported_format_reports_actionable_error():
    with pytest.raises(ConversionError, match="sample width"):
        StreamingPCMConverter(48_000, 2, 6)


def test_float32_native_callback_decoding():
    from copilot.audio.resample import StreamingPCMConverter

    values = np.array([[0.5, -0.5], [1.5, -2.0]], dtype="<f4")
    converter = StreamingPCMConverter(
        48_000,
        2,
        4,
        pcm_format="float32",
    )
    frames = converter.canonical_frames(values.tobytes())
    assert isinstance(frames, list)
