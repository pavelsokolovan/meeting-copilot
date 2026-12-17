"""Local faster-whisper backend with bounded asynchronous inference."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import logging
import time
from typing import Any, Callable

from ..audio.base import AUDIO_FRAME_BYTES
from ..config import LocalSttSettings
from ..event_bus import EventBus
from ..events import ErrorEvent, StatusChanged, TranscriptFinal
from ..paths import FROZEN
from ..vad import SpeechClassifier, Utterance, VADSegmenter, WebRtcSpeechClassifier
from .base import STTBackendError
from .guard import drop_reason, normalize_text, speech_span_drop_reason
from .model_download import is_model_downloaded, model_path


_STOP = object()
_logger = logging.getLogger("copilot.stt")


@dataclass(frozen=True, slots=True)
class _QueuedUtterance:
    utterance: Utterance
    language: str


class WhisperBackend:
    """CPU-only faster-whisper implementation of ``STTBackend``."""

    name = "local"

    def __init__(
        self,
        settings: LocalSttSettings,
        language: str,
        event_bus: EventBus,
        *,
        lossless: bool = False,
        model_loader: Callable[[], Any] | None = None,
        classifier: SpeechClassifier | None = None,
        auto_detect: bool = False,
        clock: Callable[[], float] = time.monotonic,
        latency_callback: Callable[[float], None] | None = None,
    ) -> None:
        self.model_name = settings.model
        self.compute_type = settings.compute_type
        self.cpu_threads = settings.cpu_threads
        self.vad_silence_ms = settings.vad_silence_ms
        self.max_utterance_s = settings.max_utterance_s
        self.language = language
        self.auto_detect = auto_detect
        self._last_language = language
        self.event_bus = event_bus
        self.lossless = lossless
        self._model_loader = model_loader
        self._classifier = classifier
        self._clock = clock
        self._latency_callback = latency_callback
        self._model = None
        self._executor: ThreadPoolExecutor | None = None
        self._queue: asyncio.Queue[_QueuedUtterance | object] | None = None
        self._worker_task: asyncio.Task | None = None
        self._segmenter: VADSegmenter | None = None
        self._started = False
        self.dropped_utterances = 0

    async def start(self, language: str) -> None:
        if self._started:
            raise STTBackendError("Whisper backend is already started")
        if language not in {"pl", "en", "ru", "uk"}:
            raise STTBackendError(
                f"Unsupported language {language!r}; expected pl, en, ru, or uk"
            )
        self.dropped_utterances = 0
        self.language = language
        self._last_language = language
        self.event_bus.publish(
            StatusChanged(
                "stt",
                "loading",
                f"backend=local, model={self.model_name}, compute_type={self.compute_type}",
            )
        )

        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="copilot-whisper",
        )
        loop = asyncio.get_running_loop()
        try:
            model_load_started = time.monotonic()
            _logger.info(
                "Whisper model load started model=%s compute_type=%s",
                self.model_name,
                self.compute_type,
            )
            self._model = await loop.run_in_executor(
                self._executor,
                self._load_model,
            )
            _logger.info(
                "Whisper model load completed model=%s duration_s=%.3f",
                self.model_name,
                time.monotonic() - model_load_started,
            )
            classifier = self._classifier or WebRtcSpeechClassifier()
            self._segmenter = VADSegmenter(
                classifier,
                vad_silence_ms=self.vad_silence_ms,
                max_utterance_s=self.max_utterance_s,
                clock=self._clock,
            )
        except Exception as exc:
            _logger.error(
                "Whisper model load failed model=%s duration_s=%.3f class=%s",
                self.model_name,
                time.monotonic() - model_load_started,
                type(exc).__name__,
            )
            self._model = None
            self._executor.shutdown(wait=True, cancel_futures=True)
            self._executor = None
            message = str(exc)
            self.event_bus.publish(ErrorEvent("stt", message, False))
            raise STTBackendError(message) from exc

        self._queue = asyncio.Queue(maxsize=3)
        self._started = True
        self._worker_task = asyncio.create_task(self._worker())
        self.event_bus.publish(
            StatusChanged(
                "stt",
                "ready",
                f"backend=local, model={self.model_name}, "
                f"compute_type={self.compute_type}, language={language}, "
                f"auto_detect={str(self.auto_detect).lower()}",
            )
        )

    async def push(self, pcm16: bytes) -> None:
        await self._push(pcm16, lossless=None)

    async def push_lossless(self, pcm16: bytes) -> None:
        """Push one frame while applying backpressure at utterance boundaries."""
        await self._push(pcm16, lossless=True)

    async def _push(self, pcm16: bytes, *, lossless: bool | None) -> None:
        if len(pcm16) != AUDIO_FRAME_BYTES:
            raise ValueError(
                f"Expected one {AUDIO_FRAME_BYTES}-byte PCM frame, got {len(pcm16)}"
            )
        if not self._started or self._segmenter is None:
            raise STTBackendError("Whisper backend is not started")

        for utterance in self._segmenter.process(pcm16, arrived_at=self._clock()):
            await self._enqueue(utterance, lossless=lossless)

    async def stop(self) -> None:
        if not self._started:
            return
        assert self._segmenter is not None
        assert self._queue is not None
        assert self._worker_task is not None
        for utterance in self._segmenter.flush():
            await self._enqueue(utterance, lossless=True)

        await self._queue.join()
        await self._queue.put(_STOP)
        await self._worker_task
        self._finish_lifecycle()
        self.event_bus.publish(StatusChanged("stt", "stopped", "backend=local"))

    async def transcribe_clip(
        self,
        pcm16: bytes,
        language: str | None = None,
    ) -> tuple[str, str]:
        """Transcribe one complete clip on the backend's serialized executor."""
        if not self._started or self._executor is None or self._model is None:
            raise STTBackendError("Whisper backend is not started")
        requested_language = language or self.language
        if requested_language not in {"pl", "en", "ru", "uk"}:
            raise STTBackendError(
                f"Unsupported language {requested_language!r}; "
                "expected pl, en, ru, or uk"
            )
        if len(pcm16) % 2:
            raise ValueError("PCM16 clip must contain complete 2-byte samples")

        duration_s = len(pcm16) / (2 * 16_000)
        now = self._clock()
        utterance = Utterance(
            pcm16=pcm16,
            t_start=0.0,
            t_end=duration_s,
            speech_duration_s=duration_s,
            speech_end_monotonic=now,
            segment_closed_monotonic=now,
            frame_count=(len(pcm16) + 639) // 640,
        )
        loop = asyncio.get_running_loop()
        if self.auto_detect:
            text, probabilities, actual_language = await loop.run_in_executor(
                self._executor,
                _transcribe_auto_sync,
                self._model,
                utterance,
                requested_language,
            )
            self._last_language = actual_language
        else:
            text, probabilities = await loop.run_in_executor(
                self._executor,
                _transcribe_sync,
                self._model,
                utterance,
                requested_language,
            )
            actual_language = requested_language
        if drop_reason(utterance, text, probabilities):
            return "", actual_language
        return normalize_text(text), actual_language

    async def abort(self) -> None:
        """Discard waiting utterances; allow an active inference to finish."""
        if not self._started:
            return
        assert self._queue is not None
        assert self._worker_task is not None
        while True:
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            else:
                self._queue.task_done()
        await self._queue.put(_STOP)
        await self._worker_task
        self._finish_lifecycle()
        self.event_bus.publish(StatusChanged("stt", "stopped", "backend=local; aborted"))

    def _load_model(self):
        if self._model_loader is not None:
            try:
                return self._model_loader()
            except STTBackendError:
                raise
            except Exception as exc:
                raise STTBackendError(
                    f"Whisper model {self.model_name!r} could not be loaded. "
                    "Download it explicitly with "
                    f"python tools/download_model.py --model {self.model_name}."
                ) from exc
        try:
            if FROZEN and not is_model_downloaded(self.model_name):
                raise STTBackendError(
                    f"Whisper model {self.model_name!r} is not available. "
                    "Connect to the internet and restart Meeting Copilot to "
                    "download it, or use Deepgram transcription."
                )
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise STTBackendError(
                'faster-whisper is unavailable. Install it with '
                'python -m pip install -e ".[stt-local]".'
            ) from exc

        try:
            return WhisperModel(
                str(model_path(self.model_name)) if FROZEN else self.model_name,
                device="cpu",
                compute_type=self.compute_type,
                cpu_threads=self.cpu_threads,
                local_files_only=True,
            )
        except Exception as exc:
            raise STTBackendError(
                f"Whisper model {self.model_name!r} is not available locally or "
                "could not be loaded. Download it explicitly with "
                f"python tools/download_model.py --model {self.model_name}."
            ) from exc

    async def _enqueue(
        self,
        utterance: Utterance,
        *,
        lossless: bool | None = None,
    ) -> None:
        assert self._queue is not None
        short_span_reason = speech_span_drop_reason(utterance)
        if short_span_reason is not None:
            _logger.info(
                "Dropped Whisper utterance: %s; speech_span=%.3fs",
                short_span_reason,
                utterance.speech_duration_s,
            )
            return
        queued = _QueuedUtterance(utterance, self.language)
        wait_for_space = self.lossless if lossless is None else lossless
        if wait_for_space:
            await self._queue.put(queued)
            return

        if self._queue.full():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            else:
                self._queue.task_done()
                self.dropped_utterances += 1
                self.event_bus.publish(
                    ErrorEvent(
                        "stt",
                        "STT backlog full; dropped the oldest waiting utterance "
                        f"({self.dropped_utterances} dropped total).",
                        True,
                    )
                )
        self._queue.put_nowait(queued)

    async def _worker(self) -> None:
        assert self._queue is not None
        assert self._executor is not None
        assert self._model is not None
        loop = asyncio.get_running_loop()
        while True:
            item = await self._queue.get()
            if item is _STOP:
                self._queue.task_done()
                return

            assert isinstance(item, _QueuedUtterance)
            utterance = item.utterance
            infer_started = self._clock()
            try:
                if self.auto_detect:
                    (
                        text,
                        no_speech_probabilities,
                        actual_language,
                    ) = await loop.run_in_executor(
                        self._executor,
                        _transcribe_auto_sync,
                        self._model,
                        utterance,
                        self._last_language,
                    )
                    self._last_language = actual_language
                else:
                    text, no_speech_probabilities = await loop.run_in_executor(
                        self._executor,
                        _transcribe_sync,
                        self._model,
                        utterance,
                        item.language,
                    )
                    actual_language = item.language
            except Exception as exc:
                _logger.warning(
                    "Whisper inference failed (%s) for %.3fs speech span",
                    type(exc).__name__,
                    utterance.speech_duration_s,
                )
                self.event_bus.publish(
                    ErrorEvent("stt", f"Transcription failed: {exc}", True)
                )
                self._queue.task_done()
                continue

            reason = drop_reason(utterance, text, no_speech_probabilities)
            finalized_at = self._clock()
            vad_wait = max(
                0.0,
                utterance.segment_closed_monotonic - utterance.speech_end_monotonic,
            )
            queue_wait = max(
                0.0,
                infer_started - utterance.segment_closed_monotonic,
            )
            inference_time = max(0.0, finalized_at - infer_started)
            total_latency = max(
                0.0,
                finalized_at - utterance.speech_end_monotonic,
            )
            if reason:
                _logger.info(
                    "Dropped Whisper result: %s; speech_span=%.3fs",
                    reason,
                    utterance.speech_duration_s,
                )
            else:
                _logger.info(
                    "Whisper timings: vad_wait=%.3fs queue_wait=%.3fs "
                    "inference=%.3fs speech_end_to_final=%.3fs",
                    vad_wait,
                    queue_wait,
                    inference_time,
                    total_latency,
                )
                if self._latency_callback is not None:
                    self._latency_callback(total_latency)
                self.event_bus.publish(
                    TranscriptFinal(
                        text=normalize_text(text),
                        lang=actual_language,
                        t_start=utterance.t_start,
                        t_end=utterance.t_end,
                        speech_end_mono=utterance.speech_end_monotonic,
                        final_mono=finalized_at,
                    )
                )
            self._queue.task_done()

    def _finish_lifecycle(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=True)
        self._executor = None
        self._queue = None
        self._worker_task = None
        self._segmenter = None
        self._model = None
        self._started = False


def _transcribe_sync(model, utterance: Utterance, language: str):
    audio = _utterance_audio(utterance)
    segments, _info = model.transcribe(
        audio,
        language=language,
        task="transcribe",
        beam_size=1,
        temperature=0.0,
        condition_on_previous_text=False,
        vad_filter=False,
    )
    return _consume_segments(segments)


def _transcribe_auto_sync(
    model,
    utterance: Utterance,
    fallback_language: str,
):
    audio = _utterance_audio(utterance)
    segments, info = model.transcribe(
        audio,
        language=None,
        task="transcribe",
        beam_size=1,
        temperature=0.0,
        condition_on_previous_text=False,
        vad_filter=False,
    )
    detected_language = getattr(info, "language", None)
    probability = float(getattr(info, "language_probability", 0.0) or 0.0)
    if (
        detected_language in {"pl", "en", "ru", "uk"}
        and probability >= 0.5
    ):
        text, no_speech_probabilities = _consume_segments(segments)
        return text, no_speech_probabilities, detected_language

    segments, _info = model.transcribe(
        audio,
        language=fallback_language,
        task="transcribe",
        beam_size=1,
        temperature=0.0,
        condition_on_previous_text=False,
        vad_filter=False,
    )
    text, no_speech_probabilities = _consume_segments(segments)
    return text, no_speech_probabilities, fallback_language


def _utterance_audio(utterance: Utterance):
    import numpy as np

    audio = np.frombuffer(utterance.pcm16, dtype="<i2").astype(np.float32)
    audio /= 32768.0
    return audio


def _consume_segments(segments) -> tuple[str, list[float]]:
    texts: list[str] = []
    no_speech_probabilities: list[float] = []
    for segment in segments:
        texts.append(str(segment.text))
        no_speech_probabilities.append(float(getattr(segment, "no_speech_prob", 0.0)))
    return " ".join(texts), no_speech_probabilities
