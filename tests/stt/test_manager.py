import asyncio
import json
from types import SimpleNamespace

import pytest

from copilot.event_bus import EventBus
from copilot.events import ErrorEvent, StatusChanged, TranscriptFinal
from copilot.stt.base import STTBackendError
from copilot.stt.deepgram_backend import DeepgramBackend
from copilot.stt.manager import STTManager, STTManagerError
from copilot.stt.usage import DeepgramUsageStore, UsageLedgerError


FRAME = b"\x00" * 640


def make_settings(backend="auto", budget_minutes=1):
    return SimpleNamespace(
        backend=backend,
        language="en",
        deepgram_model="nova-3",
        deepgram_url="wss://api.eu.deepgram.com/v1/listen",
        deepgram_budget_minutes=budget_minutes,
        local=SimpleNamespace(
            model="small",
            compute_type="int8",
            cpu_threads=2,
            vad_silence_ms=700,
            max_utterance_s=15,
        ),
    )


class FakeBackend:
    def __init__(
        self,
        name,
        *,
        seconds_per_frame=0.02,
        start_error=None,
        fail_push=False,
        fail_nonterminal=False,
        stop_seconds=0.0,
        start_gate=None,
        terminal_reason=None,
    ):
        self.name = name
        self.seconds_per_frame = seconds_per_frame
        self.start_error = start_error
        self.fail_push = fail_push
        self.fail_nonterminal = fail_nonterminal
        self.stop_seconds = stop_seconds
        self.start_gate = start_gate
        self.frames = []
        self.lossless_frames = []
        self.streamed_seconds = 0.0
        self.terminal_error = None
        self.terminal_reason = terminal_reason
        self.started = False
        self.stopped = False
        self.aborted = False

    async def start(self, language):
        if self.start_gate is not None:
            await self.start_gate.wait()
        if self.start_error is not None:
            raise self.start_error
        self.started = True

    async def push(self, frame):
        if self.fail_nonterminal:
            raise STTBackendError("recoverable provider error")
        if self.fail_push:
            self.terminal_error = STTBackendError("cloud stream failed")
            self.terminal_reason = "retry_limit"
            raise self.terminal_error
        self.frames.append(frame)
        if self.name == "deepgram":
            self.streamed_seconds += self.seconds_per_frame

    async def push_lossless(self, frame):
        self.lossless_frames.append(frame)
        await self.push(frame)

    async def stop(self):
        self.stopped = True
        self.streamed_seconds += self.stop_seconds
        self.started = False

    async def abort(self):
        self.aborted = True
        self.started = False


def make_manager(
    tmp_path,
    *,
    mode="auto",
    api_key="test-key",
    cloud=True,
    usage_path=None,
    usage_store=None,
    factory=None,
    budget_minutes=1,
):
    created = []

    def backend_factory(name):
        backend = factory(name) if factory is not None else FakeBackend(name)
        created.append(backend)
        return backend

    manager = STTManager(
        make_settings(mode, budget_minutes),
        EventBus(),
        backend_factory=backend_factory,
        usage_store=usage_store or DeepgramUsageStore(
            usage_path or tmp_path / "usage.json"
        ),
        key_lookup=lambda: api_key,
        cloud_available=lambda: cloud,
    )
    return manager, created


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("api_key", "cloud", "usage", "expected_reason"),
    [
        (None, True, 0, "DEEPGRAM_API_KEY"),
        ("test-key", False, 0, "stt-cloud"),
        ("test-key", True, 60, "budget"),
    ],
)
async def test_auto_selects_local_when_cloud_is_not_usable(
    tmp_path,
    api_key,
    cloud,
    usage,
    expected_reason,
):
    store = DeepgramUsageStore(tmp_path / "usage.json")
    if usage:
        store.save(usage)
    manager, created = make_manager(
        tmp_path,
        api_key=api_key,
        cloud=cloud,
        usage_store=store,
    )
    statuses = []
    manager.event_bus.subscribe(StatusChanged, statuses.append)

    await manager.start("en")

    assert manager.active_backend == "local"
    assert [backend.name for backend in created] == ["local"]
    assert expected_reason in statuses[0].detail
    await manager.stop()


@pytest.mark.asyncio
async def test_auto_initial_local_start_starts_cloud_recovery(tmp_path):
    manager, _ = make_manager(
        tmp_path,
        mode="auto",
        api_key=None,
        cloud=True,
    )

    await manager.start("en")

    assert manager.active_backend == "local"
    assert manager._cloud_recovery_task is not None
    assert not manager._cloud_recovery_task.done()
    await manager.stop()
    assert manager._cloud_recovery_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("backend_name", ["local", "deepgram"])
async def test_start_publishes_ready_after_active_backend_is_set(
    tmp_path,
    backend_name,
):
    manager, _ = make_manager(tmp_path, mode=backend_name)
    statuses = []
    manager.event_bus.subscribe(StatusChanged, statuses.append)

    await manager.start("en")

    assert manager.active_backend == backend_name
    assert any(
        event.state == "ready" and f"backend={backend_name};" in event.detail
        for event in statuses
    )
    await manager.stop()


@pytest.mark.asyncio
async def test_explicit_deepgram_requires_key_and_cloud_extra(tmp_path):
    manager, created = make_manager(
        tmp_path,
        mode="deepgram",
        api_key=None,
    )

    with pytest.raises(STTManagerError, match="DEEPGRAM_API_KEY"):
        await manager.start("en")
    assert created == []


@pytest.mark.asyncio
async def test_corrupt_usage_ledger_fails_closed_for_auto_and_blocks_cloud(
    tmp_path,
):
    path = tmp_path / "usage.json"
    path.write_text("{bad", encoding="utf-8")

    manager, _ = make_manager(tmp_path, usage_path=path)
    errors = []
    manager.event_bus.subscribe(ErrorEvent, errors.append)
    await manager.start("en")
    assert manager.active_backend == "local"
    assert errors and "ledger" in errors[0].message
    await manager.stop()

    explicit, _ = make_manager(tmp_path, mode="deepgram", usage_path=path)
    with pytest.raises(STTManagerError, match="ledger"):
        await explicit.start("en")


@pytest.mark.asyncio
async def test_auto_startup_failure_cleans_cloud_then_starts_local(tmp_path):
    cloud_backend = FakeBackend(
        "deepgram",
        start_error=STTBackendError("connection failed"),
        terminal_reason="retry_limit",
    )
    local_backend = FakeBackend("local")
    backends = {"deepgram": cloud_backend, "local": local_backend}
    manager, _ = make_manager(tmp_path, factory=backends.__getitem__)
    statuses = []
    manager.event_bus.subscribe(StatusChanged, statuses.append)

    await manager.start("en")

    assert cloud_backend.aborted
    assert manager.active_backend == "local"
    assert any(event.state == "switching" for event in statuses)
    assert any(
        event.state == "ready" and "reason=Deepgram startup failed" in event.detail
        for event in statuses
    )
    await manager.stop()


@pytest.mark.asyncio
async def test_auto_recovers_to_deepgram_when_connectivity_returns(tmp_path):
    local_backend = FakeBackend("local")
    cloud_backend = FakeBackend("deepgram")
    backends = {"deepgram": cloud_backend, "local": local_backend}
    manager, _ = make_manager(
        tmp_path,
        mode="auto",
        factory=backends.__getitem__,
    )

    await manager.start("en")
    assert manager.active_backend == "deepgram"

    await manager._fallback_to_local(
        "Deepgram connection failed",
        graceful=False,
    )
    assert manager.active_backend == "local"

    assert await manager._recover_cloud_once()
    assert manager.active_backend == "deepgram"
    await manager.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ready", "failed", "cancelled"])
async def test_cloud_probe_keeps_local_audio_running_and_cleans_up(tmp_path, outcome):
    gate = asyncio.Event()
    entered = asyncio.Event()
    local = FakeBackend("local")
    initial_cloud = FakeBackend("deepgram", fail_push=True)

    class Probe(FakeBackend):
        async def start(self, language):
            entered.set()
            await super().start(language)

    candidate = Probe(
        "deepgram",
        start_gate=gate,
        start_error=STTBackendError("still offline") if outcome == "failed" else None,
    )
    clouds = iter([initial_cloud, candidate])
    manager, _ = make_manager(
        tmp_path,
        factory=lambda name: next(clouds) if name == "deepgram" else local,
    )
    await manager.start("en")
    await manager.push(FRAME)
    task = asyncio.create_task(manager._recover_cloud_once())
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        await asyncio.wait_for(manager.push(FRAME), timeout=0.1)
        assert local.frames == [FRAME, FRAME]
        assert not local.stopped
        assert not local.aborted
        if outcome == "cancelled":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            gate.set()
            assert await task is (outcome == "ready")
        assert manager.active_backend == ("deepgram" if outcome == "ready" else "local")
        assert candidate.aborted is (outcome != "ready")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await manager.abort()


@pytest.mark.asyncio
async def test_recovered_cloud_receives_audio_while_local_finishes_transcription(tmp_path):
    finishing = asyncio.Event()
    finish = asyncio.Event()

    class Local(FakeBackend):
        async def stop(self):
            finishing.set()
            await finish.wait()
            await super().stop()

    local = Local("local")
    clouds = iter([FakeBackend("deepgram", fail_push=True), FakeBackend("deepgram")])
    manager, created = make_manager(
        tmp_path,
        factory=lambda name: next(clouds) if name == "deepgram" else local,
    )
    await manager.start("en")
    await manager.push(FRAME)
    task = asyncio.create_task(manager._recover_cloud_once())
    try:
        await asyncio.wait_for(finishing.wait(), timeout=1)
        assert manager.active_backend == "deepgram"
        await asyncio.wait_for(manager.push(FRAME), timeout=0.1)
        assert created[-1].frames == [FRAME]
        finish.set()
        assert await task
    finally:
        finish.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await manager.abort()


@pytest.mark.asyncio
async def test_real_cloud_disconnect_falls_back_and_scheduled_recovery_transcribes(tmp_path):
    class Socket:
        def __init__(self):
            self.messages = asyncio.Queue()
            self.sent = []
            self.closed = False

        async def recv(self):
            item = await self.messages.get()
            if isinstance(item, Exception):
                raise item
            return item

        async def send(self, item):
            self.sent.append(item)

        async def close(self):
            self.closed = True

    online = True
    sockets = []
    clouds = []
    bus = EventBus()
    offline_probe = asyncio.Event()
    recovered = asyncio.Event()
    transcript_ready = asyncio.Event()
    finals = []

    def on_final(event):
        finals.append(event.text)
        transcript_ready.set()

    bus.subscribe(TranscriptFinal, on_final)
    bus.subscribe(
        StatusChanged,
        lambda event: recovered.set() if "cloud recovered" in event.detail else None,
    )

    class Local(FakeBackend):
        async def push(self, frame):
            await super().push(frame)
            bus.publish(TranscriptFinal("offline transcript", "en", 0, 1))

    local = Local("local")

    async def connector(url, **kwargs):
        if not online:
            if len(clouds) > 1:
                offline_probe.set()
            raise OSError("Wi-Fi disconnected")
        socket = Socket()
        sockets.append(socket)
        return socket

    def factory(name):
        if name == "local":
            return local
        backend = DeepgramBackend(
            make_settings(), "test-key", bus,
            connector=connector,
            sleep=lambda _seconds: asyncio.sleep(0),
        )
        clouds.append(backend)
        return backend

    manager = STTManager(
        make_settings(), bus, backend_factory=factory,
        usage_store=DeepgramUsageStore(tmp_path / "usage.json"),
        key_lookup=lambda: "test-key",
        cloud_available=lambda: True,
    )
    manager._cloud_recovery_interval_s = 0.01
    await manager.start("en")
    try:
        online = False
        await sockets[0].messages.put(OSError("connection lost"))
        await asyncio.wait_for(asyncio.shield(clouds[0]._receiver_task), timeout=1)
        assert clouds[0].terminal_reason == "retry_limit"
        await asyncio.wait_for(manager.push(FRAME), timeout=1)
        assert manager.active_backend == "local"
        assert sockets[0].closed
        assert finals == ["offline transcript"]

        await asyncio.wait_for(offline_probe.wait(), timeout=1)
        await asyncio.wait_for(manager.push(FRAME), timeout=0.1)
        assert local.frames == [FRAME, FRAME]
        assert not local.stopped
        online = True
        await asyncio.wait_for(recovered.wait(), timeout=1)
        assert manager.active_backend == "deepgram"
        assert local.stopped
        await manager.push(FRAME)
        transcript_ready.clear()
        await sockets[-1].messages.put(json.dumps({
            "type": "Results", "start": 0, "duration": 1,
            "is_final": True, "speech_final": True,
            "channel": {"alternatives": [{"transcript": "cloud transcript"}]},
        }))
        await asyncio.wait_for(transcript_ready.wait(), timeout=1)
        assert finals == ["offline transcript", "offline transcript", "cloud transcript"]
    finally:
        await manager.abort()
    assert all(socket.closed for socket in sockets)
    assert manager._cloud_recovery_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("already_local", [False, True])
async def test_manual_local_selection_disables_cloud_recovery(tmp_path, already_local):
    manager, created = make_manager(tmp_path)
    await manager.start("en")
    if already_local:
        created[0].fail_push = True
        await manager.push(FRAME)
    await manager.switch_backend("local")
    assert not await manager._recover_cloud_once()
    assert [backend.name for backend in created] == ["deepgram", "local"]
    await manager.abort()


@pytest.mark.asyncio
async def test_auto_runtime_failure_delivers_triggering_frame_once_to_local(tmp_path):
    cloud_backend = FakeBackend("deepgram", fail_push=True)
    local_backend = FakeBackend("local")
    backends = {"deepgram": cloud_backend, "local": local_backend}
    manager, _ = make_manager(tmp_path, factory=backends.__getitem__)

    await manager.start("en")
    await manager.push(FRAME)

    assert cloud_backend.aborted
    assert cloud_backend.frames == []
    assert local_backend.frames == [FRAME]
    assert manager.active_backend == "local"
    await manager.stop()


@pytest.mark.asyncio
async def test_auto_does_not_fallback_for_nonterminal_backend_error(tmp_path):
    cloud_backend = FakeBackend("deepgram", fail_nonterminal=True)
    manager, _ = make_manager(
        tmp_path,
        factory=lambda name: cloud_backend,
    )
    await manager.start("en")

    with pytest.raises(STTBackendError, match="recoverable provider error"):
        await manager.push(FRAME)

    assert manager.active_backend == "deepgram"
    await manager.stop()


@pytest.mark.asyncio
async def test_auto_does_not_hide_invalid_cloud_configuration(tmp_path):
    cloud_backend = FakeBackend(
        "deepgram",
        start_error=STTBackendError("invalid cloud URL"),
    )
    local_backend = FakeBackend("local")
    backends = {"deepgram": cloud_backend, "local": local_backend}
    manager, _ = make_manager(tmp_path, factory=backends.__getitem__)

    with pytest.raises(STTBackendError, match="invalid cloud URL"):
        await manager.start("en")

    assert cloud_backend.aborted
    assert local_backend.started is False
    assert manager.active_backend is None


@pytest.mark.asyncio
async def test_auto_observes_receiver_terminal_failure_on_next_push(tmp_path):
    cloud_backend = FakeBackend("deepgram")
    local_backend = FakeBackend("local")
    backends = {"deepgram": cloud_backend, "local": local_backend}
    manager, _ = make_manager(tmp_path, factory=backends.__getitem__)
    await manager.start("en")
    cloud_backend.terminal_error = STTBackendError("terminal failure")
    cloud_backend.terminal_reason = "retry_limit"

    await manager.push(FRAME)

    assert cloud_backend.aborted
    assert local_backend.frames == [FRAME]
    assert manager.active_backend == "local"
    await manager.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("sent_seconds", [60.0, 60.02])
async def test_budget_fallback_accounts_sent_frames_and_routes_next_frame_local(
    tmp_path,
    sent_seconds,
):
    cloud_backend = FakeBackend("deepgram", seconds_per_frame=sent_seconds)
    local_backend = FakeBackend("local")
    backends = {"deepgram": cloud_backend, "local": local_backend}
    manager, _ = make_manager(tmp_path, factory=backends.__getitem__)

    await manager.start("en")
    await manager.push(FRAME)
    await manager.push(FRAME)

    assert manager.active_backend == "local"
    assert cloud_backend.frames == [FRAME]
    assert local_backend.frames == [FRAME]
    assert manager.total_streamed_seconds == sent_seconds
    await manager.stop()


@pytest.mark.asyncio
async def test_usage_delta_is_persisted_once_and_stop_flushes_final_delta(tmp_path):
    cloud_backend = FakeBackend(
        "deepgram",
        seconds_per_frame=0.02,
        stop_seconds=0.01,
    )
    manager, _ = make_manager(
        tmp_path,
        factory=lambda name: cloud_backend,
        mode="deepgram",
    )

    await manager.start("en")
    await manager.push(FRAME)
    await manager.push(FRAME)
    assert manager.total_streamed_seconds == pytest.approx(0.04)

    await manager.stop()

    assert DeepgramUsageStore(tmp_path / "usage.json").load() == pytest.approx(0.05)


@pytest.mark.asyncio
async def test_abort_persists_only_audio_already_sent(tmp_path):
    cloud_backend = FakeBackend("deepgram", seconds_per_frame=0.04)
    manager, _ = make_manager(
        tmp_path,
        factory=lambda name: cloud_backend,
        mode="deepgram",
    )
    await manager.start("en")
    await manager.push(FRAME)

    await manager.abort()

    assert DeepgramUsageStore(tmp_path / "usage.json").load() == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_budget_transition_flushes_final_cloud_usage(tmp_path):
    cloud_backend = FakeBackend(
        "deepgram",
        seconds_per_frame=60.0,
        stop_seconds=0.5,
    )
    local_backend = FakeBackend("local")
    backends = {"deepgram": cloud_backend, "local": local_backend}
    manager, _ = make_manager(tmp_path, factory=backends.__getitem__)
    await manager.start("en")

    await manager.push(FRAME)

    assert manager.active_backend == "local"
    assert manager.total_streamed_seconds == pytest.approx(60.5)
    assert DeepgramUsageStore(tmp_path / "usage.json").load() == pytest.approx(60.5)
    await manager.stop()


@pytest.mark.asyncio
async def test_manual_over_budget_override_is_visible_and_can_switch_back(tmp_path):
    store = DeepgramUsageStore(tmp_path / "usage.json")
    store.save(60)
    local_backend = FakeBackend("local")
    cloud_backend = FakeBackend("deepgram", seconds_per_frame=0.02)
    backends = {"local": local_backend, "deepgram": cloud_backend}
    manager, _ = make_manager(
        tmp_path,
        factory=backends.__getitem__,
        usage_store=store,
    )
    statuses = []
    manager.event_bus.subscribe(StatusChanged, statuses.append)

    await manager.start("en")
    await manager.switch_backend("deepgram")
    await manager.push(FRAME)

    assert manager.active_backend == "deepgram"
    assert any("manual override of soft usage budget" in event.detail for event in statuses)
    assert manager.total_streamed_seconds == pytest.approx(60.02)
    await manager.switch_backend("local")
    assert manager.active_backend == "local"
    await manager.stop()


@pytest.mark.asyncio
async def test_failed_manual_switch_restores_healthy_provider(tmp_path):
    local_backends = []

    def factory(name):
        if name == "deepgram":
            return FakeBackend(
                name,
                start_error=STTBackendError("cannot connect"),
            )
        backend = FakeBackend(name)
        local_backends.append(backend)
        return backend

    manager, _ = make_manager(tmp_path, mode="local", factory=factory)
    await manager.start("en")

    with pytest.raises(STTManagerError, match="remains active"):
        await manager.switch_backend("deepgram")

    assert manager.active_backend == "local"
    assert len(local_backends) == 2
    await manager.push(FRAME)
    assert local_backends[-1].frames == [FRAME]
    await manager.stop()


@pytest.mark.asyncio
async def test_same_backend_switch_is_a_no_op(tmp_path):
    manager, created = make_manager(tmp_path, mode="local")
    await manager.start("en")

    await manager.switch_backend("local")

    assert len(created) == 1
    assert manager.active_backend == "local"
    await manager.stop()


@pytest.mark.asyncio
async def test_lifecycle_is_idempotent_where_supported_and_restartable(tmp_path):
    manager, created = make_manager(tmp_path, mode="local")

    await manager.start("en")
    with pytest.raises(STTManagerError, match="already active"):
        await manager.start("en")
    await manager.stop()
    await manager.stop()
    await manager.start("en")
    assert manager.active_backend == "local"
    assert len(created) == 2
    await manager.abort()
    await manager.abort()


@pytest.mark.asyncio
async def test_switch_lock_serializes_push_until_new_provider_is_ready(tmp_path):
    gate = asyncio.Event()
    local_backend = FakeBackend("local")
    cloud_backend = FakeBackend("deepgram", start_gate=gate)
    backends = {"local": local_backend, "deepgram": cloud_backend}
    manager, _ = make_manager(
        tmp_path,
        mode="local",
        factory=backends.__getitem__,
    )
    await manager.start("en")

    switching = asyncio.create_task(manager.switch_backend("deepgram"))
    await asyncio.sleep(0)
    pushing = asyncio.create_task(manager.push(FRAME))
    await asyncio.sleep(0)
    assert not pushing.done()
    gate.set()
    await switching
    await pushing

    assert local_backend.frames == []
    assert cloud_backend.frames == [FRAME]
    await manager.stop()


@pytest.mark.asyncio
async def test_cancelled_switch_cleans_target_and_restores_old_provider(tmp_path):
    gate = asyncio.Event()
    local_backends = []

    def factory(name):
        if name == "deepgram":
            return FakeBackend(name, start_gate=gate)
        backend = FakeBackend(name)
        local_backends.append(backend)
        return backend

    manager, _ = make_manager(
        tmp_path,
        mode="local",
        factory=factory,
    )
    await manager.start("en")
    switching = asyncio.create_task(manager.switch_backend("deepgram"))
    await asyncio.sleep(0)
    switching.cancel()

    with pytest.raises(asyncio.CancelledError):
        await switching

    assert manager.active_backend == "local"
    await manager.push(FRAME)
    assert local_backends[-1].frames == [FRAME]
    await manager.stop()


@pytest.mark.asyncio
async def test_invalid_frame_does_not_trigger_fallback(tmp_path):
    cloud_backend = FakeBackend("deepgram")
    manager, _ = make_manager(
        tmp_path,
        factory=lambda name: cloud_backend,
    )
    await manager.start("en")

    with pytest.raises(ValueError, match="640-byte"):
        await manager.push(b"bad")

    assert manager.active_backend == "deepgram"
    await manager.stop()


@pytest.mark.asyncio
async def test_backend_with_ledger_write_error_is_stopped_and_manager_fails(tmp_path):
    class BrokenStore:
        def load(self):
            return 0

        def save(self, total):
            raise UsageLedgerError("ledger write failed")

    cloud_backend = FakeBackend("deepgram")
    manager, _ = make_manager(
        tmp_path,
        factory=lambda name: cloud_backend,
        mode="deepgram",
        usage_store=BrokenStore(),
    )
    errors = []
    manager.event_bus.subscribe(ErrorEvent, errors.append)
    await manager.start("en")

    with pytest.raises(UsageLedgerError):
        await manager.push(FRAME)

    assert cloud_backend.aborted
    assert manager.active_backend is None
    assert errors and errors[-1].recoverable is False
