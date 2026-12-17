import asyncio
from types import SimpleNamespace

import pytest

from copilot.event_bus import EventBus
from copilot.stt.manager import STTManager
from copilot.stt.usage import DeepgramUsageStore


class ClipBackend:
    name = "deepgram"
    terminal_error = None
    terminal_reason = None

    def __init__(self):
        self.streamed_seconds = 0.0
        self.clip_calls = []

    async def start(self, language):
        self.language = language

    async def stop(self):
        pass

    async def abort(self):
        pass

    async def push(self, frame):
        self.streamed_seconds += 0.02

    async def transcribe_clip(self, pcm16, language):
        self.clip_calls.append((pcm16, language))
        return "clip", language


def settings():
    return SimpleNamespace(
        backend="deepgram",
        language="en",
        auto_detect_language=False,
        deepgram_model="nova-3",
        deepgram_url="wss://api.eu.deepgram.com/v1/listen",
        deepgram_budget_minutes=250,
        local=SimpleNamespace(),
    )


@pytest.mark.asyncio
async def test_clip_accounting_survives_later_stream_usage_save(tmp_path):
    backend = ClipBackend()
    store = DeepgramUsageStore(tmp_path / "usage.json")
    manager = STTManager(
        settings(),
        EventBus(),
        backend_factory=lambda _name: backend,
        usage_store=store,
        key_lookup=lambda: "key",
        cloud_available=lambda: True,
    )
    await manager.start("en")

    assert await manager.transcribe_clip(b"\0\0" * 32_000) == ("clip", "en")
    assert store.load() == pytest.approx(2.0)
    await manager.push(b"\0" * 640)
    assert manager.total_streamed_seconds == pytest.approx(2.02)
    await manager.stop()
    assert store.load() == pytest.approx(2.02)


@pytest.mark.asyncio
async def test_clip_does_not_hold_manager_lock_during_transcription(tmp_path):
    entered = asyncio.Event()
    finish = asyncio.Event()

    class SlowBackend(ClipBackend):
        async def transcribe_clip(self, pcm16, language):
            entered.set()
            await finish.wait()
            return "done", language

    backend = SlowBackend()
    manager = STTManager(
        settings(),
        EventBus(),
        backend_factory=lambda _name: backend,
        usage_store=DeepgramUsageStore(tmp_path / "usage.json"),
        key_lookup=lambda: "key",
        cloud_available=lambda: True,
    )
    await manager.start("en")
    clip = asyncio.create_task(manager.transcribe_clip(b"\0\0" * 8000))
    await asyncio.wait_for(entered.wait(), 1)

    await asyncio.wait_for(manager.push(b"\0" * 640), 0.2)
    finish.set()
    assert await clip == ("done", "en")
    await manager.stop()
