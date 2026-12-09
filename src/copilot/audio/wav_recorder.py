"""Source-independent canonical WAV recorder."""

from __future__ import annotations

import logging
import wave
from pathlib import Path

from .base import (
    AUDIO_FRAME_BYTES,
    CANONICAL_CHANNELS,
    CANONICAL_SAMPLE_RATE,
    CANONICAL_SAMPLE_WIDTH,
)


class RecorderError(Exception):
    """An actionable WAV recording error."""


class WavRecorder:
    """Consume an AudioSource and write complete canonical WAV frames."""

    def __init__(self, path: str | Path, *, overwrite: bool = False) -> None:
        self.path = Path(path)
        self.overwrite = overwrite
        self.frame_count = 0
        self._wav: wave.Wave_write | None = None
        self._logger = logging.getLogger("copilot.wav_recorder")

    def __enter__(self) -> "WavRecorder":
        if self.path.exists() and not self.overwrite:
            raise RecorderError(
                f"Output file already exists: {self.path}. "
                "Pass overwrite=True or use --overwrite."
            )
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            wav_file = wave.open(str(self.path), "wb")
            wav_file.setnchannels(CANONICAL_CHANNELS)
            wav_file.setsampwidth(CANONICAL_SAMPLE_WIDTH)
            wav_file.setframerate(CANONICAL_SAMPLE_RATE)
        except (OSError, wave.Error) as exc:
            raise RecorderError(
                f"Could not open recording output {self.path}: {exc}"
            ) from exc
        self._wav = wav_file
        self._logger.info("WAV recording opened: %s", self.path)
        return self

    def write_frame(self, frame: bytes) -> None:
        if self._wav is None:
            raise RecorderError("Recorder is not open")
        if len(frame) != AUDIO_FRAME_BYTES:
            raise RecorderError(
                f"Expected {AUDIO_FRAME_BYTES} PCM bytes per frame, "
                f"got {len(frame)}"
            )
        self._wav.writeframesraw(frame)
        self.frame_count += 1

    async def consume(self, source) -> int:
        if self._wav is None:
            raise RecorderError("Recorder is not open")
        async for frame in source.frames():
            self.write_frame(frame)
        return self.frame_count

    @property
    def duration_seconds(self) -> float:
        return self.frame_count * 20 / 1000.0

    def close(self) -> None:
        if self._wav is not None:
            wav_file = self._wav
            self._wav = None
            try:
                wav_file.close()
            except (OSError, wave.Error) as exc:
                raise RecorderError(
                    f"Could not finalize WAV output {self.path}: {exc}"
                ) from exc
            self._logger.info(
                "WAV recording finalized: %s; %.3f seconds; %d frames",
                self.path,
                self.duration_seconds,
                self.frame_count,
            )

    def __exit__(self, exc_type, exc, traceback) -> bool:
        try:
            self.close()
        except RecorderError:
            if exc is None:
                raise
        return False
