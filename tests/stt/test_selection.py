from types import SimpleNamespace

import pytest

from copilot.event_bus import EventBus
from copilot.events import StatusChanged
from copilot.stt import STTSelectionError, create_stt_backend


def settings(backend):
    return SimpleNamespace(
        backend=backend,
        language="en",
        local=SimpleNamespace(
            model="small",
            compute_type="int8",
            cpu_threads=2,
            vad_silence_ms=700,
            max_utterance_s=15,
        ),
    )


def test_local_selection_returns_local_backend():
    backend = create_stt_backend(settings("local"), EventBus())
    assert backend.name == "local"


def test_auto_selection_uses_local_and_announces_deferred_deepgram():
    bus = EventBus()
    events = []
    bus.subscribe(StatusChanged, events.append)

    backend = create_stt_backend(settings("auto"), bus, api_key="")

    assert backend.name == "local"
    assert "Using local Whisper" in events[0].detail


def test_deepgram_selection_fails_with_configuration_guidance():
    with pytest.raises(STTSelectionError, match="DEEPGRAM_API_KEY|stt-cloud"):
        create_stt_backend(settings("deepgram"), EventBus(), api_key="")
