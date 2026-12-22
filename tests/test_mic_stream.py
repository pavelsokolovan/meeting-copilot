import asyncio
from types import SimpleNamespace
import struct

import pytest

from copilot.audio.devices import LoopbackDevice
from copilot.detect.pipeline import TurnAggregator
from copilot.event_bus import EventBus
from copilot.events import QuestionDetected, StatusChanged, TranscriptFinal, TurnCommitted
from copilot.llm.context import ConversationContext
from copilot.mic_stream import ContinuousMicController


FRAME = struct.pack("<320h", *([1000] * 320))
SILENCE = bytes(len(FRAME))
DEVICE = LoopbackDevice(1, "Mic", "WASAPI", 1, 48_000, is_default=True)


class Classifier:
    def is_speech(self, frame: bytes) -> bool:
        return frame == FRAME


class Source:
    def __init__(self, frames, stopped: asyncio.Event | None = None):
        self._frames = frames
        self.stopped = stopped or asyncio.Event()
        self.started = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped.set()

    async def frames(self):
        for frame in self._frames:
            yield frame
            await asyncio.sleep(0)
        while self.stopped.is_set() is False:
            await asyncio.sleep(1)


class Manager:
    active_backend = "deepgram"

    def __init__(self):
        self.calls = []

    async def transcribe_clip(self, pcm16):
        self.calls.append(pcm16)
        return f"phrase {len(self.calls)}", "en"


def _config(**voice):
    values = {
        "mode": "always",
        "min_record_s": 0.04,
        "vad_silence_ms": 20,
        "max_phrase_s": 15,
    }
    values.update(voice)
    return SimpleNamespace(
        audio=SimpleNamespace(input_device="default"),
        voice=SimpleNamespace(**values),
    )


def _aggregator(bus):
    aggregator = TurnAggregator(
        bus,
        language="en",
        mode="questions",
        merge_window_s=0.2,
        context=ConversationContext(10),
    )
    aggregator.start()
    return aggregator


def _phrase(pattern: bytes = FRAME) -> list[bytes]:
    return [pattern, pattern, pattern, SILENCE]


@pytest.mark.asyncio
async def test_continuous_mic_segments_and_commits_phrases_in_order():
    bus = EventBus()
    aggregator = _aggregator(bus)
    manager = Manager()
    source = Source(_phrase() + _phrase())
    turns = []
    bus.subscribe(TurnCommitted, turns.append)
    controller = ContinuousMicController(
        _config(),
        bus,
        manager,
        aggregator,
        device_enumerator=lambda: [DEVICE],
        source_factory=lambda _device: source,
        classifier_factory=Classifier,
    )

    assert controller.start()
    deadline = asyncio.get_running_loop().time() + 1
    while len(turns) < 2 and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)
    await controller.close()

    assert [turn.text for turn in turns] == ["phrase 1", "phrase 2"]
    assert [turn.speaker for turn in turns] == ["ME", "ME"]
    assert source.stopped.is_set()
    aggregator.close()


@pytest.mark.asyncio
async def test_mic_turn_does_not_flush_or_split_pending_remote_question():
    bus = EventBus()
    aggregator = _aggregator(bus)
    turns = []
    questions = []
    bus.subscribe(TurnCommitted, turns.append)
    bus.subscribe(QuestionDetected, questions.append)
    bus.publish(TranscriptFinal("Can you confirm pricing", "en", 1, 3))

    aggregator.commit_mic_turn("Yes, one moment.", "en", 1.5, 2)

    assert [turn.text for turn in turns] == ["Yes, one moment."]
    assert questions == []
    aggregator.trigger_manual()
    await asyncio.sleep(0)
    assert [turn.text for turn in turns] == [
        "Yes, one moment.",
        "Can you confirm pricing",
    ]
    assert any(question.text == "Can you confirm pricing" for question in questions)
    aggregator.close()


@pytest.mark.asyncio
async def test_mute_pause_and_close_release_the_input_device():
    bus = EventBus()
    aggregator = _aggregator(bus)
    source_one = Source([])
    source_two = Source([])
    sources = iter((source_one, source_two))
    controller = ContinuousMicController(
        _config(),
        bus,
        Manager(),
        aggregator,
        device_enumerator=lambda: [DEVICE],
        source_factory=lambda _device: next(sources),
        classifier_factory=Classifier,
    )
    controller.start()
    await asyncio.sleep(0.01)
    controller.pause()
    await asyncio.sleep(0.01)
    assert source_one.stopped.is_set()
    controller.resume()
    await asyncio.sleep(0.01)
    controller.toggle_muted()
    await asyncio.sleep(0.01)
    assert source_two.stopped.is_set()
    await controller.close()
    aggregator.close()


@pytest.mark.asyncio
async def test_immediate_resume_waits_for_pause_release_before_reopening():
    bus = EventBus()
    aggregator = _aggregator(bus)
    first = Source([])
    second = Source([])
    sources = iter((first, second))
    controller = ContinuousMicController(
        _config(),
        bus,
        Manager(),
        aggregator,
        device_enumerator=lambda: [DEVICE],
        source_factory=lambda _device: next(sources),
        classifier_factory=Classifier,
    )
    controller.start()
    await asyncio.sleep(0)
    controller.pause()
    controller.resume()
    await asyncio.sleep(0.05)

    assert first.stopped.is_set()
    assert second.started
    await controller.close()
    aggregator.close()


@pytest.mark.asyncio
async def test_queue_overflow_drops_oldest_and_reports_falling_behind():
    bus = EventBus()
    aggregator = _aggregator(bus)
    gate = asyncio.Event()

    class SlowManager(Manager):
        async def transcribe_clip(self, pcm16):
            self.calls.append(pcm16)
            await gate.wait()
            return f"phrase {len(self.calls)}", "en"

    manager = SlowManager()
    statuses = []
    bus.subscribe(StatusChanged, statuses.append)
    source = Source(_phrase() * 8)
    controller = ContinuousMicController(
        _config(),
        bus,
        manager,
        aggregator,
        device_enumerator=lambda: [DEVICE],
        source_factory=lambda _device: source,
        classifier_factory=Classifier,
    )
    controller.start()
    await asyncio.sleep(0.05)

    assert any(
        "falling behind" in event.detail
        for event in statuses
        if event.component == "mic"
    )
    gate.set()
    await controller.close()
    assert len(manager.calls) <= 6
    aggregator.close()


@pytest.mark.asyncio
async def test_three_transcription_failures_mute_but_leave_session_open():
    bus = EventBus()
    aggregator = _aggregator(bus)

    class FailingManager(Manager):
        async def transcribe_clip(self, pcm16):
            self.calls.append(pcm16)
            raise OSError("failed")

    manager = FailingManager()
    source = Source(_phrase() * 3)
    controller = ContinuousMicController(
        _config(),
        bus,
        manager,
        aggregator,
        device_enumerator=lambda: [DEVICE],
        source_factory=lambda _device: source,
        classifier_factory=Classifier,
    )
    controller.start()
    deadline = asyncio.get_running_loop().time() + 1
    while controller.state != "muted" and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.01)

    assert len(manager.calls) == 3
    assert controller.state == "muted"
    await controller.close()
    aggregator.close()
