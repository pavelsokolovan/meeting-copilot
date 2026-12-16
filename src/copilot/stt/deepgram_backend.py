"""Deepgram Nova-3 streaming speech-to-text backend."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from itertools import islice
import logging
import time
from collections import deque
from collections.abc import Callable
from urllib.parse import urlencode, urlsplit

from ..audio.base import AUDIO_FRAME_BYTES
from ..config import SttSettings
from ..event_bus import EventBus
from ..events import ErrorEvent, StatusChanged
from .base import STTBackendError
from .deepgram_messages import DeepgramUtterance


_logger = logging.getLogger("copilot.stt")
_MAX_BUFFER_FRAMES = 500
_FRAME_DURATION = 0.02


class DeepgramBackend:
    name = "deepgram"

    def __init__(
        self,
        settings: SttSettings,
        api_key: str,
        event_bus: EventBus,
        *,
        lossless: bool = False,
        connector: Callable | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] | None = None,
        latency_callback: Callable[[float], None] | None = None,
    ) -> None:
        self.model_name = getattr(settings, "deepgram_model", "nova-3")
        self.deepgram_url = getattr(
            settings,
            "deepgram_url",
            "wss://api.eu.deepgram.com/v1/listen",
        )
        self.language = getattr(settings, "language", "en")
        self.auto_detect_language = getattr(
            settings, "auto_detect_language", False
        )
        self.event_bus = event_bus
        self.lossless = lossless
        self._api_key = api_key
        self._connector = connector
        self._clock = clock
        self._sleep = sleep
        self._latency_callback = latency_callback

        self._socket = None
        self._started = False
        self._stopping = False
        self._aborted = False
        self._terminal_error: STTBackendError | None = None
        self._terminal_reason: str | None = None
        self._sender_task: asyncio.Task | None = None
        self._receiver_task: asyncio.Task | None = None
        self._reconnect_lock = asyncio.Lock()
        self._reconnects = 0
        self._connected_at: float | None = None
        self._connection_frame_start = 0
        self._pending: deque[tuple[int, bytes]] = deque()
        self._pushed_frames = 0
        self._sent_frames = 0
        self._dropped_frames = 0
        self._last_sent_at = 0.0
        self._last_overflow_event_at: float | None = None
        self._arrival_times: deque[tuple[int, float]] = deque()
        self._utterance = DeepgramUtterance(
            settings.language,
            auto_detect=self.auto_detect_language,
        )
        self._last_partial_text: str | None = None
        self._unknown_messages = 0
        self._batch_started_at: float | None = None

    @property
    def streamed_seconds(self) -> float:
        return self._sent_frames * _FRAME_DURATION

    @property
    def terminal_error(self) -> STTBackendError | None:
        return self._terminal_error

    @property
    def terminal_reason(self) -> str | None:
        return self._terminal_reason

    @property
    def dropped_frames(self) -> int:
        return self._dropped_frames

    def _sleep_for(self, seconds: float):
        if self._sleep is not None:
            return self._sleep(seconds)
        return asyncio.sleep(seconds)

    def _url(self) -> str:
        parts = urlsplit(self.deepgram_url)
        if parts.scheme != "wss":
            raise STTBackendError("Deepgram URL must start with wss://")
        parameters = {
            "model": self.model_name,
            "language": (
                "multi" if self.auto_detect_language else self.language
            ),
            "encoding": "linear16",
            "sample_rate": "16000",
            "channels": "1",
            "interim_results": "true",
            "endpointing": (
                "100" if self.auto_detect_language else "300"
            ),
            "utterance_end_ms": "1000",
            "vad_events": "true",
            "smart_format": "true",
            "punctuate": "true",
            "mip_opt_out": "true",
        }
        if self.auto_detect_language:
            parameters["language_hint"] = ["en", "pl", "ru", "uk"]
        query = urlencode(parameters, doseq=True)
        return f"{parts.scheme}://{parts.netloc}{parts.path}?{query}"

    async def start(self, language: str) -> None:
        if language not in {"pl", "en", "ru", "uk"}:
            raise STTBackendError(
                f"Unsupported language {language!r}; expected pl, en, ru, or uk"
            )
        if self._started:
            raise STTBackendError("Deepgram backend is already started")

        self.language = language
        self._utterance = DeepgramUtterance(
            language,
            auto_detect=self.auto_detect_language,
        )
        self._started = True
        self._stopping = False
        self._aborted = False
        self._terminal_error = None
        self._terminal_reason = None
        self._pending.clear()
        self._pushed_frames = 0
        self._sent_frames = 0
        self._dropped_frames = 0
        self._arrival_times.clear()
        self._last_partial_text = None
        self._unknown_messages = 0
        self._connection_frame_start = 0
        self._last_sent_at = self._clock()
        self.event_bus.publish(
            StatusChanged("stt", "connecting", "backend=deepgram")
        )

        try:
            await self._connect_with_retry(initial=True)
        except STTBackendError:
            self._started = False
            raise

        self._sender_task = asyncio.create_task(self._sender())
        self._receiver_task = asyncio.create_task(self._receiver())
        self._sender_task.add_done_callback(self._task_done)
        self._receiver_task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task) -> None:
        if self._stopping or self._aborted or task.cancelled():
            return
        try:
            error = task.exception()
        except asyncio.CancelledError:
            return
        if error is not None:
            self._terminal_async_now(
                "Deepgram sender or receiver exited unexpectedly",
                "retry_limit",
            )

    def _terminal_async_now(self, message: str, detail: str) -> None:
        if self._terminal_error is not None:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._terminal_async(message, detail))
        except RuntimeError:
            self._terminal(message, detail)

    async def push(self, pcm16: bytes) -> None:
        if len(pcm16) != AUDIO_FRAME_BYTES:
            raise ValueError(
                f"Expected one {AUDIO_FRAME_BYTES}-byte PCM frame, got {len(pcm16)}"
            )
        if not self._started:
            raise STTBackendError("Deepgram backend is not started")
        if self._terminal_error is not None:
            raise STTBackendError("Deepgram stream has failed")

        frame_index = self._pushed_frames
        self._pushed_frames += 1
        self._arrival_times.append((frame_index, self._clock()))
        cutoff = self._clock() - 60.0
        while self._arrival_times and self._arrival_times[0][1] < cutoff:
            self._arrival_times.popleft()

        if len(self._pending) >= _MAX_BUFFER_FRAMES:
            self._pending.popleft()
            self._dropped_frames += 1
            now = self._clock()
            if (
                self._last_overflow_event_at is None
                or now - self._last_overflow_event_at >= 1.0
            ):
                self._last_overflow_event_at = now
                self.event_bus.publish(
                    ErrorEvent(
                        "stt",
                        "STT backlog full; dropped the oldest audio frame "
                        f"({self._dropped_frames} dropped total).",
                        True,
                    )
                )
        self._pending.append((frame_index, pcm16))
        if self._batch_started_at is None:
            self._batch_started_at = self._clock()

    async def stop(self) -> None:
        if not self._started:
            return
        if self._stopping:
            return
        self._stopping = True

        if self._sender_task is not None:
            self._sender_task.cancel()
            await asyncio.gather(self._sender_task, return_exceptions=True)
            self._sender_task = None

        if self._terminal_error is None:
            if self._socket is not None:
                await self._flush_pending()
                try:
                    await self._socket.send(json.dumps({"type": "CloseStream"}))
                except Exception:
                    pass

                if self._receiver_task is not None:
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(self._receiver_task),
                            timeout=5.0,
                        )
                    except asyncio.TimeoutError:
                        await self._close_socket()
                        await asyncio.gather(
                            self._receiver_task,
                            return_exceptions=True,
                        )
                    self._receiver_task = None
        else:
            await self._close_socket()
            if self._receiver_task is not None:
                self._receiver_task.cancel()
                await asyncio.gather(self._receiver_task, return_exceptions=True)
                self._receiver_task = None

        final = self._utterance.emit_final()
        if final is not None:
            self._publish_final(final)

        self._finish_lifecycle()
        streamed = self.streamed_seconds
        _logger.info(
            "Deepgram stopped; streamed_seconds=%.2f dropped_frames=%d",
            streamed,
            self._dropped_frames,
        )
        self.event_bus.publish(
            StatusChanged(
                "stt",
                "stopped",
                f"backend=deepgram, streamed_seconds={streamed:.2f}, "
                f"dropped_frames={self._dropped_frames}",
            )
        )

    async def abort(self) -> None:
        if not self._started:
            return
        self._aborted = True
        if self._sender_task is not None:
            self._sender_task.cancel()
            await asyncio.gather(self._sender_task, return_exceptions=True)
            self._sender_task = None
        if self._receiver_task is not None:
            self._receiver_task.cancel()
            await asyncio.gather(self._receiver_task, return_exceptions=True)
            self._receiver_task = None
        await self._close_socket()
        self._finish_lifecycle()
        self.event_bus.publish(
            StatusChanged(
                "stt",
                "stopped",
                f"backend=deepgram; aborted, dropped_frames={self._dropped_frames}",
            )
        )

    async def _connect_once(self) -> object:
        try:
            import websockets
        except ImportError as exc:
            raise self._terminal(
                'Deepgram cloud extra is unavailable. Install with '
                'python -m pip install -e ".[stt-cloud]".',
                "unavailable",
            ) from exc

        if self._pending:
            self._connection_frame_start = self._pending[0][0]
        else:
            self._connection_frame_start = self._pushed_frames

        kwargs = {
            "open_timeout": 10,
            "ping_interval": 5,
            "ping_timeout": 5,
        }
        if self._connector is not None:
            connect = self._connector
        else:
            connect = websockets.connect

        try:
            try:
                return await connect(
                    self._url(),
                    additional_headers={
                        "Authorization": f"Token {self._api_key}",
                    },
                    **kwargs,
                )
            except TypeError as exc:
                if "additional_headers" not in str(exc):
                    raise
                return await connect(
                    self._url(),
                    extra_headers={
                        "Authorization": f"Token {self._api_key}",
                    },
                    **kwargs,
                )
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if status_code is None:
                response = getattr(exc, "response", None)
                status_code = getattr(response, "status_code", None)

            request_id = getattr(exc, "headers", None)
            if request_id is not None:
                _logger.info(
                    "Deepgram connect response; status=%s",
                    status_code if status_code is not None else "unknown",
                )
                get_header = getattr(request_id, "get", None)
                if get_header is not None:
                    dg_request_id = get_header("dg-request-id")
                    dg_error = get_header("dg-error")
                    if dg_request_id:
                        _logger.info("Deepgram response; dg-request-id=%s", dg_request_id)
                    if dg_error:
                        _logger.info("Deepgram response; dg-error=%s", dg_error)

            if status_code in (401, 403):
                return self._terminal(
                    "Deepgram rejected the API key",
                    "rejected",
                )
            if status_code == 402:
                return self._terminal("Deepgram credit exhausted", "credit")
            if status_code == 400:
                return self._terminal(
                    "Deepgram configuration or audio-format error",
                    "configuration",
                )

            raise exc

    async def _connect_with_retry(self, *, initial: bool) -> None:
        backoffs = (0.5, 1.0, 2.0)
        for attempt in range(4):
            if attempt:
                self.event_bus.publish(
                    StatusChanged(
                        "stt",
                        "reconnecting",
                        f"attempt={attempt}",
                    )
                )
            try:
                socket = await asyncio.wait_for(
                    self._connect_once(),
                    timeout=10.0,
                )
                if isinstance(socket, STTBackendError):
                    raise socket
                self._socket = socket
                self._connected_at = self._clock()
                self._reconnects = 0
                self.event_bus.publish(
                    StatusChanged(
                        "stt",
                        "ready",
                        f"backend=deepgram, model={self.model_name}, "
                        f"language={self.language}, "
                        f"auto_detect={str(self.auto_detect_language).lower()}, "
                        f"host={urlsplit(self.deepgram_url).netloc}",
                    )
                )
                return
            except STTBackendError:
                raise
            except Exception as exc:
                if attempt >= 3:
                    error = await self._terminal_async(
                        "Deepgram connection failed after retries",
                        "retry_limit",
                    )
                    raise error
                await self._sleep_for(backoffs[attempt])

    def _terminal(self, message: str, detail: str) -> STTBackendError:
        error = STTBackendError(message)
        self._terminal_error = error
        self._terminal_reason = detail
        _logger.warning("Deepgram stream failed reason=%s: %s", detail, message)
        self.event_bus.publish(ErrorEvent("stt", message, False))
        self.event_bus.publish(StatusChanged("stt", "failed", detail))
        return error

    async def _terminal_async(
        self,
        message: str,
        detail: str,
    ) -> STTBackendError:
        return self._terminal(message, detail)

    async def _sender(self) -> None:
        while not self._stopping and self._terminal_error is None:
            await asyncio.sleep(0.02)
            if self._socket is None or self._terminal_error is not None:
                continue

            now = self._clock()
            frames = [
                frame
                for _, frame in islice(self._pending, 5)
            ]

            batch_ready = len(frames) == 5
            if (
                frames
                and self._batch_started_at is not None
                and now - self._batch_started_at >= 0.1
            ):
                batch_ready = True

            if batch_ready:
                try:
                    await self._socket.send(b"".join(frames))
                    for _ in range(len(frames)):
                        self._pending.popleft()
                    self._sent_frames += len(frames)
                    self._last_sent_at = now
                    self._batch_started_at = (
                        self._clock() if self._pending else None
                    )
                except Exception:
                    await self._handle_send_failure()

            if now - self._last_sent_at >= 4.0:
                try:
                    await self._socket.send(json.dumps({"type": "KeepAlive"}))
                    self._last_sent_at = now
                except Exception:
                    await self._handle_send_failure()

    async def _flush_pending(self) -> None:
        if self._socket is None:
            return
        while self._pending:
            frames = [
                frame
                for _, frame in islice(self._pending, 5)
            ]
            if not frames:
                break
            try:
                await self._socket.send(b"".join(frames))
                for _ in range(len(frames)):
                    self._pending.popleft()
                self._sent_frames += len(frames)
                self._last_sent_at = self._clock()
            except Exception:
                break

    async def _receiver(self) -> None:
        while not self._aborted and self._terminal_error is None:
            if self._socket is None:
                await self._sleep_for(0.02)
                continue
            failed_socket = self._socket
            try:
                data = await failed_socket.recv()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._stopping:
                    return
                await self._handle_receive_failure(exc, failed_socket=failed_socket)
                continue

            if isinstance(data, bytes):
                continue
            try:
                message = json.loads(data)
            except (json.JSONDecodeError, TypeError):
                self._unknown_messages += 1
                _logger.info("Ignored invalid JSON from Deepgram")
                continue
            if not isinstance(message, dict):
                self._unknown_messages += 1
                _logger.info("Ignored unknown Deepgram message")
                continue

            await self._handle_message(message)

    async def _handle_message(self, message: dict) -> None:
        message_type = message.get("type")
        if message_type in (None, "SpeechStarted"):
            if message_type is None:
                self._unknown_messages += 1
                _logger.info("Ignored unknown Deepgram message")
            return
        if message_type == "Metadata":
            request_id = message.get("request_id")
            duration = message.get("duration")
            _logger.info(
                "Deepgram metadata; request_id=%s duration=%s",
                request_id if request_id is not None else "unknown",
                duration if duration is not None else "unknown",
            )
            return
        if message_type == "Error":
            error_type = message.get("type")
            variant = message.get("variant")
            _logger.info(
                "Deepgram error; type=%s variant=%s",
                error_type if isinstance(error_type, str) else "unknown",
                variant if isinstance(variant, str) else "unknown",
            )
            self.event_bus.publish(
                ErrorEvent("stt", "Deepgram reported a recoverable stream error", True)
            )
            return
        if message_type not in ("Results", "UtteranceEnd"):
            self._unknown_messages += 1
            _logger.info("Ignored unknown Deepgram message")
            return

        mapped = self._map_message_times(message)
        partial, final = self._utterance.process(mapped)
        if partial is not None:
            if partial.text != self._last_partial_text:
                self._last_partial_text = partial.text
                self.event_bus.publish(partial)
        if final is not None:
            self._publish_final(final)

    def _map_message_times(self, message: dict) -> dict:
        mapped = dict(message)
        if "start" in mapped:
            mapped["start"] = (
                self._connection_frame_start * _FRAME_DURATION
                + float(mapped["start"])
            )
        if "duration" in mapped:
            mapped["duration"] = float(mapped["duration"])

        channel = mapped.get("channel")
        if isinstance(channel, dict):
            mapped_channel = dict(channel)
            alternatives = channel.get("alternatives")
            if isinstance(alternatives, list):
                mapped_alternatives = []
                for alternative in alternatives:
                    if not isinstance(alternative, dict):
                        mapped_alternatives.append(alternative)
                        continue
                    mapped_alternative = dict(alternative)
                    words = alternative.get("words")
                    if isinstance(words, list):
                        mapped_words = []
                        for word in words:
                            if not isinstance(word, dict):
                                mapped_words.append(word)
                                continue
                            mapped_word = dict(word)
                            if "start" in mapped_word:
                                mapped_word["start"] = (
                                    self._connection_frame_start * _FRAME_DURATION
                                    + float(mapped_word["start"])
                                )
                            if "end" in mapped_word:
                                mapped_word["end"] = (
                                    self._connection_frame_start * _FRAME_DURATION
                                    + float(mapped_word["end"])
                                )
                            mapped_words.append(mapped_word)
                        mapped_alternative["words"] = mapped_words
                    mapped_alternatives.append(mapped_alternative)
                mapped_channel["alternatives"] = mapped_alternatives
            mapped["channel"] = mapped_channel
        return mapped

    def _publish_final(self, event) -> None:
        self._last_partial_text = None
        now = self._clock()
        speech_end_mono = now
        frame_index = max(0, int(round(event.t_end / _FRAME_DURATION)))
        arrival_index = None
        for index, _ in reversed(self._arrival_times):
            if index <= frame_index:
                arrival_index = index
                break
        if arrival_index is not None:
            arrival = next(
                (time_value for index, time_value in self._arrival_times if index == arrival_index),
                None,
            )
            if arrival is not None:
                speech_end_mono = arrival
                if self._latency_callback is not None:
                    self._latency_callback(max(0.0, now - arrival))
        event = replace(
            event,
            speech_end_mono=speech_end_mono,
            final_mono=now,
        )
        self.event_bus.publish(event)

    async def _handle_send_failure(self) -> None:
        await self._handle_receive_failure(
            STTBackendError("Deepgram network connection failed"),
            failed_socket=self._socket,
        )

    async def _handle_receive_failure(self, exc: Exception, failed_socket=None) -> None:
        if self._terminal_error is not None or self._stopping:
            return

        status_code = getattr(exc, "status_code", None)
        close_code = getattr(exc, "code", None)
        close_code = getattr(exc, "close_code", close_code)
        if status_code in (401, 403):
            self._terminal("Deepgram rejected the API key", "rejected")
            return
        if status_code == 402:
            self._terminal("Deepgram credit exhausted", "credit")
            return
        if status_code == 400 or close_code == 1008:
            self._terminal(
                "Deepgram configuration or audio-format error",
                "configuration",
            )
            return

        async with self._reconnect_lock:
            if self._terminal_error is not None or self._stopping:
                return
            await self._reconnect(failed_socket)

    async def _reconnect(self, failed_socket=None) -> None:
        if failed_socket is not None and self._socket is not failed_socket:
            return
        backoffs = (0.5, 1.0, 2.0)
        for attempt in range(1, 4):
            if (
                self._connected_at is not None
                and self._clock() - self._connected_at >= 60.0
            ):
                self._reconnects = 0
            self.event_bus.publish(
                StatusChanged("stt", "reconnecting", f"attempt={attempt}")
            )
            try:
                socket = await asyncio.wait_for(
                    self._connect_once(),
                    timeout=10.0,
                )
                if isinstance(socket, STTBackendError):
                    raise socket
                await self._close_socket()
                self._socket = socket
                self._connected_at = self._clock()
                self.event_bus.publish(
                    StatusChanged(
                        "stt",
                        "ready",
                        f"backend=deepgram, model={self.model_name}, "
                        f"language={self.language}, "
                        f"host={urlsplit(self.deepgram_url).netloc}",
                    )
                )
                await self._flush_pending()
                return
            except STTBackendError:
                raise
            except Exception:
                if attempt == 3:
                    await self._terminal_async(
                        "Deepgram connection failed after retries",
                        "retry_limit",
                    )
                    return
                await self._sleep_for(backoffs[attempt - 1])

    async def _close_socket(self) -> None:
        socket = self._socket
        self._socket = None
        if socket is not None:
            close = getattr(socket, "close", None)
            if close is not None:
                try:
                    await close()
                except Exception:
                    pass

    def _finish_lifecycle(self) -> None:
        self._started = False
        self._stopping = True

