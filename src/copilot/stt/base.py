"""Speech-to-text provider contract."""

from typing import Protocol


class STTBackend(Protocol):
    name: str

    async def start(self, language: str) -> None: ...

    async def push(self, pcm16: bytes) -> None: ...

    async def transcribe_clip(
        self, pcm16: bytes, language: str | None = None
    ) -> tuple[str, str]: ...

    async def stop(self) -> None: ...


class STTBackendError(RuntimeError):
    """An actionable STT backend setup or lifecycle error."""
