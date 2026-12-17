import asyncio
from types import SimpleNamespace
import time

import pytest

from copilot.event_bus import EventBus
from copilot.events import ErrorEvent, StatusChanged, TranscriptFinal
from copilot.stt import STTBackendError
from copilot.stt.whisper_backend import WhisperBackend


class AmplitudeClassifier:
    def is_speech(self, frame):
        return any(frame)


class FakeModel:
    def __init__(self, *, delay=0.0, fail_first=False):
        self.delay = delay
        self.fail_first = fail_first
        self.calls = 0

    def transcribe(self, audio, **kwargs):
        time.sleep(self.delay)
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise RuntimeError("fake inference error")
        segment = SimpleNamespace(
            text=f"result-{self.calls}",
            no_speech_prob=0.1,
        )
        return iter([segment]), SimpleNamespace()


class DetectingModel:
    def __init__(self, language, probability):
        self.language = language
        self.probability = probability
        self.calls = []

    def transcribe(self, audio, **kwargs):
        self.calls.append(kwargs["language"])
        if kwargs["language"] is None:
            info = SimpleNamespace(
                language=self.language,
                language_probability=self.probability,
            )
        else:
            info = SimpleNamespace()
        return iter(
            [SimpleNamespace(text=f"result-{len(self.calls)}", no_speech_prob=0.1)]
        ), info


def settings(*, model="small"):
    return SimpleNamespace(
        model=model,
        compute_type="int8",
        cpu_threads=2,
        vad_silence_ms=700,
        max_utterance_s=15,
    )


async def push_utterance(backend, *, speech_frames=25):
    for _ in range(speech_frames):
        await backend.push(b"\x01" * 640)
    for _ in range(35):
        await backend.push(b"\0" * 640)


@pytest.mark.asyncio
async def test_push_is_nonblocking_while_slow_inference_runs_and_stop_drains():
    model = FakeModel(delay=0.15)
    backend = WhisperBackend(
        settings(),
        "en",
        EventBus(),
        model_loader=lambda: model,
        classifier=AmplitudeClassifier(),
    )
    bus = backend.event_bus
    finals = []
    bus.subscribe(TranscriptFinal, finals.append)
    await backend.start("en")

    started = time.monotonic()
    await push_utterance(backend)
    await push_utterance(backend)
    push_duration = time.monotonic() - started
    await backend.stop()
    await backend.stop()

    assert push_duration < 0.1
    assert [event.text for event in finals] == ["result-1", "result-2"]


@pytest.mark.asyncio
async def test_queue_drops_oldest_waiting_utterances_when_full():
    model = FakeModel()
    backend = WhisperBackend(
        settings(),
        "en",
        EventBus(),
        model_loader=lambda: model,
        classifier=AmplitudeClassifier(),
    )
    errors = []
    finals = []
    backend.event_bus.subscribe(ErrorEvent, errors.append)
    backend.event_bus.subscribe(TranscriptFinal, finals.append)
    await backend.start("en")
    for _ in range(5):
        await push_utterance(backend)
    await backend.stop()

    assert backend.dropped_utterances == 2
    assert len(errors) == 2
    assert [event.text for event in finals] == ["result-1", "result-2", "result-3"]


@pytest.mark.asyncio
async def test_lossless_push_waits_for_queue_without_dropping():
    model = FakeModel(delay=0.005)
    backend = WhisperBackend(
        settings(),
        "en",
        EventBus(),
        model_loader=lambda: model,
        classifier=AmplitudeClassifier(),
    )
    finals = []
    backend.event_bus.subscribe(TranscriptFinal, finals.append)
    await backend.start("en")
    for _ in range(5):
        for _ in range(25):
            await backend.push_lossless(b"\x01" * 640)
        for _ in range(35):
            await backend.push_lossless(b"\0" * 640)
    await backend.stop()

    assert backend.dropped_utterances == 0
    assert [event.text for event in finals] == [
        "result-1",
        "result-2",
        "result-3",
        "result-4",
        "result-5",
    ]


@pytest.mark.asyncio
async def test_failed_inference_does_not_stop_later_transcription():
    backend = WhisperBackend(
        settings(),
        "en",
        EventBus(),
        model_loader=lambda: FakeModel(fail_first=True),
        classifier=AmplitudeClassifier(),
    )
    errors = []
    finals = []
    backend.event_bus.subscribe(ErrorEvent, errors.append)
    backend.event_bus.subscribe(TranscriptFinal, finals.append)
    await backend.start("en")
    await push_utterance(backend)
    await push_utterance(backend)
    await backend.stop()

    assert len(errors) == 1
    assert errors[0].recoverable
    assert [event.text for event in finals] == ["result-2"]


@pytest.mark.asyncio
async def test_abort_discards_waiting_utterances_and_restart_is_supported():
    model = FakeModel(delay=0.04)
    backend = WhisperBackend(
        settings(),
        "en",
        EventBus(),
        model_loader=lambda: model,
        classifier=AmplitudeClassifier(),
    )
    finals = []
    backend.event_bus.subscribe(TranscriptFinal, finals.append)
    await backend.start("en")
    await push_utterance(backend)
    await asyncio.sleep(0.005)
    for _ in range(3):
        await push_utterance(backend)
    await backend.abort()
    assert len(finals) <= 1

    await backend.start("en")
    await push_utterance(backend)
    await backend.stop()
    assert finals[-1].text == f"result-{model.calls}"


@pytest.mark.asyncio
async def test_missing_model_reports_explicit_download_command():
    bus = EventBus()
    errors = []
    bus.subscribe(ErrorEvent, errors.append)
    backend = WhisperBackend(
        settings(model="small"),
        "en",
        bus,
        model_loader=lambda: (_ for _ in ()).throw(RuntimeError("not found")),
        classifier=AmplitudeClassifier(),
    )

    with pytest.raises(STTBackendError, match="tools/download_model.py --model small"):
        await backend.start("en")
    assert len(errors) == 1
    assert not errors[0].recoverable


def test_missing_faster_whisper_dependency_reports_install_command(monkeypatch):
    import sys

    backend = WhisperBackend(
        settings(),
        "en",
        EventBus(),
        classifier=AmplitudeClassifier(),
    )
    monkeypatch.setitem(sys.modules, "faster_whisper", None)

    with pytest.raises(STTBackendError, match=r'\.\[stt-local\]'):
        backend._load_model()


@pytest.mark.asyncio
async def test_invalid_frame_size_and_status_events():
    bus = EventBus()
    events = []
    bus.subscribe(StatusChanged, events.append)
    backend = WhisperBackend(
        settings(),
        "en",
        bus,
        model_loader=FakeModel,
        classifier=AmplitudeClassifier(),
    )
    with pytest.raises(STTBackendError, match="not started"):
        await backend.push(b"\0" * 640)

    await backend.start("en")
    with pytest.raises(ValueError, match="640-byte"):
        await backend.push(b"")
    await backend.stop()
    assert [event.state for event in events] == ["loading", "ready", "stopped"]


@pytest.mark.asyncio
async def test_clip_transcription_uses_worker_executor_and_guard():
    model = FakeModel()
    backend = WhisperBackend(
        settings(),
        "en",
        EventBus(),
        model_loader=lambda: model,
        classifier=AmplitudeClassifier(),
    )
    await backend.start("en")
    executor = backend._executor

    result = await backend.transcribe_clip(b"\x01\x00" * 8000, "uk")

    assert result == ("result-1", "uk")
    assert backend._executor is executor
    await backend.stop()


@pytest.mark.asyncio
async def test_clip_guard_drops_empty_whisper_result():
    class EmptyModel:
        def transcribe(self, *_args, **_kwargs):
            return iter([]), SimpleNamespace()

    backend = WhisperBackend(
        settings(),
        "en",
        EventBus(),
        model_loader=EmptyModel,
        classifier=AmplitudeClassifier(),
    )
    await backend.start("en")

    assert await backend.transcribe_clip(b"\x01\x00" * 320) == ("", "en")
    await backend.stop()


@pytest.mark.asyncio
async def test_sub_400ms_speech_is_rejected_before_model_inference():
    model = FakeModel()
    backend = WhisperBackend(
        settings(),
        "en",
        EventBus(),
        model_loader=lambda: model,
        classifier=AmplitudeClassifier(),
    )
    await backend.start("en")
    for _ in range(10):
        await backend.push(b"\x01" * 640)
    await backend.stop()

    assert model.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("detected", "probability", "expected_language", "expected_calls"),
    [
        ("pl", 0.8, "pl", [None]),
        ("ru", 0.4, "uk", [None, "uk"]),
        ("de", 0.9, "uk", [None, "uk"]),
    ],
)
async def test_auto_detect_accepts_only_confident_supported_language(
    detected,
    probability,
    expected_language,
    expected_calls,
):
    model = DetectingModel(detected, probability)
    bus = EventBus()
    finals = []
    bus.subscribe(TranscriptFinal, finals.append)
    backend = WhisperBackend(
        settings(),
        "uk",
        bus,
        auto_detect=True,
        model_loader=lambda: model,
        classifier=AmplitudeClassifier(),
    )

    await backend.start("uk")
    await push_utterance(backend)
    await backend.stop()

    assert model.calls == expected_calls
    assert finals[-1].lang == expected_language
