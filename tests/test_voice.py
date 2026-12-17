import asyncio
import struct
from types import SimpleNamespace

import pytest

from copilot.audio.devices import LoopbackDevice
from copilot.detect.pipeline import TurnAggregator
from copilot.event_bus import EventBus
from copilot.events import QuestionDetected, StatusChanged, TurnCommitted
from copilot.llm.context import ConversationContext
from copilot.voice import VoiceController


def _pcm(frames: int, sample: int = 1000) -> bytes:
    return struct.pack(f"<{frames * 320}h", *([sample] * (frames * 320)))


class Recorder:
    def __init__(self, pcm: bytes, gate: asyncio.Event | None = None) -> None:
        self.pcm = pcm
        self.gate = gate

    async def record(self, release, max_s, tail_s):
        await release.wait()
        if self.gate is not None:
            await self.gate.wait()
        return self.pcm


class Manager:
    active_backend = "deepgram"

    def __init__(self, text: str = "I agree") -> None:
        self.text = text
        self.calls = []

    async def transcribe_clip(self, pcm16):
        self.calls.append(pcm16)
        return self.text, "en"


class GatedManager(Manager):
    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.finish = asyncio.Event()

    async def transcribe_clip(self, pcm16):
        self.calls.append(pcm16)
        self.entered.set()
        await self.finish.wait()
        return self.text, "en"


@pytest.fixture
def voice_config():
    return SimpleNamespace(
        audio=SimpleNamespace(input_device="default"),
        voice=SimpleNamespace(max_record_s=60, min_record_s=0.3, tail_ms=300),
        stt=SimpleNamespace(language="en"),
    )


def _controller(monkeypatch, voice_config, recorder, manager=None):
    bus = EventBus()
    aggregator = TurnAggregator(
        bus,
        language="en",
        mode="questions",
        merge_window_s=0.1,
        context=ConversationContext(10),
    )
    aggregator.start()
    controller = VoiceController(
        voice_config,
        bus,
        manager or Manager(),
        aggregator,
        device_enumerator=lambda: [
            LoopbackDevice(1, "Mic", "WASAPI", 1, 48_000, is_default=True)
        ],
        recorder_factory=lambda _device: recorder,
    )
    return controller, bus, aggregator


@pytest.mark.asyncio
async def test_voice_clip_commits_me_without_triggering_question(
    monkeypatch, voice_config
):
    manager = Manager("I agree with that")
    controller, bus, aggregator = _controller(
        monkeypatch, voice_config, Recorder(_pcm(16)), manager
    )
    turns = []
    questions = []
    states = []
    bus.subscribe(TurnCommitted, turns.append)
    bus.subscribe(QuestionDetected, questions.append)
    bus.subscribe(StatusChanged, states.append)

    assert controller.start()
    await asyncio.sleep(0)
    controller.release()
    deadline = asyncio.get_running_loop().time() + 1
    while controller.active and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)

    assert questions == []
    assert [(turn.speaker, turn.text, turn.outcome) for turn in turns] == [
        ("ME", "I agree with that", "voice")
    ]
    assert manager.calls == [_pcm(16)]
    assert any(state.state == "transcribing" for state in states)
    assert states[-1] == StatusChanged("voice", "idle", "")
    aggregator.close()


@pytest.mark.asyncio
async def test_voice_rejects_short_and_silent_clips(monkeypatch, voice_config):
    controller, bus, aggregator = _controller(
        monkeypatch, voice_config, Recorder(_pcm(4))
    )
    notices = []
    bus.subscribe(
        StatusChanged,
        lambda event: notices.append(event.detail)
        if event.component == "voice" and event.state == "idle"
        else None,
    )
    assert controller.start()
    await asyncio.sleep(0)
    controller.release()
    await asyncio.sleep(0.05)
    assert "Too short" in notices

    controller = VoiceController(
        voice_config,
        bus,
        Manager(),
        aggregator,
        device_enumerator=lambda: [
            LoopbackDevice(1, "Mic", "WASAPI", 1, 48_000, is_default=True)
        ],
        recorder_factory=lambda _device: Recorder(_pcm(16, 0)),
    )
    assert controller.start()
    await asyncio.sleep(0)
    controller.release()
    await asyncio.sleep(0.05)
    assert any("No sound from microphone" in notice for notice in notices)
    aggregator.close()


@pytest.mark.asyncio
async def test_voice_reset_drops_late_transcript(monkeypatch, voice_config):
    gate = asyncio.Event()
    controller, bus, aggregator = _controller(
        monkeypatch, voice_config, Recorder(_pcm(16), gate), Manager()
    )
    turns = []
    bus.subscribe(TurnCommitted, turns.append)
    assert controller.start()
    await asyncio.sleep(0)
    controller.release()
    controller.reset()
    gate.set()
    await asyncio.sleep(0.05)

    assert turns == []
    assert not controller.active
    aggregator.close()


@pytest.mark.asyncio
async def test_close_waits_for_inflight_transcription_before_teardown(
    monkeypatch, voice_config
):
    manager = GatedManager()
    controller, _, aggregator = _controller(
        monkeypatch, voice_config, Recorder(_pcm(16)), manager
    )
    assert controller.start()
    await asyncio.sleep(0)
    controller.release()
    await manager.entered.wait()

    close_task = asyncio.create_task(controller.close())
    await asyncio.sleep(0)
    assert not close_task.done()
    manager.finish.set()
    await close_task

    assert controller._transcription_task is None
    aggregator.close()
