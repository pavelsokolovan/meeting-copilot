import asyncio
import wave

import pytest

from copilot.audio.base import (
    AUDIO_FRAME_BYTES,
    CANONICAL_SAMPLE_RATE,
)
from copilot.audio.wav_recorder import RecorderError, WavRecorder


class FakeSource:
    sample_rate = CANONICAL_SAMPLE_RATE

    def __init__(self, frames):
        self._frames = frames

    def start(self):
        pass

    def stop(self):
        pass

    async def frames(self):
        for frame in self._frames:
            yield frame


def test_recorder_writes_canonical_header(tmp_path):
    output = tmp_path / "sample.wav"
    source = FakeSource([b"\0" * AUDIO_FRAME_BYTES])

    async def consume():
        with WavRecorder(output) as recorder:
            await recorder.consume(source)
            assert recorder.duration_seconds == pytest.approx(0.02)

    asyncio.run(consume())

    with wave.open(str(output), "rb") as wav_file:
        assert wav_file.getnchannels() == 1
        assert wav_file.getframerate() == 16_000
        assert wav_file.getsampwidth() == 2
        assert wav_file.getnframes() == 320


def test_existing_output_requires_overwrite(tmp_path):
    output = tmp_path / "existing.wav"
    output.write_bytes(b"existing")

    with pytest.raises(RecorderError, match="already exists"):
        with WavRecorder(output):
            pass


def test_partial_frame_is_rejected(tmp_path):
    output = tmp_path / "partial.wav"
    recorder = WavRecorder(output)
    recorder.__enter__()
    try:
        with pytest.raises(RecorderError, match="640"):
            recorder.write_frame(b"\0" * 639)
    finally:
        recorder.close()
