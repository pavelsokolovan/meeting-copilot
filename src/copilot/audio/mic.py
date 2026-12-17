"""One-shot microphone recording using the canonical PCM16 audio format."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import AsyncIterator

from .devices import LoopbackDevice
from .loopback import LoopbackAudioSource


class MicRecorder:
    """Record a held microphone press plus a short release tail."""

    def __init__(
        self,
        device: LoopbackDevice,
        *,
        source_factory: Callable[[LoopbackDevice], LoopbackAudioSource] | None = None,
    ) -> None:
        self.device = device
        self._source_factory = source_factory or LoopbackAudioSource

    async def record(
        self,
        release: asyncio.Event,
        max_s: float,
        tail_s: float,
    ) -> bytes:
        if max_s <= 0:
            raise ValueError("max_s must be greater than zero")
        if tail_s < 0:
            raise ValueError("tail_s must be non-negative")

        source = self._source_factory(self.device)
        frames: list[bytes] = []
        frame_iterator: AsyncIterator[bytes] | None = None
        next_frame: asyncio.Task[bytes] | None = None
        release_wait: asyncio.Task[None] | None = None
        max_wait: asyncio.Task[None] | None = None
        tail_wait: asyncio.Task[None] | None = None
        try:
            await asyncio.to_thread(source.start)
            frame_iterator = source.frames()
            next_frame = asyncio.create_task(anext(frame_iterator))
            release_wait = asyncio.create_task(release.wait())
            max_wait = asyncio.create_task(asyncio.sleep(max_s))

            while True:
                done, _ = await asyncio.wait(
                    {next_frame, release_wait, max_wait}
                    if tail_wait is None
                    else {next_frame, tail_wait},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if next_frame in done:
                    try:
                        frames.append(next_frame.result())
                    except StopAsyncIteration:
                        break
                    next_frame = asyncio.create_task(anext(frame_iterator))

                if tail_wait is not None and tail_wait in done:
                    break
                if tail_wait is None and (
                    release_wait in done or max_wait in done
                ):
                    tail_wait = asyncio.create_task(asyncio.sleep(tail_s))
                    release_wait.cancel()
                    max_wait.cancel()
            return b"".join(frames)
        finally:
            for task in (next_frame, release_wait, max_wait, tail_wait):
                if task is not None and not task.done():
                    task.cancel()
            tasks = [
                task
                for task in (next_frame, release_wait, max_wait, tail_wait)
                if task is not None
            ]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if frame_iterator is not None:
                await frame_iterator.aclose()
            await asyncio.to_thread(source.stop)
