import asyncio
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from copilot.audio.devices import LoopbackDevice
from copilot.config import load_config
from copilot.event_bus import EventBus
from copilot.events import StatusChanged
from copilot.llm.session_context import SessionContext
from copilot.session import ListeningSession


class FakeSource:
    sample_rate = 16_000

    def __init__(self):
        self.started = threading.Event()
        self.stopped = threading.Event()
        self.frame = b"\x01" * 640

    def start(self):
        self.stopped.clear()
        self.started.set()

    def stop(self):
        self.stopped.set()

    async def frames(self):
        while not self.stopped.is_set():
            yield self.frame
            await asyncio.sleep(0.005)


class FakeManager:
    lossless = False

    def __init__(self):
        self.frames = []
        self.stopped = False
        self.aborted = False
        self.active_backend = "local"

    async def start(self, language):
        self.language = language

    async def push(self, frame):
        self.frames.append(frame)

    async def stop(self):
        self.stopped = True

    async def abort(self):
        self.aborted = True


@pytest.mark.asyncio
async def test_answer_service_setup_starts_and_publishes_ready(monkeypatch):
    bus = EventBus()
    statuses = []
    bus.subscribe(StatusChanged, statuses.append)
    monkeypatch.setattr(
        "copilot.session.get_anthropic_api_key",
        lambda _path: "test-key",
    )

    class FakeClient:
        async def close(self):
            return None

    session = ListeningSession(
        load_config(),
        "config.toml",
        bus,
        SessionContext(),
        client_factory=lambda _key: FakeClient(),
    )
    from copilot.llm.context import ConversationContext
    from copilot.llm.prompts import ModePrompt

    context = ConversationContext(2)
    prompt = ModePrompt("meeting_copilot", "Answer briefly.")
    await session._create_answer_service(context, prompt)

    assert session.service is not None
    assert any(
        event.component == "llm" and event.state == "ready"
        for event in statuses
    )
    await session.service.close()


@pytest.mark.asyncio
async def test_refresh_answer_service_applies_new_anthropic_key(monkeypatch):
    bus = EventBus()
    current_key = {"value": "old-key"}
    clients = []
    monkeypatch.setattr(
        "copilot.session.get_anthropic_api_key",
        lambda _path: current_key["value"],
    )

    class FakeClient:
        def __init__(self, key):
            self.key = key
            self.closed = False
            clients.append(self)

        async def close(self):
            self.closed = True

    from copilot.llm.context import ConversationContext
    from copilot.llm.prompts import ModePrompt

    session = ListeningSession(
        load_config(),
        "config.toml",
        bus,
        SessionContext(),
        client_factory=FakeClient,
    )
    session._answer_context = ConversationContext(2)
    session._answer_prompt = ModePrompt(
        "meeting_copilot",
        "Answer briefly.",
    )
    await session._create_answer_service(
        session._answer_context,
        session._answer_prompt,
    )

    current_key["value"] = "new-key"
    refreshed = await session.refresh_answer_service()

    assert refreshed is True
    assert clients[0].closed
    assert clients[1].key == "new-key"
    assert session.service is not None
    await session.service.close()


def test_clear_session_resets_runtime_owned_context_and_pending_data():
    context = SessionContext()
    context.add_text("Session note")
    calls = []
    session = ListeningSession(
        load_config(),
        "config.toml",
        EventBus(),
        context,
    )
    session.aggregator = SimpleNamespace(reset=lambda: calls.append("aggregator"))
    session.service = SimpleNamespace(reset=lambda: calls.append("service"))
    session.miss_recorder = SimpleNamespace(clear=lambda: calls.append("misses"))

    session.clear_session()

    assert context.documents() == ()
    assert calls == ["aggregator", "service", "misses"]


@pytest.mark.asyncio
async def test_listening_session_starts_pauses_resumes_and_stops(monkeypatch):
    monkeypatch.setattr("copilot.session.get_anthropic_api_key", lambda _path: None)
    bus = EventBus()
    statuses = []
    bus.subscribe(StatusChanged, statuses.append)
    source = FakeSource()
    manager = FakeManager()
    devices = [
        LoopbackDevice(1, "Speakers", "WASAPI", 2, 48_000, is_default=True)
    ]
    config_path = Path(__file__).resolve().parents[1] / "config.toml"
    session = ListeningSession(
        load_config(config_path),
        str(config_path),
        bus,
        SessionContext(),
        audio_source_factory=lambda _device: source,
        manager_factory=lambda *_args, **_kwargs: manager,
        device_enumerator=lambda: devices,
    )

    await session.start()
    assert session.startup_phase == "listening"
    assert await asyncio.to_thread(source.started.wait, 1)
    assert [event.state for event in statuses if event.component == "session"] == [
        "starting",
        "listening",
    ]
    assert session._answer_setup_task is not None
    await session._answer_setup_task
    assert any(event.state == "disabled" for event in statuses if event.component == "llm")

    session.pause()
    deadline = asyncio.get_running_loop().time() + 2
    while manager.frames.count(bytes(640)) < 60:
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(0.01)
    flushed_count = len(manager.frames)
    await asyncio.sleep(0.08)
    assert len(manager.frames) == flushed_count

    session.resume()
    deadline = asyncio.get_running_loop().time() + 1
    while len(manager.frames) == flushed_count:
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(0.01)
    assert manager.frames[-1] == source.frame

    await session.stop()
    assert manager.stopped
    assert not manager.aborted
    assert statuses[-1] == StatusChanged("session", "idle", "")
