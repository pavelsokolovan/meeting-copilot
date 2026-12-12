import asyncio
import struct

import pytest

from copilot.audio.base import AUDIO_FRAME_BYTES, AUDIO_FRAME_SAMPLES
from copilot.session import ControlledAudioSource


class FakeAudioSource:
    sample_rate = 16_000

    def __init__(self, frames):
        self._frames = frames
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    async def frames(self):
        for frame in self._frames:
            await asyncio.sleep(0)
            yield frame


@pytest.mark.asyncio
async def test_pause_flushes_sixty_silence_frames_then_discards_audio():
    source = FakeAudioSource([b"\x01" * AUDIO_FRAME_BYTES for _ in range(70)])
    levels = []
    controlled = ControlledAudioSource(source, levels.append)
    controlled.start()
    controlled.pause()

    frames = [frame async for frame in controlled.frames()]

    assert source.started
    assert len(frames) == 60
    assert all(frame == bytes(AUDIO_FRAME_BYTES) for frame in frames)
    assert len(levels) == 12
    assert all(level == 0 for level in levels)


@pytest.mark.asyncio
async def test_audio_level_is_max_rms_normalized_to_one():
    loud = struct.pack("<h", 32767) * AUDIO_FRAME_SAMPLES
    source = FakeAudioSource([loud] * 5)
    levels = []
    controlled = ControlledAudioSource(source, levels.append)
    controlled.start()

    frames = [frame async for frame in controlled.frames()]

    assert len(frames) == 5
    assert len(levels) == 1
    assert 0.99 < levels[0] <= 1.0
    assert len(frames[0]) == AUDIO_FRAME_BYTES
