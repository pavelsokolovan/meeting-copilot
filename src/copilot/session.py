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
from .mic_stream import ContinuousMicController
from .paths import user_dir
from .transcript import TranscriptRecorder
from .voice import VoiceController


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
        voice_controller_factory: Callable[..., VoiceController] = VoiceController,
        transcript_enabled: bool | None = None,
        transcript_folder: str = "",
        transcript_recorder_factory: Callable[..., TranscriptRecorder] = TranscriptRecorder,
        mic_controller_factory: Callable[..., ContinuousMicController] = ContinuousMicController,
        mic_mode: str | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.bus = bus
        self.session_context = session_context
        self.audio_source_factory = audio_source_factory or LoopbackAudioSource
        self.manager_factory = manager_factory or STTManager
        self.client_factory = client_factory or AnthropicClient
        self.device_enumerator = device_enumerator
        self.voice_controller_factory = voice_controller_factory
        self.transcript_enabled = (
            config.transcript.save_by_default
            if transcript_enabled is None
            else transcript_enabled
        )
        self.transcript_folder = transcript_folder or config.transcript.folder
        self.transcript_recorder_factory = transcript_recorder_factory
        self.mic_controller_factory = mic_controller_factory
        if mic_mode not in {None, "hold", "always"}:
            raise ValueError("mic_mode must be hold or always")
        self.mic_mode = mic_mode or config.voice.mode
        self.manager: STTManager | None = None
        self.aggregator: TurnAggregator | None = None
        self.service: AnswerService | None = None
        self.controlled: ControlledAudioSource | None = None
        self._pump_task: asyncio.Task[None] | None = None
        self._answer_setup_task: asyncio.Task[None] | None = None
        self._stop_lock = asyncio.Lock()
        self._gate_subscribed = False
        self.miss_recorder: MissRecorder | None = None
        self._session_log: SessionLog | None = None
        self._metrics: MetricsCollector | None = None
        self._session_id: str | None = None
        self._startup_started_mono = 0.0
        self.voice: VoiceController | None = None
        self.mic: ContinuousMicController | None = None
        self.startup_phase = "not_started"
        self._answer_context: ConversationContext | None = None
        self._answer_prompt: ModePrompt | None = None
        self.transcript_recorder: TranscriptRecorder | None = None

    def _set_startup_phase(self, phase: str) -> None:
        if not self._startup_started_mono:
            self._startup_started_mono = time.monotonic()
        self.startup_phase = phase
        _logger.info(
            "Listening startup phase=%s elapsed_s=%.3f",
            phase,
            time.monotonic() - self._startup_started_mono,
        )

    async def start(self) -> None:
        self._startup_started_mono = time.monotonic()
        self._set_startup_phase("starting")
        self.bus.publish(StatusChanged("session", "starting", ""))
        try:
            self._set_startup_phase("session_log")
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
                auto_detect_language=self.config.stt.auto_detect_language,
                backend=self.config.stt.backend,
            )
            self.transcript_recorder = self.transcript_recorder_factory(
                self.bus
            )
            self.transcript_recorder.set_enabled(
                self.transcript_enabled,
                self.transcript_folder,
            )
            from .session_log import default_sessions_directory

            self._metrics = MetricsCollector(
                self.bus,
                self._session_id,
                default_sessions_directory(),
            )
            self._metrics.start()
            self._set_startup_phase("prompt")
            prompt = load_prompt(self.config_path, self.config.llm.mode)
            context = ConversationContext(self.config.llm.context_turns)
            self._answer_context = context
            self._answer_prompt = prompt
            self._set_startup_phase("aggregator")
            self.aggregator = TurnAggregator(
                self.bus,
                language=self.config.stt.language,
                mode=self.config.detect.mode,
                merge_window_s=self.config.detect.merge_window_s,
                retain_turns=self.config.detect.retain_turns,
                auto_detect=self.config.stt.auto_detect_language,
                context=context,
            )
            self._set_startup_phase("stt_manager")
            self.manager = self.manager_factory(
                self.config,
                self.bus,
                config_path=self.config_path,
            )
            self._set_startup_phase("enumerate_devices")
            devices = await asyncio.to_thread(self.device_enumerator)
            device = resolve_loopback_device(devices, self.config.audio.output_device)
            self._set_startup_phase("create_audio_source")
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
            self._set_startup_phase("stt_start")
            await self.manager.start(self.config.stt.language)
            self._set_startup_phase("answer_gate")
            self._subscribe_answer_gate()
            self.aggregator.start()
            self.voice = self.voice_controller_factory(
                self.config,
                self.bus,
                self.manager,
                self.aggregator,
                session_log=self._session_log,
            )
            if self.mic_mode == "always":
                self.mic = self.mic_controller_factory(
                    self.config,
                    self.bus,
                    self.manager,
                    self.aggregator,
                    session_log=self._session_log,
                )
                self.mic.start()
            self.miss_recorder = MissRecorder(
                self.bus,
                user_dir() / "local" / "misses.jsonl",
                enabled=self.config.detect.record_misses,
                transcript_logging_allowed=self.config.privacy.allow_transcript_logging,
            )
            if self.service is not None:
                self.service.start()
            self._pump_task = asyncio.create_task(self._run_pump())
            self._answer_setup_task = asyncio.create_task(
                self._create_answer_service(context, prompt)
            )
            self._set_startup_phase("listening")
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
                "Listening startup failed class=%s phase=%s elapsed_s=%.3f",
                type(error).__name__,
                self.startup_phase,
                time.monotonic() - self._startup_started_mono,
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

    async def _create_answer_service(
        self,
        context: ConversationContext,
        prompt: ModePrompt,
    ) -> None:
        self._set_startup_phase("anthropic_key_lookup")
        key_lookup_started = time.monotonic()
        try:
            key = await asyncio.to_thread(
                get_anthropic_api_key,
                self.config_path,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            _logger.warning(
                "Anthropic key lookup failed class=%s",
                type(error).__name__,
            )
            self.bus.publish(
                StatusChanged("llm", "disabled", "ANTHROPIC_API_KEY lookup failed.")
            )
            return
        _logger.info(
            "Anthropic key lookup completed duration_s=%.3f configured=%s",
            time.monotonic() - key_lookup_started,
            bool(key),
        )
        if not key:
            self.bus.publish(
                StatusChanged("llm", "disabled", "ANTHROPIC_API_KEY is not configured.")
            )
            return
        try:
            self._set_startup_phase("anthropic_client_create")
            client = await asyncio.to_thread(self.client_factory, key)
        except asyncio.CancelledError:
            raise
        except ImportError:
            self.bus.publish(
                StatusChanged(
                    "llm",
                    "disabled",
                    'Anthropic SDK is missing; install with: python -m pip install -e ".[llm]".',
                )
            )
            return
        except Exception as error:
            _logger.warning(
                "Anthropic client setup failed class=%s",
                type(error).__name__,
            )
            self.bus.publish(
                StatusChanged(
                    "llm",
                    "disabled",
                    "Anthropic client setup failed.",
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
        self.service.start()

    async def refresh_answer_service(self) -> bool:
        """Rebuild the Anthropic client after credential changes."""
        setup_task = self._answer_setup_task
        if setup_task is not None and not setup_task.done():
            setup_task.cancel()
        if setup_task is not None and setup_task is not asyncio.current_task():
            await asyncio.gather(setup_task, return_exceptions=True)
        self._answer_setup_task = None

        service = self.service
        self.service = None
        if service is not None:
            await service.close()

        context = self._answer_context
        prompt = self._answer_prompt
        if context is None or prompt is None:
            self.bus.publish(
                StatusChanged(
                    "llm",
                    "disabled",
                    "The listening session is not ready for Claude answers.",
                )
            )
            return False
        await self._create_answer_service(context, prompt)
        return self.service is not None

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
            if self.voice is not None:
                await self.voice.close()
                self.voice = None
            if self.mic is not None:
                await self.mic.close()
                self.mic = None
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
        if self.voice is not None:
            await self.voice.close()
            self.voice = None
        if self.mic is not None:
            await self.mic.close()
            self.mic = None
        if self.controlled is not None:
            self.controlled.stop()
        task = self._pump_task
        if task is not None and not task.done():
            task.cancel()
        await self._cleanup(abort=True)

    async def _cleanup(self, *, abort: bool) -> None:
        if self.voice is not None:
            await self.voice.close()
            self.voice = None
        if self.mic is not None:
            await self.mic.close()
            self.mic = None
        answer_setup_task = self._answer_setup_task
        if answer_setup_task is not None:
            self._answer_setup_task = None
            if answer_setup_task is not asyncio.current_task():
                if not answer_setup_task.done():
                    answer_setup_task.cancel()
                await asyncio.gather(answer_setup_task, return_exceptions=True)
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
        if self.transcript_recorder is not None:
            self.transcript_recorder.close()
            self.transcript_recorder = None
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
        if self.mic is not None:
            self.mic.pause()
        self.bus.publish(StatusChanged("session", "paused", ""))
        return True

    def resume(self) -> bool:
        if self.controlled is None:
            return False
        self.controlled.resume()
        if self.mic is not None:
            self.mic.resume()
        self.bus.publish(StatusChanged("session", "listening", ""))
        return True

    def clear_session(self) -> None:
        if self.voice is not None:
            self.voice.reset()
        self.session_context.clear()
        if self.aggregator is not None:
            self.aggregator.reset()
        if self.service is not None:
            self.service.reset()
        if self.miss_recorder is not None:
            self.miss_recorder.clear()

    def start_voice(self) -> bool:
        if self.mic_mode != "hold":
            return False
        if self.voice is None or self.manager is None or self.aggregator is None:
            return False
        return self.voice.start()

    def stop_voice(self) -> None:
        if self.mic_mode == "hold" and self.voice is not None:
            self.voice.release()

    def toggle_mic_muted(self) -> bool:
        mic = self.mic
        if self.mic_mode != "always" or mic is None:
            return False
        mic.toggle_muted()
        return True

    async def set_mic_mode(self, mode: str) -> bool:
        if mode not in {"hold", "always"} or mode == self.mic_mode:
            return mode == self.mic_mode
        mic = self.mic
        self.mic = None
        if mic is not None:
            await mic.close()
        self.mic_mode = mode
        if mode == "always":
            if self.voice is not None:
                await self.voice.close()
            if self.manager is None or self.aggregator is None:
                return False
            controller = self.mic_controller_factory(
                self.config,
                self.bus,
                self.manager,
                self.aggregator,
                session_log=self._session_log,
            )
            self.mic = controller
            return controller.start()
        self.bus.publish(StatusChanged("mic", "hold", ""))
        return True

    def set_documents(self, documents: tuple[ContextDocument, ...]) -> None:
        if self.service is not None:
            self.service.set_documents(documents)

    def set_transcript_enabled(self, enabled: bool, folder: str = "") -> bool:
        recorder = self.transcript_recorder
        if recorder is None:
            return False
        recorder.set_enabled(enabled, folder)
        self.transcript_enabled = enabled
        if folder.strip():
            self.transcript_folder = folder
        return True

    def retry_transcript(self) -> bool:
        recorder = self.transcript_recorder
        if recorder is None:
            return False
        recorder.retry()
        return True
