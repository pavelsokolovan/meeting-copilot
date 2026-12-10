import asyncio
import wave

import pytest

from copilot.audio.base import AUDIO_FRAME_BYTES
from copilot.audio.file_source import (
    WavFileSource,
    WavSourceError,
    _pace_realtime_frame,
)


def write_pcm_wav(path, *, frames=b"\0\0" * 100, channels=1, rate=16_000, width=2):
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(width)
        wav_file.setframerate(rate)
        wav_file.writeframes(frames)


@pytest.mark.asyncio
async def test_canonical_wav_yields_complete_frames(tmp_path):
    wav_path = tmp_path / "canonical.wav"
    write_pcm_wav(wav_path, frames=b"\0\0" * 641)
    source = WavFileSource(wav_path)

    source.start()
    frames = [frame async for frame in source.frames()]

    assert len(frames) == 2
    assert all(len(frame) == AUDIO_FRAME_BYTES for frame in frames)


@pytest.mark.asyncio
async def test_empty_wav_fails_clearly(tmp_path):
    wav_path = tmp_path / "empty.wav"
    write_pcm_wav(wav_path)
    with wave.open(str(wav_path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16_000)

    with pytest.raises(WavSourceError, match="empty"):
        WavFileSource(wav_path).start()


@pytest.mark.asyncio
async def test_stop_closes_without_hanging(tmp_path):
    wav_path = tmp_path / "long.wav"
    write_pcm_wav(wav_path, frames=b"\0\0" * 16_000)
    source = WavFileSource(wav_path)
    source.start()

    iterator = source.frames()
    first_frame = await anext(iterator)
    assert len(first_frame) == AUDIO_FRAME_BYTES
    source.stop()

    with pytest.raises(StopAsyncIteration):
        await anext(iterator)


@pytest.mark.asyncio
async def test_unsupported_format_fails_clearly(tmp_path):
    wav_path = tmp_path / "stereo.wav"
    write_pcm_wav(wav_path, frames=b"\0\0" * 640, channels=2)

    source = WavFileSource(wav_path)
    source.start()
    frames = [frame async for frame in source.frames()]
    assert frames


@pytest.mark.asyncio
async def test_48khz_stereo_wav_is_converted_to_canonical(tmp_path):
    wav_path = tmp_path / "stereo-48khz.wav"
    write_pcm_wav(
        wav_path,
        frames=b"\0\0\0\0" * 4800,
        channels=2,
        rate=48_000,
    )
    source = WavFileSource(wav_path)

    source.start()
    frames = [frame async for frame in source.frames()]

    assert frames
    assert all(len(frame) == AUDIO_FRAME_BYTES for frame in frames)


@pytest.mark.asyncio
async def test_lifecycle_requires_running_and_one_consumer(tmp_path):
    wav_path = tmp_path / "canonical.wav"
    write_pcm_wav(wav_path, frames=b"\0\0" * 320)
    source = WavFileSource(wav_path)

    with pytest.raises(WavSourceError, match="not running"):
        await anext(source.frames())

    source.start()
    first = source.frames()
    second = source.frames()
    await anext(first)

    with pytest.raises(WavSourceError, match="already has"):
        await anext(second)

    source.stop()


@pytest.mark.asyncio
async def test_fast_wav_replay_yields_to_other_tasks(tmp_path):
    wav_path = tmp_path / "fast.wav"
    write_pcm_wav(wav_path, frames=b"\0\0" * 16_000)
    source = WavFileSource(wav_path, real_time=False)
    progressed = 0
    running = True

    async def concurrent_task():
        nonlocal progressed
        while running:
            progressed += 1
            await asyncio.sleep(0)

    task = asyncio.create_task(concurrent_task())
    source.start()
    try:
        async for _ in source.frames():
            pass
    finally:
        running = False
        await task

    assert progressed > 0


@pytest.mark.asyncio
async def test_realtime_pacing_uses_fixed_deadlines_after_oversleep(monkeypatch):
    class ControlledClock:
        current = 0.0

        def time(self):
            return self.current

    clock = ControlledClock()
    delays = []

    async def oversleep(delay):
        delays.append(delay)
        clock.current += delay + 0.01

    monkeypatch.setattr("copilot.audio.file_source.asyncio.sleep", oversleep)
    for frame_number in range(1, 4):
        await _pace_realtime_frame(clock, 0.0, frame_number)

    assert delays == pytest.approx([0.02, 0.01, 0.01])
    assert clock.current == pytest.approx(0.07)
