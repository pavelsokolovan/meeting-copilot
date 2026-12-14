from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Callable

from .base import AUDIO_FRAME_BYTES, AudioSource
from .devices import LoopbackDevice, resolve_loopback_device
from .loopback import LoopbackError
from ..event_bus import EventBus
from ..events import StatusChanged


class ResilientAudioSource:
    """Wrap loopback capture and recover from unplugged or stale devices."""

    sample_rate = 16_000

    def __init__(
        self,
        device: LoopbackDevice,
        source_factory: Callable[[LoopbackDevice], AudioSource],
        *,
        bus: EventBus,
        selection: str = "default",
        device_enumerator: Callable[[], list] | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], object] | None = None,
    ) -> None:
        self.device = device
        self.selection = selection
        self.source_factory = source_factory
        self.bus = bus
        self.device_enumerator = device_enumerator
        self._clock = clock or time.monotonic
        self._sleep = sleep
        self.source: AudioSource = source_factory(device)
        self._stop = threading.Event()
        self._paused = False
        self._silence_seconds = 0.0
        self._last_device_audio = 0.0
        self._reconnect_count = 0
        self._dropped_frames = 0

    def start(self) -> None:
        self._stop.clear()
        self.source.start()

    def stop(self) -> None:
        self._stop.set()
        self.source.stop()

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    async def _wait(self, seconds: float) -> bool:
        if self._sleep is not None:
            await self._sleep(seconds)
        else:
            await asyncio.sleep(seconds)
        return not self._stop.is_set()

    async def _reopen(self) -> bool:
        backoffs = (1, 2, 4, 8)
        total = 0.0
        attempt = 0
        while not self._stop.is_set() and total <= 60:
            try:
                self.source.stop()
            except Exception:
                pass
            if self.device_enumerator is not None:
                try:
                    devices = await asyncio.to_thread(self.device_enumerator)
                    if self.selection.lower() == "default":
                        self.device = resolve_loopback_device(devices, "default")
                    else:
                        self.device = resolve_loopback_device(devices, self.selection)
                except Exception:
                    pass
            try:
                self.source = self.source_factory(self.device)
                self.source.start()
                self.bus.publish(StatusChanged("audio", "ready", self.device.name))
                self._reconnect_count += 1
                return True
            except Exception:
                delay = backoffs[min(attempt, len(backoffs) - 1)]
                attempt += 1
                total += delay
                self.bus.publish(StatusChanged("audio", "reconnecting", self.device.name))
                if not await self._wait(delay):
                    return False
        raise LoopbackError("Could not reopen the loopback device within 60 seconds.")

    async def frames(self) -> AsyncIterator[bytes]:
        zero = bytes(AUDIO_FRAME_BYTES)
        self._last_device_audio = self._clock()
        while not self._stop.is_set():
            try:
                async for frame in self.source.frames():
                    if self._stop.is_set():
                        break
                    now = self._clock()
                    if frame != zero:
                        self._last_device_audio = now
                        self._silence_seconds = 0.0
                    if self.selection.lower() == "default" and now - self._last_device_audio >= 30:
                        if not await self._reopen():
                            return
                        self._last_device_audio = now
                        break
                    yield zero if self._paused else frame
            except LoopbackError:
                if not await self._reopen():
                    return
                continue
            except asyncio.CancelledError:
                raise
