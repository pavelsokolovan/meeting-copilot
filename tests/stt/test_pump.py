import asyncio
from types import SimpleNamespace
import wave

import pytest

from copilot.event_bus import EventBus
from copilot.events import TranscriptFinal
from copilot.audio.file_source import WavFileSource
from copilot.stt.pump import pump_audio
from copilot.stt.whisper_backend import WhisperBackend


class FakeSource:
    sample_rate = 16_000

    def __init__(self, frames):
        self.items = frames
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    async def frames(self):
        for item in self.items:
            yield item


class BlockingSource(FakeSource):
    def __init__(self):
        super().__init__([])
        self.release = asyncio.Event()

    def stop(self):
        super().stop()
        self.release.set()

    async def frames(self):
        await self.release.wait()
        if False:
            yield b""


class FakeBackend:
    def __init__(self):
        self.started = False
        self.stopped = False
        self.aborted = False
        self.frames = []
        self.lossless_frames = []

    async def start(self, language):
        self.started = language

    async def push(self, frame):
        self.frames.append(frame)

    async def push_lossless(self, frame):
        self.lossless_frames.append(frame)

    async def stop(self):
        self.stopped = True

    async def abort(self):
        self.aborted = True


class AmplitudeClassifier:
    def is_speech(self, frame):
        return any(frame)


class FakeModel:
    def transcribe(self, audio, **kwargs):
        return iter([SimpleNamespace(text="file transcript", no_speech_prob=0.1)]), None


def local_settings():
    return SimpleNamespace(
        model="small",
        compute_type="int8",
        cpu_threads=2,
        vad_silence_ms=700,
        max_utterance_s=15,
    )


@pytest.mark.asyncio
async def test_wav_pump_pushes_losslessly_and_stops_both_sides():
    source = FakeSource([b"a" * 640, b"b" * 640])
    backend = FakeBackend()

    await pump_audio(source, backend, "en", lossless=True)

    assert backend.started == "en"
    assert backend.lossless_frames == [b"a" * 640, b"b" * 640]
    assert backend.frames == []
    assert source.started and source.stopped
    assert backend.stopped


@pytest.mark.asyncio
async def test_cancellation_stops_source_and_aborts_backend():
    source = BlockingSource()
    backend = FakeBackend()
    task = asyncio.create_task(pump_audio(source, backend, "en"))
    await asyncio.sleep(0)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert source.stopped
    assert backend.aborted


@pytest.mark.asyncio
async def test_wav_pump_flushes_final_open_utterance_to_event_bus(tmp_path):
    wav_path = tmp_path / "speech.wav"
    with wave.open(str(wav_path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16_000)
        wav_file.writeframes(b"\x01\x00" * 320 * 25)

    bus = EventBus()
    finals = []
    bus.subscribe(TranscriptFinal, finals.append)
    backend = WhisperBackend(
        local_settings(),
        "en",
        bus,
        model_loader=FakeModel,
        classifier=AmplitudeClassifier(),
    )

    await pump_audio(WavFileSource(wav_path), backend, "en", lossless=True)

    assert len(finals) == 1
    assert finals[0].text == "file transcript"
    assert finals[0].t_start == pytest.approx(0.0)
    assert finals[0].t_end == pytest.approx(0.5)
