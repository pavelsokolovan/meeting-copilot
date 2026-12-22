"""Always-on microphone phrase capture and ordered clip transcription."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import importlib.util
import logging
import time

from .audio.devices import enumerate_input_devices, resolve_input_device
from .audio.loopback import LoopbackAudioSource
from .detect.pipeline import TurnAggregator
from .event_bus import EventBus
from .events import ErrorEvent, StatusChanged
from .stt.manager import STTManager
from .vad import VADSegmenter, VADUnavailableError, WebRtcSpeechClassifier


_logger = logging.getLogger("copilot.mic")
_QUEUE_LIMIT = 5


def always_on_mic_available() -> bool:
    return importlib.util.find_spec("webrtcvad") is not None


@dataclass(frozen=True, slots=True)
class _Phrase:
    pcm16: bytes
    t_start: float
    t_end: float


class ContinuousMicController:
    """Capture and transcribe microphone phrases without blocking the bus."""

    def __init__(
        self,
        config,
        bus: EventBus,
        manager: STTManager,
        aggregator: TurnAggregator,
        *,
        device_enumerator: Callable[[], list] = enumerate_input_devices,
        source_factory: Callable[[object], LoopbackAudioSource] = LoopbackAudioSource,
        classifier_factory: Callable[[], WebRtcSpeechClassifier] = WebRtcSpeechClassifier,
        session_log=None,
    ) -> None:
        self.config = config
        self.bus = bus
        self.manager = manager
        self.aggregator = aggregator
        self.device_enumerator = device_enumerator
        self.source_factory = source_factory
        self.classifier_factory = classifier_factory
        self.session_log = session_log
        self.state = "muted"
        self._capture_task: asyncio.Task[None] | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._mute_task: asyncio.Task[None] | None = None
        self._phrases: asyncio.Queue[_Phrase | None] = asyncio.Queue(
            maxsize=_QUEUE_LIMIT
        )
        self._origin = time.monotonic()
        self._consecutive_failures = 0
        self._resume_after_pause = False
        self._capture_generation = 0
        self._closed = False
        self._mode_pause = False

    def start(self) -> bool:
        if self._closed:
            return False
        try:
            self.classifier_factory()
        except VADUnavailableError:
            self.state = "unavailable"
            self.bus.publish(
                StatusChanged(
                    "mic",
                    "unavailable",
                    "Always-on microphone requires WebRTC VAD.",
                )
            )
            return False
        self._ensure_worker()
        self._start_capture()
        return True

    def pause(self) -> None:
        self._resume_after_pause = self.state == "on"
        self._mode_pause = True
        self._schedule_mute()

    def resume(self) -> None:
        if self._closed:
            return
        resume_capture = self._mode_pause and self._resume_after_pause
        self._mode_pause = False
        self._resume_after_pause = False
        if resume_capture:
            asyncio.create_task(self._resume_after_mute())

    def toggle_muted(self) -> None:
        if self.state == "on":
            self._schedule_mute()
        elif self.state == "muted":
            self._start_capture()

    async def mute(self) -> None:
        self._capture_generation += 1
        task = self._capture_task
        self._capture_task = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.state = "muted"
        self.bus.publish(
            StatusChanged(
                "mic",
                "muted",
                "Mic muted. Click it to unmute.",
            )
        )

    async def _resume_after_mute(self) -> None:
        task = self._mute_task
        if task is not None and task is not asyncio.current_task():
            await asyncio.gather(task, return_exceptions=True)
        if self._closed or self._mode_pause:
            return
        self._start_capture()

    async def close(self) -> None:
        if self._closed:
            return
        pending_mute = self._mute_task
        if pending_mute is not None and not pending_mute.done():
            await asyncio.gather(pending_mute, return_exceptions=True)
        else:
            await self.mute()
        self._closed = True
        worker = self._worker_task
        if worker is not None and not worker.done():
            try:
                await asyncio.wait_for(self._finish_queue(), timeout=5)
            except TimeoutError:
                _logger.warning("Mic transcription queue did not drain within 5s")
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            else:
                await asyncio.gather(worker, return_exceptions=True)
        self._worker_task = None

    async def _finish_queue(self) -> None:
        await self._phrases.put(None)
        await self._phrases.join()

    def _ensure_worker(self) -> None:
        task = self._worker_task
        if task is None or task.done():
            self._worker_task = asyncio.create_task(self._transcribe_queue())

    def _start_capture(self) -> None:
        if self._closed or self._mode_pause:
            return
        existing = self._capture_task
        if existing is not None and not existing.done():
            return
        self._capture_generation += 1
        generation = self._capture_generation
        self.state = "on"
        self.bus.publish(StatusChanged("mic", "on", ""))
        self._capture_task = asyncio.create_task(self._capture(generation))

    def _schedule_mute(self) -> None:
        task = self._mute_task
        if task is not None and not task.done():
            return
        self._mute_task = asyncio.create_task(self.mute())

    async def _capture(self, generation: int) -> None:
        source = None
        iterator = None
        capture_started = self._origin
        segmenter = VADSegmenter(
            self.classifier_factory(),
            vad_silence_ms=self.config.voice.vad_silence_ms,
            max_utterance_s=self.config.voice.max_phrase_s,
        )
        try:
            devices = await asyncio.to_thread(self.device_enumerator)
            device = resolve_input_device(
                devices, self.config.audio.input_device
            )
            source = self.source_factory(device)
            await asyncio.to_thread(source.start)
            iterator = source.frames()
            capture_started = time.monotonic()
            async for frame in iterator:
                if generation != self._capture_generation:
                    break
                for utterance in segmenter.process(frame):
                    self._enqueue(
                        utterance.pcm16,
                        utterance.speech_duration_s,
                        capture_started
                        + utterance.t_start
                        - self._origin,
                        capture_started
                        + utterance.t_end
                        - self._origin,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if generation == self._capture_generation:
                self.state = "unavailable"
                self.bus.publish(
                    ErrorEvent(
                        "mic",
                        f"Always-on microphone is unavailable ({type(error).__name__}).",
                        True,
                    )
                )
                self.bus.publish(
                    StatusChanged("mic", "unavailable", "Microphone unavailable")
                )
        finally:
            for utterance in segmenter.flush():
                self._enqueue(
                    utterance.pcm16,
                    utterance.speech_duration_s,
                    capture_started
                    + utterance.t_start
                    - self._origin,
                    capture_started
                    + utterance.t_end
                    - self._origin,
                )
            if iterator is not None:
                await iterator.aclose()
            if source is not None:
                await asyncio.to_thread(source.stop)
            if generation == self._capture_generation:
                self._capture_task = None

    def _enqueue(
        self,
        pcm16: bytes,
        duration_s: float,
        t_start: float,
        t_end: float,
    ) -> None:
        if self._closed or duration_s < self.config.voice.min_record_s:
            return
        dropped = False
        if self._phrases.full():
            try:
                self._phrases.get_nowait()
                self._phrases.task_done()
                dropped = True
            except asyncio.QueueEmpty:
                pass
        try:
            self._phrases.put_nowait(_Phrase(pcm16, t_start, t_end))
        except asyncio.QueueFull:
            dropped = True
        if dropped:
            self.bus.publish(
                StatusChanged(
                    "mic",
                    self.state,
                    "Mic transcription is falling behind.",
                )
            )

    async def _transcribe_queue(self) -> None:
        while True:
            phrase = await self._phrases.get()
            try:
                if phrase is None:
                    return
                started = time.monotonic()
                try:
                    text, lang = await self.manager.transcribe_clip(
                        phrase.pcm16
                    )
                    clean = " ".join(text.split())
                    if clean:
                        self.aggregator.commit_mic_turn(
                            clean,
                            lang,
                            phrase.t_start,
                            phrase.t_end,
                        )
                    self._consecutive_failures = 0
                    if self.session_log is not None:
                        self.session_log.record(
                            "mic_turn",
                            duration=max(0.0, phrase.t_end - phrase.t_start),
                            backend=self.manager.active_backend,
                            latency=time.monotonic() - started,
                            text=clean,
                        )
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    self._consecutive_failures += 1
                    _logger.warning(
                        "Mic transcription failed class=%s streak=%d",
                        type(error).__name__,
                        self._consecutive_failures,
                    )
                    self.bus.publish(
                        ErrorEvent(
                            "mic",
                            "Could not transcribe a microphone phrase; listening continues.",
                            True,
                        )
                    )
                    if self._consecutive_failures >= 3:
                        await self.mute()
            finally:
                self._phrases.task_done()
