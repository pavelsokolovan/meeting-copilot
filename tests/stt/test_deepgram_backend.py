import asyncio
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from copilot.event_bus import EventBus
from copilot.stt.base import STTBackendError
from copilot.stt.deepgram_backend import DeepgramBackend


class FakeSocket:
    def __init__(self):
        self.sent = []
        self.closed = False
        self.close_event = asyncio.Event()
        self.messages = asyncio.Queue()

    async def send(self, data):
        self.sent.append(data)
        if isinstance(data, str):
            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                message = None
            if isinstance(message, dict) and message.get("type") == "CloseStream":
                await self.messages.put(json.dumps({"type": "Metadata"}))
                await self.messages.put(json.dumps({
                    "type": "Results",
                    "start": 0.0,
                    "duration": 0.6,
                    "is_final": True,
                    "speech_final": True,
                    "channel": {
                        "alternatives": [{"transcript": "close flush works"}],
                    },
                }))
                await self.messages.put(RuntimeError("closed"))

    async def recv(self):
        message = await self.messages.get()
        if isinstance(message, Exception):
            raise message
        return message

    async def close(self):
        self.closed = True
        self.close_event.set()


def stt_settings(*, auto_detect_language=False):
    return SimpleNamespace(
        deepgram_model="nova-3",
        deepgram_url="wss://api.eu.deepgram.com/v1/listen",
        language="en",
        auto_detect_language=auto_detect_language,
    )


@pytest.mark.asyncio
async def test_protocol_parameters_auth_and_stop():
    socket = FakeSocket()
    captured = {}
    from copilot.events import TranscriptFinal

    finals = []
    bus = EventBus()
    bus.subscribe(TranscriptFinal, finals.append)

    async def connector(url, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs["additional_headers"]
        return socket

    backend = DeepgramBackend(
        stt_settings(),
        "test-key",
        bus,
        connector=connector,
        clock=lambda: 100.0,
    )
    await backend.start("en")

    parts = urlsplit(captured["url"])
    query = parse_qs(parts.query)
    assert parts.scheme == "wss"
    assert query["model"] == ["nova-3"]
    assert query["language"] == ["en"]
    assert query["encoding"] == ["linear16"]
    assert query["sample_rate"] == ["16000"]
    assert query["channels"] == ["1"]
    assert query["mip_opt_out"] == ["true"]
    assert captured["headers"] == {"Authorization": "Token test-key"}

    frames = [bytes([index]) * 640 for index in range(1, 6)]
    for frame in frames:
        await backend.push(frame)
    await asyncio.sleep(0.03)
    assert b"".join(frames) in socket.sent

    await backend.stop()
    assert {"type": "CloseStream"} in [
        json.loads(item) for item in socket.sent if isinstance(item, str)
    ]
    assert [event.text for event in finals] == ["close flush works"]


@pytest.mark.asyncio
async def test_auto_detect_protocol_parameters():
    socket = FakeSocket()
    captured = {}

    async def connector(url, **kwargs):
        captured["url"] = url
        return socket

    backend = DeepgramBackend(
        stt_settings(auto_detect_language=True),
        "test-key",
        EventBus(),
        connector=connector,
    )
    await backend.start("uk")

    query = parse_qs(urlsplit(captured["url"]).query)
    assert query["language"] == ["multi"]
    assert query["language_hint"] == ["en", "pl", "ru", "uk"]
    assert query["endpointing"] == ["100"]
    await backend.abort()


@pytest.mark.asyncio
async def test_startup_connection_failure_is_terminal():
    async def connector(url, **kwargs):
        raise OSError("network disconnected")

    backend = DeepgramBackend(
        stt_settings(),
        "test-key",
        EventBus(),
        connector=connector,
        sleep=lambda _seconds: asyncio.sleep(0),
    )

    with pytest.raises(STTBackendError, match="Deepgram connection failed"):
        await backend.start("en")

    assert backend.terminal_reason == "retry_limit"
    assert backend.terminal_error is not None


@pytest.mark.asyncio
async def test_receiver_exits_when_reconnect_retries_are_exhausted():
    class ReceiverSpun(BaseException):
        pass

    class ClosedSocket(FakeSocket):
        calls = 0

        async def recv(self):
            self.calls += 1
            if self.calls > 1:
                raise ReceiverSpun("Receiver retried a terminally failed socket")
            raise OSError("Wi-Fi disconnected")

    async def offline_connector(url, **kwargs):
        raise OSError("Wi-Fi still disconnected")

    socket = ClosedSocket()
    backend = DeepgramBackend(
        stt_settings(),
        "test-key",
        EventBus(),
        connector=offline_connector,
        sleep=lambda _seconds: asyncio.sleep(0),
    )
    backend._socket = socket
    backend._started = True

    try:
        await backend._receiver()
        assert socket.calls == 1
        assert backend.terminal_reason == "retry_limit"
    finally:
        await backend.abort()


@pytest.mark.asyncio
async def test_stop_closes_receiver_after_terminal_stream_failure():
    socket = FakeSocket()
    backend = DeepgramBackend(stt_settings(), "test-key", EventBus())
    backend._socket = socket
    backend._started = True
    backend._terminal_error = STTBackendError("terminal failure")

    async def wait_for_cancel():
        await asyncio.Event().wait()

    backend._receiver_task = asyncio.create_task(wait_for_cancel())
    receiver = backend._receiver_task

    await backend.stop()

    assert socket.closed
    assert receiver.cancelled()
    assert backend.terminal_error is not None
