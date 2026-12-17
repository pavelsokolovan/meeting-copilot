"""Runtime selection, lifecycle, fallback, and accounting for STT providers."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import math
import time
from pathlib import Path
from typing import Literal

from ..audio.base import AUDIO_FRAME_BYTES
from ..config import AppConfig, SttSettings
from ..event_bus import EventBus
from ..events import ErrorEvent, StatusChanged
from ..secrets import get_deepgram_api_key
from . import _cloud_extra_available, create_stt_backend
from .base import STTBackend, STTBackendError
from .deepgram_clip import DeepgramClipTranscriber
from .usage import DeepgramUsageStore, UsageLedgerError


_logger = logging.getLogger("copilot.stt")
BackendName = Literal["deepgram", "local"]
_AUTO_FALLBACK_REASONS = frozenset(
    {"rejected", "credit", "retry_limit", "unavailable"}
)


class STTManagerError(STTBackendError):
    """An actionable manager lifecycle or provider-selection error."""


class _ProviderCleanupError(STTManagerError):
    """A failed provider cleanup that prevents a safe transition."""


class STTManager:
    """Own the active STT provider and serialize all provider transitions."""

    def __init__(
        self,
        settings: AppConfig | SttSettings,
        event_bus: EventBus,
        *,
        lossless: bool = False,
        config_path: str | Path | None = None,
        backend_factory: Callable[[BackendName], STTBackend] | None = None,
        usage_store: DeepgramUsageStore | None = None,
        key_lookup: Callable[[], str | None] | None = None,
        cloud_available: Callable[[], bool] | None = None,
        latency_callback: Callable[[float], None] | None = None,
    ) -> None:
        self.settings = getattr(settings, "stt", settings)
        self.event_bus = event_bus
        self.lossless = lossless
        self.config_path = config_path
        self._usage_store = usage_store or DeepgramUsageStore()
        self._key_lookup = key_lookup or (
            lambda: get_deepgram_api_key(self.config_path)
        )
        self._cloud_available = cloud_available or _cloud_extra_available
        self._latency_callback = latency_callback
        self._backend_factory = backend_factory or self._create_backend
        self._lock = asyncio.Lock()
        self._usage_lock = asyncio.Lock()
        self._active: STTBackend | None = None
        self._language: str | None = None
        self._started = False
        self._resolved_api_key: str | None = None
        self._usage_loaded = False
        self._total_streamed_seconds = 0.0
        self._last_backend_seconds = 0.0
        self._manual_budget_override = False
        self._terminal_error: STTBackendError | None = None
        self._last_start_failure_reason: str | None = None
        self._usage_last_saved_mono = 0.0
        self._usage_save_failures = 0
        self._cloud_recovery_task: asyncio.Task[None] | None = None
        self._cloud_recovery_interval_s = 30.0
        self._cloud_recovery_allowed = True

    @property
    def active_backend(self) -> str | None:
        if not self._started:
            return None
        return getattr(self._active, "name", None)

    @property
    def terminal_error(self) -> STTBackendError | None:
        active_error = self._terminal_error_for(self._active)
        return active_error or self._terminal_error

    @property
    def total_streamed_seconds(self) -> float:
        return self._total_streamed_seconds

    def _create_backend(self, name: BackendName) -> STTBackend:
        provider_settings = self.settings.model_copy(update={"backend": name})
        return create_stt_backend(
            provider_settings,
            self.event_bus,
            lossless=self.lossless,
            latency_callback=self._latency_callback,
            config_path=self.config_path,
            api_key=self._resolved_api_key if name == "deepgram" else None,
        )

    def _budget_seconds(self) -> float:
        return float(self.settings.deepgram_budget_minutes * 60)

    def _publish_selected(self, name: BackendName, reason: str) -> None:
        self.event_bus.publish(
            StatusChanged("stt", "selected", f"backend={name}; reason={reason}")
        )

    def _get_api_key(self) -> str | None:
        key = self._key_lookup()
        self._resolved_api_key = key.strip() if key and key.strip() else None
        return self._resolved_api_key

    def _load_usage(self) -> float:
        if not self._usage_loaded:
            self._total_streamed_seconds = self._usage_store.load()
            self._usage_loaded = True
        return self._total_streamed_seconds

    def _resolve_initial_backend(self) -> tuple[BackendName, str]:
        mode = self.settings.backend
        if mode == "local":
            return "local", "configured local backend"

        key_lookup_started = time.monotonic()
        _logger.info("Deepgram API key lookup started")
        api_key = self._get_api_key()
        _logger.info(
            "Deepgram API key lookup completed duration_s=%.3f configured=%s",
            time.monotonic() - key_lookup_started,
            bool(api_key),
        )
        cloud_available = self._cloud_available()
        if mode == "deepgram":
            missing = []
            if not api_key:
                missing.append("DEEPGRAM_API_KEY")
            if not cloud_available:
                missing.append("stt-cloud extra")
            if missing:
                raise STTManagerError(
                    "Deepgram is unavailable: missing "
                    + " and ".join(missing)
                    + '. Install with python -m pip install -e ".[stt-cloud]".'
                )
            try:
                self._load_usage()
            except UsageLedgerError as exc:
                raise STTManagerError(str(exc)) from None
            return "deepgram", "configured cloud backend"

        if not api_key:
            return "local", "DEEPGRAM_API_KEY is not configured"
        if not cloud_available:
            return "local", 'the optional "stt-cloud" extra is not installed'
        try:
            usage = self._load_usage()
        except UsageLedgerError as exc:
            self.event_bus.publish(ErrorEvent("stt", str(exc), True))
            return "local", "usage ledger is untrusted; cloud STT is disabled"
        if usage >= self._budget_seconds():
            return (
                "local",
                f"soft usage budget reached ({usage / 60:.2f} of "
                f"{self.settings.deepgram_budget_minutes} minutes)",
            )
        return "deepgram", "cloud STT is configured and usage is below budget"

    async def start(self, language: str) -> None:
        async with self._lock:
            if self._started or self._active is not None:
                raise STTManagerError(
                    "STT manager is already active; stop or abort it before restarting."
                )
            if language not in {"pl", "en", "ru", "uk"}:
                raise STTManagerError(
                    "Unsupported language; expected pl, en, ru, or uk."
                )
            self._language = language
            self._terminal_error = None
            self._last_start_failure_reason = None
            self._manual_budget_override = False
            self._cloud_recovery_allowed = True
            self._usage_loaded = False
            self._last_backend_seconds = 0.0
            try:
                name, reason = self._resolve_initial_backend()
            except STTBackendError as exc:
                self.event_bus.publish(ErrorEvent("stt", str(exc), False))
                self.event_bus.publish(StatusChanged("stt", "failed", "provider selection failed"))
                raise

            self._publish_selected(name, reason)
            if name == "local":
                await self._start_initial_provider("local")
                self.event_bus.publish(
                    StatusChanged(
                        "stt",
                        "ready",
                        f"backend=local; reason={reason}",
                    )
                )
                self._ensure_cloud_recovery()
                return

            try:
                await self._start_provider("deepgram")
            except STTBackendError:
                if (
                    self.settings.backend != "auto"
                    or self._last_start_failure_reason not in _AUTO_FALLBACK_REASONS
                ):
                    self.event_bus.publish(
                        StatusChanged("stt", "failed", "backend=deepgram; startup failed")
                    )
                    raise
                self.event_bus.publish(
                    ErrorEvent(
                        "stt",
                        "Deepgram could not start; switching to local Whisper.",
                        True,
                    )
                )
                self.event_bus.publish(
                    StatusChanged(
                        "stt",
                        "switching",
                        "from=deepgram; to=local; reason=cloud startup failed",
                    )
                )
                await self._start_initial_provider("local")
                self.event_bus.publish(
                    StatusChanged(
                        "stt",
                        "ready",
                        "backend=local; reason=Deepgram startup failed",
                    )
                )
                self._ensure_cloud_recovery()
                return
            self._started = True
            self.event_bus.publish(
                StatusChanged(
                    "stt",
                    "ready",
                    f"backend=deepgram; reason={reason}",
                )
            )

    async def _start_initial_provider(self, name: BackendName) -> None:
        try:
            await self._start_provider(name)
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            self._publish_failure(
                "Local Whisper could not be started; verify its installation and "
                "downloaded model."
                if name == "local"
                else "Deepgram could not be started.",
            )
            raise

    async def _start_provider(self, name: BackendName) -> None:
        if self._language is None:
            raise STTManagerError("Start the STT manager before selecting a provider.")
        backend = self._backend_factory(name)
        if name == "deepgram":
            self._last_backend_seconds = 0.0
        try:
            await backend.start(self._language)
        except BaseException:
            if name == "deepgram":
                reason = getattr(backend, "terminal_reason", None)
                self._last_start_failure_reason = (
                    reason if isinstance(reason, str) else None
                )
            try:
                await self._cleanup_partial_backend(backend)
            except _ProviderCleanupError:
                self._last_start_failure_reason = None
                raise
            raise
        self._active = backend
        self._started = True

    async def _cleanup_partial_backend(self, backend: STTBackend) -> None:
        abort = getattr(backend, "abort", None)
        cleanup = abort if abort is not None else backend.stop
        try:
            await cleanup()
        except Exception:
            _logger.warning("Could not clean up a partially started STT provider")
            self._active = backend
            self._started = False
            raise _ProviderCleanupError(
                f"Could not clean up the partially started {backend.name} provider."
            ) from None

    async def push(self, pcm16: bytes) -> None:
        await self._push(pcm16, lossless=False)

    async def push_lossless(self, pcm16: bytes) -> None:
        await self._push(pcm16, lossless=True)

    async def transcribe_clip(self, pcm16: bytes) -> tuple[str, str]:
        """Transcribe a complete clip with the provider active at release time."""
        if len(pcm16) % 2:
            raise ValueError("PCM16 clip must contain complete 2-byte samples")
        async with self._lock:
            if not self._started or self._active is None or self._language is None:
                raise STTManagerError("STT manager is not active.")
            backend = self._active
            language = self._language
            backend_name = backend.name
            api_key = self._resolved_api_key

        if backend_name == "local":
            transcribe = getattr(backend, "transcribe_clip", None)
            if transcribe is None:
                raise STTManagerError("The local STT provider cannot transcribe clips.")
            return await transcribe(pcm16, language)

        clip_method = getattr(backend, "transcribe_clip", None)
        if clip_method is not None:
            await self._account_clip_usage(len(pcm16) / 32_000.0)
            return await clip_method(pcm16, language)
        if not api_key:
            api_key = await asyncio.to_thread(self._get_api_key)
        if not api_key:
            raise STTManagerError("Deepgram is unavailable: missing DEEPGRAM_API_KEY.")

        sent = False

        def mark_sent() -> None:
            nonlocal sent
            sent = True

        transcriber = DeepgramClipTranscriber(
            self.settings,
            api_key,
            language=language,
            on_sent=mark_sent,
        )
        try:
            return await transcriber.transcribe_clip(pcm16)
        finally:
            if sent:
                await self._account_clip_usage(len(pcm16) / 32_000.0)

    async def _push(self, pcm16: bytes, *, lossless: bool) -> None:
        if len(pcm16) != AUDIO_FRAME_BYTES:
            raise ValueError(
                f"Expected one {AUDIO_FRAME_BYTES}-byte PCM frame, got {len(pcm16)}"
            )
        async with self._lock:
            if not self._started or self._active is None:
                raise STTManagerError("STT manager is not active.")

            backend = self._active
            terminal_error = self._terminal_error_for(backend)
            if terminal_error is not None:
                self._terminal_error = terminal_error
                if (
                    backend.name == "deepgram"
                    and self.settings.backend == "auto"
                    and self._should_auto_fallback(backend)
                ):
                    await self._fallback_to_local(
                        "Deepgram stream failed after its reconnect attempts",
                        graceful=False,
                    )
                    await self._push_active(pcm16, lossless=lossless)
                    return
                raise STTManagerError("The active Deepgram stream has failed.")

            try:
                await self._push_backend(backend, pcm16, lossless=lossless)
            except STTBackendError:
                terminal_error = self._terminal_error_for(backend)
                if (
                    backend.name != "deepgram"
                    or self.settings.backend != "auto"
                    or terminal_error is None
                    or not self._should_auto_fallback(backend)
                ):
                    raise
                self._terminal_error = terminal_error
                await self._fallback_to_local(
                    "Deepgram stream failed after its reconnect attempts",
                    graceful=False,
                )
                await self._push_active(pcm16, lossless=lossless)
                return

            if backend.name == "deepgram":
                await self._sync_usage(backend)
                terminal_error = self._terminal_error_for(backend)
                if (
                    terminal_error is not None
                    and self.settings.backend == "auto"
                    and self._should_auto_fallback(backend)
                ):
                    self._terminal_error = terminal_error
                    await self._fallback_to_local(
                        "Deepgram stream failed after its reconnect attempts",
                        graceful=False,
                    )
                    return
                if (
                    self.settings.backend == "auto"
                    and not self._manual_budget_override
                    and self._total_streamed_seconds >= self._budget_seconds()
                ):
                    reason = (
                        f"soft usage budget reached "
                        f"({self._total_streamed_seconds / 60:.2f} of "
                        f"{self.settings.deepgram_budget_minutes} minutes)"
                    )
                    await self._fallback_to_local(reason, graceful=True)

    async def _push_active(self, pcm16: bytes, *, lossless: bool) -> None:
        backend = self._active
        if backend is None:
            raise STTManagerError("No STT provider is active.")
        await self._push_backend(backend, pcm16, lossless=lossless)

    @staticmethod
    async def _push_backend(
        backend: STTBackend,
        pcm16: bytes,
        *,
        lossless: bool,
    ) -> None:
        push_lossless = getattr(backend, "push_lossless", None) if lossless else None
        if push_lossless is not None:
            await push_lossless(pcm16)
        else:
            await backend.push(pcm16)

    @staticmethod
    def _terminal_error_for(backend: STTBackend | None) -> STTBackendError | None:
        if backend is None:
            return None
        error = getattr(backend, "terminal_error", None)
        return error if isinstance(error, STTBackendError) else None

    @staticmethod
    def _should_auto_fallback(backend: STTBackend) -> bool:
        return getattr(backend, "terminal_reason", None) in _AUTO_FALLBACK_REASONS

    async def _sync_usage(self, backend: STTBackend) -> None:
        async with self._usage_lock:
            streamed = getattr(backend, "streamed_seconds", None)
            if streamed is None:
                return
            if (
                isinstance(streamed, bool)
                or not isinstance(streamed, (int, float))
                or not math.isfinite(streamed)
                or streamed < 0
            ):
                raise STTManagerError(
                    "Deepgram reported an invalid streamed-audio counter."
                )
            streamed = float(streamed)
            if streamed < self._last_backend_seconds:
                self._last_backend_seconds = streamed
                return
            delta = streamed - self._last_backend_seconds
            force_save = getattr(backend, "_force_usage_save", False)
            if delta <= 0:
                if force_save:
                    try:
                        await asyncio.to_thread(
                            self._usage_store.save,
                            self._total_streamed_seconds,
                        )
                        self._usage_save_failures = 0
                        self._usage_last_saved_mono = time.monotonic()
                    except UsageLedgerError as exc:
                        self.event_bus.publish(
                            ErrorEvent("stt", str(exc), True)
                        )
                        raise
                return
            total = self._total_streamed_seconds + delta
            now = time.monotonic()
            first_save = self._usage_last_saved_mono == 0.0
            due = first_save or now - self._usage_last_saved_mono >= 10.0
            if not force_save and not due:
                self._total_streamed_seconds = total
                self._last_backend_seconds = streamed
                return
            try:
                await asyncio.to_thread(self._usage_store.save, total)
                self._usage_save_failures = 0
                self._usage_last_saved_mono = now
            except UsageLedgerError as exc:
                self._usage_save_failures += 1
                self._usage_last_saved_mono = now
                self._total_streamed_seconds = total
                self._last_backend_seconds = streamed
                if not first_save and self._usage_save_failures < 3:
                    _logger.warning("Periodic Deepgram usage save failed")
                    return
                cleanup_failed = False
                try:
                    await self._stop_provider(backend, graceful=False)
                except STTBackendError:
                    cleanup_failed = True
                    _logger.warning(
                        "Deepgram cleanup failed after a usage-ledger error"
                    )
                finally:
                    if self._active is backend or self._active is None:
                        self._active = backend if cleanup_failed else None
                        self._started = False
                self._publish_failure(str(exc))
                raise
            self._total_streamed_seconds = total
            self._last_backend_seconds = streamed

    async def _account_clip_usage(self, duration_s: float) -> None:
        if not math.isfinite(duration_s) or duration_s < 0:
            raise STTManagerError("Deepgram clip duration is invalid.")
        async with self._usage_lock:
            self._load_usage()
            total = self._total_streamed_seconds + duration_s
            try:
                await asyncio.to_thread(self._usage_store.save, total)
                self._usage_save_failures = 0
                self._usage_last_saved_mono = time.monotonic()
            except UsageLedgerError as exc:
                self.event_bus.publish(ErrorEvent("stt", str(exc), True))
            self._total_streamed_seconds = total

    async def _fallback_to_local(self, reason: str, *, graceful: bool) -> None:
        backend = self._active
        if backend is None:
            raise STTManagerError("No cloud provider is active for fallback.")
        self.event_bus.publish(
            StatusChanged(
                "stt",
                "switching",
                f"from=deepgram; to=local; reason={reason}",
            )
        )
        try:
            await self._stop_provider(backend, graceful=graceful)
        except STTManagerError as exc:
            self._started = False
            self._publish_failure(str(exc))
            raise
        self._active = None
        await self._sync_usage(backend)
        self._manual_budget_override = False
        try:
            await self._start_provider("local")
        except BaseException:
            self._active = None
            self._started = False
            self._publish_failure(
                "Local Whisper could not be started after Deepgram stopped; "
                "verify its installation and downloaded model."
            )
            raise
        self.event_bus.publish(
            StatusChanged(
                "stt",
                "ready",
                f"backend=local; reason={reason}",
            )
        )
        self._terminal_error = None
        self._ensure_cloud_recovery()

    def _ensure_cloud_recovery(self) -> None:
        if self.settings.backend != "auto":
            return
        task = self._cloud_recovery_task
        if task is not None and not task.done():
            return
        self._cloud_recovery_task = asyncio.create_task(
            self._recover_cloud_loop()
        )

    async def _recover_cloud_loop(self) -> None:
        try:
            while self._started and self.active_backend == "local":
                await asyncio.sleep(self._cloud_recovery_interval_s)
                if not self._started or self.active_backend != "local":
                    return
                recovered = await self._recover_cloud_once()
                _logger.info(
                    "Deepgram cloud recovery attempt completed recovered=%s",
                    recovered,
                )
        except asyncio.CancelledError:
            raise
        except STTBackendError as exc:
            _logger.exception("Automatic STT recovery failed")
            self.event_bus.publish(ErrorEvent("stt", str(exc), True))

    async def _recover_cloud_once(self) -> bool:
        old_backend = self._active
        if (
            self.settings.backend != "auto"
            or not self._cloud_recovery_allowed
            or not self._started
            or old_backend is None
            or old_backend.name != "local"
        ):
            return False
        api_key = await asyncio.to_thread(self._get_api_key)
        if not api_key or not self._cloud_available():
            return False
        try:
            usage = self._load_usage()
        except UsageLedgerError as exc:
            _logger.warning("Cloud recovery disabled: %s", exc)
            return False
        if usage >= self._budget_seconds():
            return False
        language = self._language
        if language is None:
            raise STTManagerError("Cloud recovery requires a started STT manager.")

        candidate = self._backend_factory("deepgram")
        provider_bus = getattr(candidate, "event_bus", None)
        if isinstance(provider_bus, EventBus):
            # Probes must not publish failures for the healthy local stream.
            setattr(candidate, "event_bus", EventBus())
        adopted = False
        try:
            try:
                await candidate.start(language)
            except STTBackendError as exc:
                _logger.warning(
                    "Deepgram recovery probe failed; Whisper remains active: %s",
                    exc,
                )
                return False
            async with self._lock:
                if (
                    not self._started
                    or self._active is not old_backend
                    or not self._cloud_recovery_allowed
                    or self._total_streamed_seconds >= self._budget_seconds()
                    or self._terminal_error_for(candidate) is not None
                ):
                    return False
                if isinstance(provider_bus, EventBus):
                    setattr(candidate, "event_bus", provider_bus)
                self._active = candidate
                self._last_backend_seconds = 0.0
                self._terminal_error = None
                self._manual_budget_override = False
                adopted = True
                self.event_bus.publish(
                    StatusChanged(
                        "stt", "ready", "backend=deepgram; reason=cloud recovered"
                    )
                )
            try:
                await self._stop_provider(old_backend, graceful=True)
            except asyncio.CancelledError:
                await self._stop_provider(old_backend, graceful=False)
                raise
            return True
        finally:
            if not adopted:
                await self._stop_provider(candidate, graceful=False)

    async def _stop_provider(self, backend: STTBackend, *, graceful: bool) -> None:
        if backend.name == "deepgram":
            setattr(backend, "_force_usage_save", True)
        if graceful:
            try:
                await backend.stop()
                return
            except Exception:
                _logger.warning("Graceful STT provider stop failed; aborting it")
        abort = getattr(backend, "abort", None)
        if abort is None:
            if not graceful:
                await backend.stop()
            return
        try:
            await abort()
        except Exception:
            raise STTManagerError("STT provider cleanup failed during a transition.") from None

    def _publish_failure(self, message: str) -> None:
        self.event_bus.publish(ErrorEvent("stt", message, False))
        self.event_bus.publish(StatusChanged("stt", "failed", message))

    async def switch_backend(self, target: BackendName) -> None:
        if target not in ("deepgram", "local"):
            raise ValueError("target must be 'deepgram' or 'local'")
        async with self._lock:
            old_backend = self._active
            if not self._started or old_backend is None:
                raise STTManagerError("STT manager is not active.")
            if old_backend.name == target:
                self._cloud_recovery_allowed = target != "local"
                return

            if target == "deepgram":
                missing = []
                if not self._get_api_key():
                    missing.append("DEEPGRAM_API_KEY")
                if not self._cloud_available():
                    missing.append("stt-cloud extra")
                if missing:
                    raise STTManagerError(
                        "Deepgram is unavailable: missing " + " and ".join(missing) + "."
                    )
                try:
                    self._load_usage()
                except UsageLedgerError as exc:
                    raise STTManagerError(str(exc)) from None

            previous_name = old_backend.name
            previous_healthy = self._terminal_error_for(old_backend) is None
            previous_budget_override = self._manual_budget_override
            if target == "deepgram":
                self._manual_budget_override = (
                    self._total_streamed_seconds >= self._budget_seconds()
                )
            else:
                self._manual_budget_override = False
            detail = f"from={previous_name}; to={target}; reason=manual switch"
            if target == "deepgram" and self._manual_budget_override:
                detail += "; manual override of soft usage budget"
            self.event_bus.publish(StatusChanged("stt", "switching", detail))

            try:
                await self._stop_provider(old_backend, graceful=previous_healthy)
            except asyncio.CancelledError:
                try:
                    await self._stop_provider(old_backend, graceful=False)
                except STTBackendError:
                    _logger.warning("Provider cleanup failed after switch cancellation")
                self._active = None
                self._started = False
                self._manual_budget_override = False
                raise
            except STTManagerError as exc:
                self._started = False
                self._publish_failure(str(exc))
                raise
            self._active = None
            if previous_name == "deepgram":
                await self._sync_usage(old_backend)
            try:
                await self._start_provider(target)
            except _ProviderCleanupError as exc:
                self._started = False
                self._publish_failure(str(exc))
                raise
            except asyncio.CancelledError:
                restored = False
                if previous_healthy:
                    try:
                        if previous_name == "deepgram":
                            self._get_api_key()
                        await self._start_provider(previous_name)
                        restored = True
                    except Exception:
                        self._active = None
                        self._started = False
                if restored:
                    self._manual_budget_override = previous_budget_override
                    self.event_bus.publish(
                        StatusChanged(
                            "stt",
                            "ready",
                            f"backend={previous_name}; switch cancelled",
                        )
                    )
                else:
                    self._active = None
                    self._started = False
                    self._publish_failure(
                        "Provider switch was cancelled and no provider could be restored."
                    )
                raise
            except Exception:
                restored = False
                if previous_healthy:
                    try:
                        if previous_name == "deepgram":
                            self._get_api_key()
                        await self._start_provider(previous_name)
                        restored = True
                    except Exception:
                        self._active = None
                        self._started = False
                if restored:
                    self._manual_budget_override = previous_budget_override
                    self.event_bus.publish(
                        ErrorEvent(
                            "stt",
                            f"Could not switch to {target}; {previous_name} remains active.",
                            True,
                        )
                    )
                    self.event_bus.publish(
                        StatusChanged(
                            "stt",
                            "ready",
                            f"backend={previous_name}; manual switch failed",
                        )
                    )
                    raise STTManagerError(
                        f"Could not switch to {target}; {previous_name} remains active."
                    ) from None
                self._publish_failure(
                    f"Could not switch to {target}; no STT provider could be restored."
                )
                self._started = False
                raise STTManagerError(
                    f"Could not switch to {target}; no STT provider could be restored."
                ) from None

            self._terminal_error = None
            self._cloud_recovery_allowed = target != "local"
            self.event_bus.publish(
                StatusChanged("stt", "ready", f"backend={target}; reason=manual switch")
            )

    async def _cancel_cloud_recovery(self) -> None:
        task = self._cloud_recovery_task
        self._cloud_recovery_task = None
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def stop(self) -> None:
        await self._cancel_cloud_recovery()
        async with self._lock:
            backend = self._active
            if backend is None:
                self._started = False
                return
            terminal_error = self._terminal_error_for(backend)
            if terminal_error is not None:
                self._terminal_error = terminal_error
            try:
                try:
                    await self._stop_provider(backend, graceful=True)
                finally:
                    if backend.name == "deepgram":
                        await self._sync_usage(backend)
            except STTManagerError as exc:
                self._started = False
                self._publish_failure(str(exc))
                raise
            finally:
                if self._active is not backend or self._started:
                    self._active = None
                    self._started = False
                    self._manual_budget_override = False

    async def abort(self) -> None:
        await self._cancel_cloud_recovery()
        async with self._lock:
            backend = self._active
            if backend is None:
                self._started = False
                return
            terminal_error = self._terminal_error_for(backend)
            if terminal_error is not None:
                self._terminal_error = terminal_error
            try:
                try:
                    await self._stop_provider(backend, graceful=False)
                finally:
                    if backend.name == "deepgram":
                        await self._sync_usage(backend)
            except asyncio.CancelledError:
                self._started = False
                raise
            except STTManagerError as exc:
                self._started = False
                self._publish_failure(str(exc))
                raise
            finally:
                if self._active is not backend or self._started:
                    self._active = None
                    self._started = False
                    self._manual_budget_override = False
