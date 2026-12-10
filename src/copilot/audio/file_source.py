"""WAV-backed AudioSource implementation."""

import asyncio
import wave
from enum import Enum, auto
from pathlib import Path
from typing import AsyncIterator

from .base import (
    AUDIO_FRAME_BYTES,
    AUDIO_FRAME_DURATION_MS,
    CANONICAL_CHANNELS,
    CANONICAL_SAMPLE_RATE,
    CANONICAL_SAMPLE_WIDTH,
)
from .resample import ConversionError, StreamingPCMConverter


class WavSourceError(Exception):
    """An actionable WAV source or lifecycle error."""


class _Lifecycle(Enum):
    CREATED = auto()
    RUNNING = auto()
    ENDED = auto()
    STOPPED = auto()


async def _pace_realtime_frame(loop, started_at: float, frame_number: int) -> None:
    deadline = started_at + frame_number * AUDIO_FRAME_DURATION_MS / 1000.0
    await asyncio.sleep(max(0.0, deadline - loop.time()))


class WavFileSource:
    """Read canonical uncompressed PCM WAV files as audio frames.

    Each lifecycle cycle may be consumed by one active async iterator. Increment
    supported uncompressed PCM WAV input is downmixed and resampled to canonical
    format. Trailing partial frames are discarded. Calling ``stop()`` or
    cancelling frame iteration closes the file promptly.
    """

    sample_rate = CANONICAL_SAMPLE_RATE

    def __init__(
        self,
        path: str | Path,
        *,
        real_time: bool = False,
    ) -> None:
        self.path = Path(path)
        self.real_time = real_time
        self._lifecycle = _Lifecycle.CREATED
        self._wave: wave.Wave_read | None = None
        self._frame_consuming = False

    def start(self) -> None:
        if self._lifecycle == _Lifecycle.RUNNING:
            raise WavSourceError("WAV source is already running")

        self._close()
        if not self.path.is_file():
            raise WavSourceError(f"WAV file not found: {self.path}")

        try:
            wav_file = wave.open(str(self.path), "rb")
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            sample_rate = wav_file.getframerate()
            compression = wav_file.getcomptype()
            frame_count = wav_file.getnframes()
        except (wave.Error, EOFError, OSError) as exc:
            raise WavSourceError(f"Invalid WAV file {self.path}: {exc}") from exc

        if compression != "NONE":
            wav_file.close()
            raise WavSourceError(
                f"Unsupported WAV compression {compression!r}; expected uncompressed PCM"
            )
        if frame_count <= 0:
            wav_file.close()
            raise WavSourceError(f"WAV file is empty: {self.path}")
        if channels < 1 or channels > 32:
            wav_file.close()
            raise WavSourceError(
                f"Unsupported WAV channel count {channels}; expected 1 to 32"
            )
        if sample_width not in (1, 2, 3, 4):
            wav_file.close()
            raise WavSourceError(
                f"Unsupported WAV sample width {sample_width * 8} bits; "
                "expected 8, 16, 24 or 32-bit PCM"
            )
        if sample_rate <= 0:
            wav_file.close()
            raise WavSourceError("Invalid WAV sample rate")

        try:
            converter = StreamingPCMConverter(
                sample_rate,
                channels,
                sample_width,
                CANONICAL_SAMPLE_RATE,
            )
        except ConversionError as exc:
            wav_file.close()
            raise WavSourceError(str(exc)) from exc

        self._wave = wav_file
        self._converter = converter
        self._lifecycle = _Lifecycle.RUNNING
        self._frame_consuming = False

    def stop(self) -> None:
        if self._lifecycle in (_Lifecycle.STOPPED, _Lifecycle.ENDED):
            self._close()
            return
        self._lifecycle = _Lifecycle.STOPPED
        self._close()

    def _close(self) -> None:
        if self._wave is not None:
            try:
                self._wave.close()
            finally:
                self._wave = None

    async def frames(self) -> AsyncIterator[bytes]:
        if self._lifecycle != _Lifecycle.RUNNING:
            raise WavSourceError("WAV source is not running; call start() first")
        if self._frame_consuming:
            raise WavSourceError("WAV source already has an active frame consumer")

        self._frame_consuming = True
        loop = asyncio.get_running_loop()
        started_at = loop.time()
        yielded_frames = 0

        async def yield_control() -> None:
            nonlocal yielded_frames
            yielded_frames += 1
            if self.real_time:
                await _pace_realtime_frame(loop, started_at, yielded_frames)
            elif yielded_frames % 50 == 0:
                await asyncio.sleep(0)

        try:
            while self._lifecycle == _Lifecycle.RUNNING:
                wav_file = self._wave
                if wav_file is None:
                    break

                pcm = wav_file.readframes(4096)
                if not pcm:
                    break

                try:
                    frames = self._converter.canonical_frames(pcm)
                except ConversionError as exc:
                    raise WavSourceError(str(exc)) from exc

                for frame in frames:
                    if self._lifecycle != _Lifecycle.RUNNING:
                        break
                    yield frame
                    await yield_control()

            if self._lifecycle == _Lifecycle.RUNNING:
                for frame in self._converter.canonical_flush():
                    yield frame
                    await yield_control()
        finally:
            self._frame_consuming = False
            if self._lifecycle == _Lifecycle.RUNNING:
                self._lifecycle = _Lifecycle.ENDED
            self._close()
