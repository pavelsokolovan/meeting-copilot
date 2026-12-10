"""Pump canonical AudioSource frames into an STT backend."""

from __future__ import annotations

import asyncio

from ..audio.base import AudioSource
from .base import STTBackend


async def pump_audio(
    source: AudioSource,
    backend: STTBackend,
    language: str,
    *,
    lossless: bool = False,
    backend_started: bool = False,
) -> None:
    """Run one source/backend lifecycle, cleaning up on EOF or cancellation."""
    if not backend_started:
        await backend.start(language)
    source_started = False
    try:
        source.start()
        source_started = True
        async for frame in source.frames():
            if lossless:
                push_lossless = getattr(backend, "push_lossless", None)
                if push_lossless is not None:
                    await push_lossless(frame)
                else:
                    await backend.push(frame)
            else:
                await backend.push(frame)
    except asyncio.CancelledError:
        if source_started:
            source.stop()
        abort = getattr(backend, "abort", None)
        if abort is not None:
            await abort()
        else:
            await backend.stop()
        raise
    except BaseException:
        if source_started:
            source.stop()
        abort = getattr(backend, "abort", None)
        if abort is not None:
            await abort()
        else:
            await backend.stop()
        raise
    else:
        source.stop()
        await backend.stop()
