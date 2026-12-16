"""Speech-to-text interfaces and backend selection."""

import importlib.util
from typing import Any, Callable

from ..config import AppConfig, SttSettings
from ..event_bus import EventBus
from ..events import StatusChanged
from ..vad import SpeechClassifier
from .base import STTBackend, STTBackendError
from .whisper_backend import WhisperBackend


class STTSelectionError(RuntimeError):
    """The requested STT backend is not available."""


def _cloud_extra_available() -> bool:
    return (
        importlib.util.find_spec("websockets") is not None
        and importlib.util.find_spec("dotenv") is not None
    )


def create_stt_backend(
    settings: AppConfig | SttSettings,
    event_bus: EventBus,
    *,
    lossless: bool = False,
    model_loader: Callable[[], Any] | None = None,
    classifier: SpeechClassifier | None = None,
    latency_callback: Callable[[float], None] | None = None,
    config_path: str | None = None,
    api_key: str | None = None,
) -> STTBackend:
    """Create a backend without eagerly importing optional STT packages."""
    stt_settings = getattr(settings, "stt", settings)
    backend_name = stt_settings.backend
    if backend_name == "local":
        return WhisperBackend(
            stt_settings.local,
            stt_settings.language,
            event_bus,
            auto_detect=getattr(stt_settings, "auto_detect_language", False),
            lossless=lossless,
            model_loader=model_loader,
            classifier=classifier,
            latency_callback=latency_callback,
        )

    if api_key is None:
        from ..secrets import get_deepgram_api_key

        api_key = get_deepgram_api_key(config_path)
    cloud_available = _cloud_extra_available()

    if backend_name == "deepgram":
        missing = []
        if not api_key:
            missing.append("DEEPGRAM_API_KEY")
        if not cloud_available:
            missing.append("stt-cloud extra")
        if missing:
            raise STTSelectionError(
                "Deepgram is unavailable: missing " + " and ".join(missing) +
                '. Install with python -m pip install -e ".[stt-cloud]".'
            )

    if backend_name == "auto" and (not api_key or not cloud_available):
        reason = "No DEEPGRAM_API_KEY" if not api_key else "stt-cloud extra is not installed"
        event_bus.publish(
            StatusChanged(
                "stt",
                "selected",
                f"Using local Whisper because {reason}.",
            )
        )
        return WhisperBackend(
            stt_settings.local,
            stt_settings.language,
            event_bus,
            auto_detect=getattr(stt_settings, "auto_detect_language", False),
            lossless=lossless,
            model_loader=model_loader,
            classifier=classifier,
            latency_callback=latency_callback,
        )

    if not api_key:
        raise STTSelectionError("Deepgram is unavailable: missing DEEPGRAM_API_KEY")
    if not cloud_available:
        raise STTSelectionError(
            'Deepgram is unavailable: missing stt-cloud extra. '
            'Install with python -m pip install -e ".[stt-cloud]".'
        )

    from .deepgram_backend import DeepgramBackend

    return DeepgramBackend(
        stt_settings,
        api_key,
        event_bus,
        latency_callback=latency_callback,
    )


__all__ = [
    "STTBackend",
    "STTBackendError",
    "STTSelectionError",
    "STTManager",
    "STTManagerError",
    "WhisperBackend",
    "DeepgramBackend",
    "create_stt_backend",
]


def __getattr__(name: str):
    if name == "DeepgramBackend":
        from .deepgram_backend import DeepgramBackend

        return DeepgramBackend
    raise AttributeError(name)


from .manager import STTManager, STTManagerError  # noqa: E402
