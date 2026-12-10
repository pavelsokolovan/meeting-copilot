"""Speech-to-text interfaces and local backend selection."""

from typing import Any, Callable

from ..config import AppConfig, SttSettings
from ..event_bus import EventBus
from ..events import StatusChanged
from ..vad import SpeechClassifier
from .base import STTBackend, STTBackendError
from .whisper_backend import WhisperBackend


class STTSelectionError(RuntimeError):
    """The requested STT backend is not available in this milestone."""


def create_stt_backend(
    settings: AppConfig | SttSettings,
    event_bus: EventBus,
    *,
    lossless: bool = False,
    model_loader: Callable[[], Any] | None = None,
    classifier: SpeechClassifier | None = None,
    latency_callback: Callable[[float], None] | None = None,
) -> WhisperBackend:
    """Create the local M3 backend without importing optional STT packages."""
    stt_settings = getattr(settings, "stt", settings)
    backend_name = stt_settings.backend
    if backend_name == "deepgram":
        raise STTSelectionError(
            "The Deepgram backend is not implemented in M3. "
            "Set stt.backend = 'local' in config.toml."
        )

    if backend_name == "auto":
        event_bus.publish(
            StatusChanged(
                "stt",
                "selected",
                "Using local Whisper; Deepgram is not implemented yet.",
            )
        )
    return WhisperBackend(
        stt_settings.local,
        stt_settings.language,
        event_bus,
        lossless=lossless,
        model_loader=model_loader,
        classifier=classifier,
        latency_callback=latency_callback,
    )


__all__ = [
    "STTBackend",
    "STTBackendError",
    "STTSelectionError",
    "WhisperBackend",
    "create_stt_backend",
]
