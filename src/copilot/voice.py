"""Push-to-talk recording and transcription orchestration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import time

from .audio.base import AUDIO_FRAME_BYTES
from .audio.devices import DeviceError, enumerate_input_devices, resolve_input_device
from .audio.mic import MicRecorder
from .detect.pipeline import TurnAggregator
from .event_bus import EventBus
from .events import ErrorEvent, StatusChanged
from .stt.manager import STTManager
from .vad import frame_rms


_logger = logging.getLogger("copilot.voice")


class VoiceController:
    """Own one in-memory push-to-talk clip at a time."""

    def __init__(
        self,
        config,
        bus: EventBus,
        manager: STTManager,
        aggregator: TurnAggregator,
        *,
        device_enumerator: Callable[[], list] = enumerate_input_devices,
        recorder_factory: Callable[[object], MicRecorder] = MicRecorder,
        session_log=None,
    ) -> None:
        self.config = config
        self.bus = bus
        self.manager = manager
        self.aggregator = aggregator
        self.device_enumerator = device_enumerator
        self.recorder_factory = recorder_factory
        self.session_log = session_log
        self._release: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._transcription_task: asyncio.Task[tuple[str, str]] | None = None
        self._generation = 0

    @property
    def active(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> bool:
        if self.active:
            return False
        try:
            turn_id, t_start = self.aggregator.reserve_user_turn()
        except RuntimeError:
            return False
        self._generation += 1
        generation = self._generation
        self._release = asyncio.Event()
        self.bus.publish(StatusChanged("voice", "recording", ""))
        self._task = asyncio.create_task(
            self._run_clip(generation, turn_id, t_start)
        )
        return True

    def release(self) -> None:
        if self._release is not None:
            self._release.set()

    async def close(self) -> None:
        self._generation += 1
        release = self._release
        if release is not None:
            release.set()
        task = self._task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._task = None
        self._release = None

    def reset(self) -> None:
        self._generation += 1
        if self._release is not None:
            self._release.set()
        task = self._task
        if task is not None and not task.done():
            task.cancel()
        self.bus.publish(StatusChanged("voice", "idle", ""))

    async def _run_clip(
        self,
        generation: int,
        turn_id: int,
        t_start: float,
    ) -> None:
        release = self._release
        if release is None:
            return
        started = time.monotonic()
        try:
            devices = await asyncio.to_thread(self.device_enumerator)
            device = resolve_input_device(devices, self.config.audio.input_device)
            recorder = self.recorder_factory(device)
            pcm16 = await recorder.record(
                release,
                self.config.voice.max_record_s,
                self.config.voice.tail_ms / 1000,
            )
            if generation != self._generation:
                return
            duration_s = len(pcm16) / (2 * 16_000)
            if duration_s < self.config.voice.min_record_s:
                self._publish_notice("Too short")
                return
            if self._peak_rms(pcm16) < 0.002:
                self._publish_notice(
                    "No sound from microphone — check Windows Privacy → Microphone"
                )
                return
            self.bus.publish(StatusChanged("voice", "transcribing", ""))
            transcript_started = time.monotonic()
            transcription = asyncio.create_task(
                self.manager.transcribe_clip(pcm16)
            )
            self._transcription_task = transcription
            try:
                text, lang = await asyncio.shield(transcription)
            except asyncio.CancelledError:
                await asyncio.gather(transcription, return_exceptions=True)
                raise
            finally:
                if self._transcription_task is transcription:
                    self._transcription_task = None
            if generation != self._generation:
                return
            text = " ".join(text.split())
            if not text:
                self._publish_notice("Nothing recognised")
                return
            self.aggregator.commit_user_turn(
                turn_id,
                text,
                lang,
                t_start,
                t_start + duration_s,
            )
            if self.session_log is not None:
                self.session_log.record(
                    "voice_turn",
                    duration=duration_s,
                    backend=self.manager.active_backend,
                    latency=time.monotonic() - transcript_started,
                    text=text,
                )
            self.bus.publish(StatusChanged("voice", "idle", ""))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if generation != self._generation:
                return
            if isinstance(error, DeviceError):
                message = str(error)
            else:
                _logger.warning(
                    "Voice transcription failed class=%s", type(error).__name__
                )
                message = "Could not transcribe your reply. Check the microphone and try again."
            self.bus.publish(ErrorEvent("voice", message, True))
            self.bus.publish(StatusChanged("voice", "idle", ""))
        finally:
            if generation == self._generation:
                self._release = None
                self._task = None
            _logger.debug(
                "Voice clip completed turn_id=%s duration_s=%.3f",
                turn_id,
                time.monotonic() - started,
            )

    def _publish_notice(self, detail: str) -> None:
        self.bus.publish(StatusChanged("voice", "idle", detail))

    @staticmethod
    def _peak_rms(pcm16: bytes) -> float:
        if len(pcm16) < AUDIO_FRAME_BYTES:
            return 0.0
        usable = len(pcm16) - (len(pcm16) % AUDIO_FRAME_BYTES)
        peak = 0.0
        for offset in range(0, usable, AUDIO_FRAME_BYTES):
            peak = max(
                peak,
                frame_rms(pcm16[offset : offset + AUDIO_FRAME_BYTES]) / 32768.0,
            )
        return peak
