"""Headless orchestration for one start-to-stop listening session."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import logging
from pathlib import Path
import threading
import uuid
from datetime import datetime
import time

from .audio.base import AUDIO_FRAME_BYTES, AUDIO_FRAME_DURATION_MS, AudioSource
from .audio.devices import DeviceError, enumerate_devices, resolve_loopback_device
from .audio.loopback import LoopbackAudioSource, LoopbackError
from .audio.resilient import ResilientAudioSource
from .config import AppConfig
from .detect.pipeline import TurnAggregator
from .event_bus import EventBus
from .events import (
    AnswerAborted,
    AnswerDone,
    AnswerStarted,
    AudioLevel,
    ErrorEvent,
    StatusChanged,
)
from .llm.client import AnthropicClient, LLMClient
from .llm.context import ConversationContext
from .llm.prompts import ModePrompt, PromptError, load_prompt
from .llm.service import AnswerService
from .llm.session_context import ContextDocument, SessionContext
from .manual import MissRecorder
from .secrets import get_anthropic_api_key
from .stt.base import STTBackendError
from .stt.manager import STTManager
from .stt.pump import pump_audio
from .vad import frame_rms
from .session_log import SessionLog
from .metrics import MetricsCollector


_logger = logging.getLogger("copilot.session")


class ControlledAudioSource:
    """Apply pause/stop controls and publish normalized audio-level samples."""

    sample_rate = 16_000

    def __init__(
        self,
        source: AudioSource,
        on_level: Callable[[float], None],
    ) -> None:
        self.source = source
        self.on_level = on_level
        self._paused = threading.Event()
        self._stopped = threading.Event()
        self._pause_silence_left = 0

    def start(self) -> None:
        self._stopped.clear()
        self._paused.clear()
        self._pause_silence_left = 0
        self.source.start()

    def pause(self) -> None:
        if not self._stopped.is_set() and not self._paused.is_set():
            self._pause_silence_left = round(
                1200 / AUDIO_FRAME_DURATION_MS
            )
            self._paused.set()

    def resume(self) -> None:
        self._paused.clear()
        self._pause_silence_left = 0

    def stop(self) -> None:
        self._stopped.set()
        self.source.stop()

    async def frames(self) -> AsyncIterator[bytes]:
        level_frames = 0
        level_max = 0.0
        zero_frame = bytes(AUDIO_FRAME_BYTES)
        async for frame in self.source.frames():
            if self._stopped.is_set():
                break
            if len(frame) != AUDIO_FRAME_BYTES:
                raise ValueError(
                    f"Audio source yielded {len(frame)} bytes; expected {AUDIO_FRAME_BYTES}."
                )
            if self._paused.is_set():
                if self._pause_silence_left:
                    frame = zero_frame
                    self._pause_silence_left -= 1
                else:
                    continue
            level_max = max(level_max, frame_rms(frame) / 32768.0)
            level_frames += 1
            if level_frames >= 5:
                self.on_level(min(1.0, level_max))
                level_frames = 0
                level_max = 0.0
            yield frame
        if level_frames:
            self.on_level(min(1.0, level_max))


class ListeningSession:
    """Own STT, detection, LLM and audio resources for one session lifecycle."""

    def __init__(
        self,
        config: AppConfig,
        config_path: str,
        bus: EventBus,
        session_context: SessionContext,
        *,
        audio_source_factory: Callable[[object], AudioSource] | None = None,
        manager_factory: Callable[..., STTManager] | None = None,
        client_factory: Callable[[str], LLMClient] | None = None,
        device_enumerator: Callable[[], list] = enumerate_devices,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.bus = bus
        self.session_context = session_context
        self.audio_source_factory = audio_source_factory or LoopbackAudioSource
        self.manager_factory = manager_factory or STTManager
        self.client_factory = client_factory or AnthropicClient
        self.device_enumerator = device_enumerator
        self.manager: STTManager | None = None
        self.aggregator: TurnAggregator | None = None
        self.service: AnswerService | None = None
        self.controlled: ControlledAudioSource | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._stop_lock = asyncio.Lock()
        self._gate_subscribed = False
        self.miss_recorder: MissRecorder | None = None
        self._session_log: SessionLog | None = None
        self._metrics: MetricsCollector | None = None
        self._session_id: str | None = None

    async def start(self) -> None:
        self.bus.publish(StatusChanged("session", "starting", ""))
        try:
            self._session_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
            self._session_log = SessionLog(
                allow_text=self.config.privacy.allow_transcript_logging,
                keep_sessions=self.config.privacy.keep_sessions,
            )
            self._session_log.start()
            self._session_log.record(
                "session_start",
                session_id=self._session_id,
                language=self.config.stt.language,
                backend=self.config.stt.backend,
            )
            from .session_log import default_sessions_directory

            self._metrics = MetricsCollector(
                self.bus,
                self._session_id,
                default_sessions_directory(),
            )
            self._metrics.start()
            prompt = load_prompt(self.config_path, self.config.llm.mode)
            context = ConversationContext(self.config.llm.context_turns)
            self.aggregator = TurnAggregator(
                self.bus,
                language=self.config.stt.language,
                mode=self.config.detect.mode,
                merge_window_s=self.config.detect.merge_window_s,
                retain_turns=self.config.detect.retain_turns,
                context=context,
            )
            self.manager = self.manager_factory(
                self.config,
                self.bus,
                config_path=self.config_path,
            )
            self._create_answer_service(context, prompt)
            _logger.info("Listening startup phase=enumerate_devices")
            devices = await asyncio.to_thread(self.device_enumerator)
            device = resolve_loopback_device(devices, self.config.audio.output_device)
            _logger.info(
                "Listening startup phase=stt_start device=%s",
                device.name,
            )
            source = self.audio_source_factory(device)
            if isinstance(source, LoopbackAudioSource):
                source = ResilientAudioSource(
                    device,
                    self.audio_source_factory,
                    bus=self.bus,
                    selection=self.config.audio.output_device,
                    device_enumerator=self.device_enumerator,
                )
            self.controlled = ControlledAudioSource(
                source,
                lambda rms: self.bus.publish(AudioLevel(rms)),
            )
            await self.manager.start(self.config.stt.language)
            self._subscribe_answer_gate()
            self.aggregator.start()
            self.miss_recorder = MissRecorder(
                self.bus,
                Path(self.config_path).resolve().parent / "local" / "misses.jsonl",
                enabled=self.config.detect.record_misses,
                transcript_logging_allowed=self.config.privacy.allow_transcript_logging,
            )
            if self.service is not None:
                self.service.start()
            self._pump_task = asyncio.create_task(self._run_pump())
            self.bus.publish(StatusChanged("session", "listening", ""))
        except asyncio.CancelledError:
            _logger.warning("Listening startup cancelled")
            if self._session_log is not None:
                self._session_log.record(
                    "error",
                    component="session",
                    recoverable=True,
                    detail="Listening startup cancelled",
                )
            try:
                await self._cleanup(abort=True)
            except Exception as cleanup_error:
                _logger.error(
                    "Cancelled startup cleanup failed class=%s",
                    type(cleanup_error).__name__,
                )
            self.bus.publish(
                ErrorEvent("session", "Listening startup was cancelled.", True)
            )
            self.bus.publish(StatusChanged("session", "idle", "Cancelled"))
            raise
        except Exception as error:
            message = self._safe_startup_message(error)
            _logger.error(
                "Listening startup failed class=%s phase=unknown",
                type(error).__name__,
            )
            if self._session_log is not None:
                self._session_log.record(
                    "error",
                    component="session",
                    recoverable=False,
                    detail=self._safe_log_detail(message),
                )
            try:
                await self._cleanup(abort=True)
            except Exception as cleanup_error:
                _logger.error(
                    "Session startup cleanup failed class=%s",
                    type(cleanup_error).__name__,
                )
            self.bus.publish(ErrorEvent("session", message, False))
            self.bus.publish(StatusChanged("session", "error", message))
            raise RuntimeError(message) from error

    def _create_answer_service(
        self,
        context: ConversationContext,
        prompt: ModePrompt,
    ) -> None:
        key = get_anthropic_api_key(self.config_path)
        if not key:
            self.bus.publish(
                StatusChanged("llm", "disabled", "ANTHROPIC_API_KEY is not configured.")
            )
            return
        try:
            client = self.client_factory(key)
        except ImportError:
            self.bus.publish(
                StatusChanged(
                    "llm",
                    "disabled",
                    'Anthropic SDK is missing; install with: python -m pip install -e ".[llm]".',
                )
            )
            return
        self.service = AnswerService(
            self.bus,
            client=client,
            prompts=prompt,
            context=context,
            session_context=self.session_context,
            settings=self.config.llm,
            auto_answer=self.config.detect.auto_answer,
        )

    def _subscribe_answer_gate(self) -> None:
        if self.aggregator is None or self._gate_subscribed:
            return
        self.bus.subscribe(
            AnswerStarted,
            self._answer_started,
        )
        self.bus.subscribe(
            AnswerDone,
            self._answer_done,
        )
        self.bus.subscribe(
            AnswerAborted,
            self._answer_aborted,
        )
        self._gate_subscribed = True

    async def _run_pump(self) -> None:
        try:
            assert self.controlled is not None
            assert self.manager is not None
            await pump_audio(
                self.controlled,
                self.manager,
                self.config.stt.language,
                lossless=getattr(self.manager, "lossless", False),
                backend_started=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            message = self._safe_startup_message(error)
            _logger.error("Audio pump failed class=%s", type(error).__name__)
            try:
                await self._cleanup(abort=True)
            except Exception as cleanup_error:
                _logger.error(
                    "Audio pump cleanup failed class=%s",
                    type(cleanup_error).__name__,
                )
            self.bus.publish(ErrorEvent("session", message, False))
            self.bus.publish(StatusChanged("session", "error", message))
            return
        try:
            await self._cleanup(abort=False)
        except Exception as error:
            message = self._safe_startup_message(error)
            self.bus.publish(ErrorEvent("session", message, False))
            self.bus.publish(StatusChanged("session", "error", message))
            return
        self.bus.publish(StatusChanged("session", "idle", ""))

    async def stop(self) -> None:
        async with self._stop_lock:
            if self._pump_task is None and self.manager is None:
                self.bus.publish(StatusChanged("session", "idle", ""))
                return
            self.bus.publish(StatusChanged("session", "stopping", ""))
            if self.controlled is not None:
                self.controlled.stop()
            task = self._pump_task
            if task is not None and task is not asyncio.current_task():
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=10)
                except TimeoutError:
                    task.cancel()
                    await asyncio.wait({task}, timeout=1)
            await self._cleanup(abort=False)
            self.bus.publish(StatusChanged("session", "idle", ""))

    async def abort(self) -> None:
        if self.controlled is not None:
            self.controlled.stop()
        task = self._pump_task
        if task is not None and not task.done():
            task.cancel()
        await self._cleanup(abort=True)

    async def _cleanup(self, *, abort: bool) -> None:
        if self._session_log is not None:
            self._session_log.record(
                "session_end",
                session_id=self._session_id,
                aborted=abort,
            )
            self._session_log.close()
            self._session_log = None
        task = self._pump_task
        if task is asyncio.current_task():
            self._pump_task = None
        elif task is not None and task.done():
            self._pump_task = None
        if self.aggregator is not None:
            self.aggregator.close()
            self.aggregator = None
        if self.miss_recorder is not None:
            self.miss_recorder.close()
            self.miss_recorder = None
        if self._gate_subscribed:
            self.bus.unsubscribe(AnswerStarted, self._answer_started)
            self.bus.unsubscribe(AnswerDone, self._answer_done)
            self.bus.unsubscribe(AnswerAborted, self._answer_aborted)
            self._gate_subscribed = False
        service = self.service
        self.service = None
        if service is not None:
            if not abort:
                try:
                    await asyncio.wait_for(service.drain(), timeout=15)
                except TimeoutError:
                    _logger.warning("LLM drain timed out during session stop")
            await service.close()
        manager = self.manager
        self.manager = None
        if abort and manager is not None:
            await manager.abort()
        if self.controlled is not None:
            self.controlled.stop()
            self.controlled = None

    def _answer_started(self, event: AnswerStarted) -> None:
        if self.aggregator is not None:
            self.aggregator.notify_answer_started(event.question_id)

    def _answer_done(self, event: AnswerDone) -> None:
        if self.aggregator is not None:
            self.aggregator.notify_answer_done(event.question_id)

    def _answer_aborted(self, event: AnswerAborted) -> None:
        if self.aggregator is not None:
            self.aggregator.notify_answer_done(event.question_id)

    @staticmethod
    def _safe_startup_message(error: Exception) -> str:
        if isinstance(error, (DeviceError, LoopbackError, STTBackendError, PromptError)):
            return str(error)
        return f"Listening session failed ({type(error).__name__})."

    @staticmethod
    def _safe_log_detail(message: str) -> str:
        """Return a bounded user-facing startup message for session logs."""
        return message[:500]

    def pause(self) -> bool:
        if self.controlled is None:
            return False
        self.controlled.pause()
        self.bus.publish(StatusChanged("session", "paused", ""))
        return True

    def resume(self) -> bool:
        if self.controlled is None:
            return False
        self.controlled.resume()
        self.bus.publish(StatusChanged("session", "listening", ""))
        return True

    def clear_session(self) -> None:
        self.session_context.clear()
        if self.aggregator is not None:
            self.aggregator.reset()
        if self.service is not None:
            self.service.reset()
        if self.miss_recorder is not None:
            self.miss_recorder.clear()

    def set_documents(self, documents: tuple[ContextDocument, ...]) -> None:
        if self.service is not None:
            self.service.set_documents(documents)
