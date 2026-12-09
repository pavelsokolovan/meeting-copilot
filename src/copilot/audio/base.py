"""Canonical audio constants and source lifecycle contract."""

from typing import AsyncIterator, Protocol


CANONICAL_SAMPLE_RATE = 16_000
CANONICAL_CHANNELS = 1
CANONICAL_SAMPLE_WIDTH = 2
AUDIO_FRAME_DURATION_MS = 20
AUDIO_FRAME_SAMPLES = CANONICAL_SAMPLE_RATE * AUDIO_FRAME_DURATION_MS // 1000
AUDIO_FRAME_BYTES = (
    AUDIO_FRAME_SAMPLES * CANONICAL_CHANNELS * CANONICAL_SAMPLE_WIDTH
)


class AudioSource(Protocol):
    """Asynchronous, one-consumer-at-a-time audio source contract."""

    sample_rate: int

    def start(self) -> None:
        """Begin or restart a source lifecycle cycle."""

    def stop(self) -> None:
        """Request prompt termination and release native resources."""

    def frames(self) -> AsyncIterator[bytes]:
        """Yield canonical 640-byte PCM16 frames from the current cycle."""
