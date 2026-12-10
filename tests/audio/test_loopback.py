import asyncio

import numpy as np
import pytest

from copilot.audio.devices import LoopbackDevice
from copilot.audio.loopback import LoopbackAudioSource, LoopbackError


class FakeStream:
    def __init__(self, adapter):
        self.adapter = adapter
        self.closed = False
        self.stopped = False
        self.active = True

    def start_stream(self):
        self.adapter.started = True

    def stop_stream(self):
        self.stopped = True

    def close(self):
        self.closed = True

    def is_active(self):
        return not self.stopped and self.active


class FakePyAudio:
    def __init__(self):
        self.started = False
        self.terminated = False
        self.stream = None

    def open(self, **kwargs):
        self.stream = FakeStream(self)
        self.open_kwargs = kwargs
        return self.stream

    def terminate(self):
        self.terminated = True


class FakeModule:
    paFloat32 = 1
    paInt16 = 8


@pytest.fixture
def device():
    return LoopbackDevice(
        index=7,
        name="Fake speakers",
        host_api="WASAPI",
        input_channels=2,
        sample_rate=48_000,
        is_default=True,
    )


def test_fake_start_stop_releases_resources(device):
    fake = FakePyAudio()
    source = LoopbackAudioSource(
        device,
        pyaudio_factory=lambda: (fake, FakeModule()),
    )

    source.start()
    assert fake.started
    assert fake.open_kwargs["input_device_index"] == 7
    source.stop()
    source.stop()

    assert fake.stream.closed
    assert fake.terminated


def test_callback_is_nonblocking_and_enqueues_blocks(device):
    fake = FakePyAudio()
    source = LoopbackAudioSource(
        device,
        pyaudio_factory=lambda: (fake, FakeModule()),
    )
    source.start()
    source._callback(b"\0\0\0\0" * 256, 256, None, 0)
    assert source._blocks.qsize() == 1
    source.stop()


def test_queue_overflow_drops_oldest(device):
    fake = FakePyAudio()
    source = LoopbackAudioSource(
        device,
        pyaudio_factory=lambda: (fake, FakeModule()),
        queue_capacity=2,
    )
    source.start()
    source._callback(b"\1" * 4, 1, None, 0)
    source._callback(b"\2" * 4, 1, None, 0)
    source._callback(b"\3" * 4, 1, None, 0)
    assert source.dropped_blocks == 1
    source.stop()


@pytest.mark.asyncio
async def test_callback_status_flag_is_counted_without_stopping_capture(device):
    fake = FakePyAudio()
    source = LoopbackAudioSource(
        device,
        pyaudio_factory=lambda: (fake, FakeModule()),
    )
    source.start()
    source._callback(b"\0\0\0\0" * 256, 256, None, 2)
    frame = await anext(source.frames())

    assert len(frame) == 640
    assert source.callback_status_count == 1
    assert source._callback_error is None
    source.stop()


@pytest.mark.asyncio
async def test_inactive_stream_raises_instead_of_emitting_silence(device):
    fake = FakePyAudio()
    source = LoopbackAudioSource(
        device,
        pyaudio_factory=lambda: (fake, FakeModule()),
        silence_after_s=0.02,
    )
    source.start()
    fake.stream.active = False

    with pytest.raises(LoopbackError, match="became inactive"):
        await anext(source.frames())
    source.stop()


@pytest.mark.asyncio
async def test_stop_unblocks_consumer(device):
    fake = FakePyAudio()
    source = LoopbackAudioSource(
        device,
        pyaudio_factory=lambda: (fake, FakeModule()),
    )
    source.start()
    frames = source.frames()
    consumer = asyncio.create_task(anext(frames))
    await asyncio.sleep(0)
    source.stop()
    with pytest.raises((StopAsyncIteration, LoopbackError)):
        await consumer


@pytest.mark.asyncio
async def test_active_capture_does_not_inject_silence_between_callback_blocks(device):
    fake = FakePyAudio()
    source = LoopbackAudioSource(
        device,
        pyaudio_factory=lambda: (fake, FakeModule()),
    )
    source.start()
    callback_data = np.full((1024, 2), 0.25, dtype="<f4").tobytes()

    async def provide_audio():
        for _ in range(8):
            source._callback(callback_data, 1024, None, 0)
            await asyncio.sleep(0.02)

    producer = asyncio.create_task(provide_audio())
    frames = []
    async for frame in source.frames():
        frames.append(frame)
        if len(frames) == 4:
            break
    await producer
    source.stop()

    assert len(frames) == 4
    assert all(any(frame) for frame in frames)


@pytest.mark.asyncio
async def test_silence_is_emitted_only_after_idle_threshold(device):
    fake = FakePyAudio()
    source = LoopbackAudioSource(
        device,
        pyaudio_factory=lambda: (fake, FakeModule()),
        silence_after_s=0.05,
    )
    source.start()
    iterator = source.frames()

    loop = asyncio.get_running_loop()
    started = loop.time()
    frame = await anext(iterator)
    elapsed = loop.time() - started
    source.stop()

    assert frame == b"\0" * 640
    assert elapsed >= 0.045
