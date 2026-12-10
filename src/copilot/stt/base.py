"""Speech-to-text provider contract."""

from typing import Protocol


class STTBackend(Protocol):
    name: str

    async def start(self, language: str) -> None: ...

    async def push(self, pcm16: bytes) -> None: ...

    async def stop(self) -> None: ...


class STTBackendError(RuntimeError):
    """An actionable STT backend setup or lifecycle error."""
