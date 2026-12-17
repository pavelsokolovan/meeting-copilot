"""One-shot Deepgram transcription for in-memory PCM16 audio clips."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import io
import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
import wave

from ..audio.base import CANONICAL_SAMPLE_RATE
from ..config import SttSettings
from .base import STTBackendError


_SUPPORTED_LANGUAGES = frozenset({"en", "pl", "ru", "uk"})


class DeepgramClipError(STTBackendError):
    """A recoverable one-shot Deepgram request failure."""


class DeepgramClipTranscriber:
    """Submit a complete canonical audio clip to Deepgram."""

    def __init__(
        self,
        settings: SttSettings,
        api_key: str,
        *,
        language: str | None = None,
        opener: Callable[..., Any] = urlopen,
        on_sent: Callable[[], None] | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        self.settings = settings
        self.api_key = api_key
        self.language = language or settings.language
        self._opener = opener
        self._on_sent = on_sent
        self._timeout_s = timeout_s

    def url(self) -> str:
        parts = urlsplit(self.settings.deepgram_url)
        if parts.scheme != "wss":
            raise DeepgramClipError("Deepgram URL must start with wss://")
        parameters: dict[str, str | list[str] | bool] = {
            "model": self.settings.deepgram_model,
            "smart_format": "true",
            "punctuate": "true",
            "mip_opt_out": "true",
        }
        if self.settings.auto_detect_language:
            parameters["language"] = "multi"
            parameters["language_hint"] = ["en", "pl", "ru", "uk"]
        else:
            parameters["language"] = self.language
        return (
            f"https://{parts.netloc}{parts.path}?"
            f"{urlencode(parameters, doseq=True)}"
        )

    async def transcribe_clip(self, pcm16: bytes) -> tuple[str, str]:
        wav = _build_wav(pcm16)
        return await asyncio.to_thread(self._post, wav)

    def _post(self, wav: bytes) -> tuple[str, str]:
        request = Request(
            self.url(),
            data=wav,
            headers={
                "Authorization": f"Token {self.api_key}",
                "Content-Type": "audio/wav",
            },
            method="POST",
        )
        if self._on_sent is not None:
            self._on_sent()
        try:
            open_request = getattr(self._opener, "open", self._opener)
            response = open_request(request, timeout=self._timeout_s)
            if hasattr(response, "__enter__"):
                with response as opened:
                    payload = opened.read()
            else:
                payload = response.read()
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise DeepgramClipError("Could not transcribe your reply") from exc
        try:
            body = json.loads(payload)
            alternative = body["results"]["channels"][0]["alternatives"][0]
            text = str(alternative["transcript"])
        except (
            json.JSONDecodeError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
        ) as exc:
            raise DeepgramClipError(
                "Deepgram returned an invalid clip response"
            ) from exc

        actual_language = self.language
        if self.settings.auto_detect_language:
            languages = alternative.get("languages")
            if isinstance(languages, list):
                first = languages[0] if languages else None
                detected = (
                    first
                    if isinstance(first, str) and first in _SUPPORTED_LANGUAGES
                    else None
                )
                if detected is not None:
                    actual_language = detected
        return text, actual_language


async def transcribe_clip(
    pcm16: bytes,
    settings: SttSettings,
    api_key: str,
    *,
    language: str | None = None,
    opener: Callable[..., Any] = urlopen,
    timeout_s: float = 10.0,
) -> tuple[str, str]:
    """Convenience wrapper for one Deepgram clip request."""
    return await DeepgramClipTranscriber(
        settings,
        api_key,
        language=language,
        opener=opener,
        timeout_s=timeout_s,
    ).transcribe_clip(pcm16)


def _build_wav(pcm16: bytes) -> bytes:
    if len(pcm16) % 2:
        raise ValueError("PCM16 clip must contain complete 2-byte samples")
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(CANONICAL_SAMPLE_RATE)
        wav.writeframes(pcm16)
    return output.getvalue()
