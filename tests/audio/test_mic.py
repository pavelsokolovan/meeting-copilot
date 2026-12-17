import asyncio
import time

import pytest

from copilot.audio.devices import LoopbackDevice
from copilot.audio.mic import MicRecorder


class FakeSource:
    def __init__(self, device, *, open_delay=0.0, frame_delay=0.005):
        self.started = False
        self.stopped = False
        self.open_delay = open_delay
        self.frame_delay = frame_delay
        self.emitted = 0

    def start(self):
        if self.open_delay:
            time.sleep(self.open_delay)
        self.started = True

    async def frames(self):
        while True:
            await asyncio.sleep(self.frame_delay)
            self.emitted += 1
            yield self.emitted.to_bytes(2, "little") * 320

    def stop(self):
        self.stopped = True


def microphone():
    return LoopbackDevice(1, "Microphone", "WASAPI", 1, 48_000, True)


@pytest.mark.asyncio
async def test_release_while_mic_is_opening_is_honoured_and_tail_is_kept():
    source = FakeSource(microphone(), open_delay=0.03, frame_delay=0.002)
    release = asyncio.Event()
    release.set()

    pcm = await MicRecorder(
        microphone(), source_factory=lambda _device: source
    ).record(release, max_s=1, tail_s=0.02)

    assert source.started
    assert source.stopped
    assert len(pcm) >= 640
    assert source.emitted >= 2


@pytest.mark.asyncio
async def test_max_duration_stops_recording_after_tail():
    source = FakeSource(microphone(), frame_delay=0.003)

    pcm = await MicRecorder(
        microphone(), source_factory=lambda _device: source
    ).record(asyncio.Event(), max_s=0.02, tail_s=0.01)

    assert pcm
    assert source.stopped
    assert source.emitted < 15


@pytest.mark.asyncio
async def test_cancellation_stops_source_in_thread():
    source = FakeSource(microphone())
    task = asyncio.create_task(
        MicRecorder(
            microphone(), source_factory=lambda _device: source
        ).record(asyncio.Event(), max_s=10, tail_s=0)
    )
    await asyncio.sleep(0.02)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert source.stopped
