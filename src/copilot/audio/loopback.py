"""WASAPI loopback AudioSource implementation."""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time
from enum import Enum, auto
from typing import AsyncIterator

from .base import (
    AUDIO_FRAME_DURATION_MS,
    CANONICAL_SAMPLE_RATE,
)
from .devices import LoopbackDevice
from .resample import ConversionError, StreamingPCMConverter


class LoopbackError(Exception):
    """A loopback source lifecycle or device error."""


class _Lifecycle(Enum):
    CREATED = auto()
    RUNNING = auto()
    STOPPED = auto()


class LoopbackAudioSource:
    """Capture a WASAPI loopback endpoint without native work in callbacks."""

    sample_rate = CANONICAL_SAMPLE_RATE

    def __init__(
        self,
        device: LoopbackDevice,
        *,
        pyaudio_factory=None,
        queue_capacity: int = 64,
        emit_silence: bool = True,
        silence_after_s: float = 0.1,
    ) -> None:
        self.device = device
        self.sample_rate = CANONICAL_SAMPLE_RATE
        self._pyaudio_factory = pyaudio_factory
        self._queue_capacity = queue_capacity
        self._emit_silence = emit_silence
        self._silence_after_s = max(0.02, silence_after_s)
        self._lifecycle = _Lifecycle.CREATED
        self._blocks: queue.Queue[bytes | object] = queue.Queue(
            maxsize=max(1, queue_capacity)
        )
        self._sentinel = object()
        self._pyaudio = None
        self._stream = None
        self._converter: StreamingPCMConverter | None = None
        self._frame_consuming = False
        self._dropped_blocks = 0
        self._callback_status_count = 0
        self._reported_status_count = 0
        self._last_status_log: float | None = None
        self._callback_error: BaseException | None = None
        self._stop_requested = threading.Event()
        self._logger = logging.getLogger("copilot.loopback")

    @property
    def dropped_blocks(self) -> int:
        return self._dropped_blocks

    @property
    def callback_status_count(self) -> int:
        """Number of callback invocations carrying non-zero PortAudio flags."""
        return self._callback_status_count

    def start(self) -> None:
        if self._lifecycle == _Lifecycle.RUNNING:
            raise LoopbackError("Loopback source is already running")

        self.stop()
        self._lifecycle = _Lifecycle.CREATED
        self._stop_requested.clear()
        self._callback_error = None
        self._dropped_blocks = 0
        self._callback_status_count = 0
        self._reported_status_count = 0
        self._last_status_log = None
        self._blocks = queue.Queue(maxsize=max(1, self._queue_capacity))

        try:
            if self._pyaudio_factory is None:
                import pyaudiowpatch as pyaudio

                self._pyaudio = pyaudio.PyAudio()
                module = pyaudio
            else:
                self._pyaudio, module = self._pyaudio_factory()

            native_format = getattr(module, "paFloat32", getattr(module, "paInt16", None))
            if native_format is None:
                raise LoopbackError("PyAudioWPatch has no supported PCM format")

            native_width = 4
            native_format_name = "float32"
            if getattr(module, "paFloat32", None) is None:
                native_width = 2
                native_format_name = "signed"
            self._converter = StreamingPCMConverter(
                int(self.device.sample_rate),
                self.device.input_channels,
                native_width,
                pcm_format=native_format_name,
            )
            self._stream = self._pyaudio.open(
                format=native_format,
                channels=self.device.input_channels,
                rate=int(self.device.sample_rate),
                frames_per_buffer=1024,
                input=True,
                input_device_index=self.device.index,
                stream_callback=self._callback,
            )
            self._stream.start_stream()
            self._lifecycle = _Lifecycle.RUNNING
            self._logger.info(
                "Loopback source started: %s; %s Hz; %s channels",
                self.device.name,
                int(self.device.sample_rate),
                self.device.input_channels,
            )
        except Exception as exc:
            self._close_native()
            if isinstance(exc, LoopbackError):
                raise
            raise LoopbackError(f"Could not start loopback capture: {exc}") from exc

    def _callback(self, in_data, frame_count, time_info, status):
        if self._stop_requested.is_set():
            return (None, 2)
        if status:
            self._callback_status_count += 1
        try:
            if in_data:
                try:
                    self._blocks.put_nowait(in_data)
                except queue.Full:
                    try:
                        self._blocks.get_nowait()
                    except queue.Empty:
                        pass
                    self._dropped_blocks += 1
                    try:
                        self._blocks.put_nowait(in_data)
                    except queue.Full:
                        pass
        except BaseException as exc:
            self._callback_error = exc
        return (None, 0)

    def stop(self) -> None:
        self._stop_requested.set()
        if self._lifecycle == _Lifecycle.RUNNING:
            self._lifecycle = _Lifecycle.STOPPED
        try:
            self._blocks.put_nowait(self._sentinel)
        except queue.Full:
            try:
                self._blocks.get_nowait()
            except queue.Empty:
                pass
            try:
                self._blocks.put_nowait(self._sentinel)
            except queue.Full:
                pass
        self._close_native()

    def _close_native(self) -> None:
        stream = self._stream
        pyaudio = self._pyaudio
        self._stream = None
        self._pyaudio = None
        try:
            if stream is not None:
                try:
                    if getattr(stream, "is_active", lambda: False)():
                        stream.stop_stream()
                finally:
                    stream.close()
        finally:
            if pyaudio is not None:
                pyaudio.terminate()

    async def frames(self) -> AsyncIterator[bytes]:
        if self._lifecycle != _Lifecycle.RUNNING:
            raise LoopbackError("Loopback source is not running; call start() first")
        if self._frame_consuming:
            raise LoopbackError("Loopback source already has an active frame consumer")

        self._frame_consuming = True
        loop = asyncio.get_running_loop()
        next_silence = loop.time() + self._silence_after_s
        try:
            while self._lifecycle == _Lifecycle.RUNNING:
                if self._callback_error is not None:
                    raise LoopbackError(
                        f"PortAudio callback failure: {self._callback_error}"
                    )
                self._log_callback_statuses()

                try:
                    timeout = max(0.001, next_silence - loop.time())
                    item = await asyncio.to_thread(
                        self._blocks.get,
                        True,
                        timeout,
                    )
                except queue.Empty:
                    item = None

                if self._lifecycle == _Lifecycle.RUNNING:
                    self._ensure_stream_active()

                if item is self._sentinel:
                    break
                if item is not None:
                    try:
                        frames = self._converter.canonical_frames(item)
                    except ConversionError as exc:
                        raise LoopbackError(str(exc)) from exc
                    for frame in frames:
                        yield frame
                    next_silence = loop.time() + self._silence_after_s
                elif self._emit_silence:
                    now = loop.time()
                    if now >= next_silence:
                        yield b"\0" * 640
                        next_silence += AUDIO_FRAME_DURATION_MS / 1000.0
        finally:
            self._frame_consuming = False
            self._log_callback_statuses()
            if self._dropped_blocks:
                self._logger.warning(
                    "Loopback queue overflow; dropped %d callback blocks",
                    self._dropped_blocks,
                )

    def _ensure_stream_active(self) -> None:
        stream = self._stream
        if stream is None:
            raise LoopbackError("Loopback stream disappeared while capture was running")
        try:
            active = stream.is_active()
        except Exception as exc:
            raise LoopbackError(f"Could not check loopback stream status: {exc}") from exc
        if not active:
            raise LoopbackError(
                "Loopback stream became inactive while capture was running; "
                "the output device may have been removed"
            )

    def _log_callback_statuses(self) -> None:
        count = self._callback_status_count
        if count <= self._reported_status_count:
            return
        now = time.monotonic()
        if (
            self._last_status_log is not None
            and now - self._last_status_log < 5.0
        ):
            return
        self._logger.warning(
            "PortAudio reported callback status flags %d time(s); capture continues",
            count - self._reported_status_count,
        )
        self._reported_status_count = count
        self._last_status_log = now
