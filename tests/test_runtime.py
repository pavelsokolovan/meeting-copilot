import threading
import asyncio
from types import SimpleNamespace

from copilot.config import load_config
from copilot.event_bus import EventBus
from copilot.events import SessionCleared
from copilot.llm.session_context import SessionContext
from copilot.runtime import CoreRuntime


class FakeSession:
    def __init__(self, config, config_path, bus, session_context, **kwargs):
        self.config = config
        self.session_context = session_context
        self.manager = None
        self.pause_called = threading.Event()
        self.resume_called = threading.Event()
        self.stopped = False
        self.aborted = False
        self.cleared = False
        self.aggregator = SimpleNamespace(trigger_manual=lambda: True)
        self.service = SimpleNamespace(
            cancel=lambda _question_id=None: False,
            regenerate=lambda style, _question_id=None: style == "shorter",
        )

    async def start(self):
        self.manager = SimpleNamespace(active_backend="local")

    async def stop(self):
        self.stopped = True
        self.manager = None

    async def abort(self):
        self.aborted = True
        self.manager = None

    def clear_session(self):
        self.cleared = True
        self.session_context.clear()

    def pause(self):
        self.pause_called.set()
        return True

    def resume(self):
        self.resume_called.set()
        return True


def test_runtime_serializes_commands_on_its_background_loop():
    sessions = []

    def create_session(*args, **kwargs):
        session = FakeSession(*args, **kwargs)
        sessions.append(session)
        return session

    runtime = CoreRuntime(
        load_config(),
        "config.toml",
        EventBus(),
        session_factory=create_session,
    )
    assert runtime.start_thread()
    try:
        runtime.start_listening().result(timeout=2)
        runtime.start_listening().result(timeout=2)
        assert len(sessions) == 1
        assert runtime.active_backend() == "local"
        assert runtime.force_answer().result(timeout=2)
        assert runtime.regenerate("shorter").result(timeout=2)

        runtime.pause()
        assert sessions[0].pause_called.wait(2)
        assert runtime.pause().result(timeout=2)
        runtime.resume()
        assert sessions[0].resume_called.wait(2)

        runtime.restart(language="pl").result(timeout=2)
        assert sessions[0].stopped
        assert sessions[1].config.stt.language == "pl"
        runtime.stop_listening().result(timeout=2)
        assert sessions[1].stopped
    finally:
        assert runtime.shutdown(timeout_s=2)


def test_clear_session_resets_active_session_and_publishes_confirmation_event():
    sessions = []
    context = SessionContext()
    context.add_text("Session-only reference")
    bus = EventBus()
    cleared = []
    bus.subscribe(SessionCleared, cleared.append)

    def create_session(*args, **kwargs):
        session = FakeSession(*args, **kwargs)
        sessions.append(session)
        return session

    runtime = CoreRuntime(
        load_config(),
        "config.toml",
        bus,
        context,
        session_factory=create_session,
    )
    assert runtime.start_thread()
    try:
        runtime.start_listening().result(timeout=2)
        runtime.clear_session().result(timeout=2)

        assert sessions[0].cleared
        assert context.documents() == ()
        assert len(cleared) == 1
    finally:
        assert runtime.shutdown(timeout_s=2)


def test_cancel_in_progress_listening_start_returns_runtime_to_idle():
    class HangingSession(FakeSession):
        async def start(self):
            await asyncio.sleep(60)

    runtime = CoreRuntime(
        load_config(),
        "config.toml",
        EventBus(),
        session_factory=lambda *args, **kwargs: HangingSession(*args, **kwargs),
        start_timeout_s=5,
    )
    assert runtime.start_thread()
    try:
        start = runtime.start_listening()
        import time
        time.sleep(0.1)
        assert runtime.cancel_start_listening().result(timeout=2)
        try:
            start.result(timeout=1)
        except Exception:
            pass
        assert runtime.active_backend() is None
    finally:
        assert runtime.shutdown(timeout_s=2)
