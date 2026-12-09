"""Shared PCM conversion, resampling and canonical frame assembly."""

from __future__ import annotations

import numpy as np

from .base import (
    AUDIO_FRAME_SAMPLES,
    CANONICAL_SAMPLE_RATE,
)


class ConversionError(Exception):
    """An actionable unsupported-format or conversion error."""


def _decode_pcm(
    data: bytes,
    channels: int,
    sample_width: int,
    pcm_format: str = "signed",
) -> np.ndarray:
    if not data:
        return np.empty((0, channels), dtype=np.float32)
    if channels < 1:
        raise ConversionError("PCM channel count must be at least one")
    if sample_width not in (1, 2, 3, 4):
        raise ConversionError(
            f"Unsupported PCM sample width: {sample_width * 8} bits"
        )

    frame_bytes = channels * sample_width
    usable = len(data) - (len(data) % frame_bytes)
    if usable == 0:
        return np.empty((0, channels), dtype=np.float32)
    data = data[:usable]

    if sample_width == 1:
        raw = np.frombuffer(data, dtype=np.uint8).reshape(-1, channels)
        return ((raw.astype(np.float32) - 128.0) / 128.0)

    if sample_width == 2:
        raw = np.frombuffer(data, dtype="<i2").reshape(-1, channels)
        return raw.astype(np.float32) / 32768.0

    if sample_width == 3:
        raw = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3 * channels)
        if raw.shape[0] == 0:
            return np.empty((0, channels), dtype=np.float32)
        sign_mask = 1 << 23
        values = (
            raw[:, 0::3].astype(np.int32)
            | (raw[:, 1::3].astype(np.int32) << 8)
            | (raw[:, 2::3].astype(np.int32) << 16)
        )
        values = (values ^ sign_mask) - sign_mask
        return values.astype(np.float32).reshape(-1, channels) / 8388608.0

    if pcm_format == "float32":
        raw = np.frombuffer(data, dtype="<f4").reshape(-1, channels)
        return np.clip(raw, -1.0, 1.0).astype(np.float32)

    raw = np.frombuffer(data, dtype="<i4").reshape(-1, channels)
    return raw.astype(np.float32) / 2147483648.0


def pcm16_bytes(samples: np.ndarray) -> bytes:
    mono = np.asarray(samples, dtype=np.float64).reshape(-1)
    clipped = np.clip(mono, -1.0, 1.0)
    scaled = np.where(clipped < 0.0, clipped * 32768.0, clipped * 32767.0)
    pcm = np.rint(scaled)
    pcm = np.clip(pcm, -32768.0, 32767.0)
    return pcm.astype("<i2").tobytes()


class StreamingPCMConverter:
    """Downmix and resample arbitrary supported PCM chunks statefully."""

    def __init__(
        self,
        input_sample_rate: int,
        channels: int,
        sample_width: int,
        output_sample_rate: int = CANONICAL_SAMPLE_RATE,
        *,
        pcm_format: str = "signed",
    ) -> None:
        if input_sample_rate <= 0:
            raise ConversionError("Input sample rate must be greater than zero")
        if channels < 1:
            raise ConversionError("Channel count must be at least one")
        if sample_width not in (1, 2, 3, 4):
            raise ConversionError(
                f"Unsupported PCM sample width: {sample_width * 8} bits"
            )
        if output_sample_rate <= 0:
            raise ConversionError("Output sample rate must be greater than zero")

        self.input_sample_rate = input_sample_rate
        self.channels = channels
        self.sample_width = sample_width
        self.output_sample_rate = output_sample_rate
        self.pcm_format = pcm_format
        self._pending = np.empty(0, dtype=np.float32)
        self._pending_bytes = b""
        self._resampler = None

        if input_sample_rate != output_sample_rate:
            try:
                import soxr

                self._resampler = soxr.ResampleStream(
                    input_sample_rate,
                    output_sample_rate,
                    1,
                    dtype="float32",
                    quality="HQ",
                )
            except (ImportError, RuntimeError) as exc:
                raise ConversionError(
                    "soxr is required for live PCM resampling. "
                    'Install the project with python -m pip install -e ".[audio]"'
                ) from exc

    def process(self, data: bytes) -> np.ndarray:
        combined = self._pending_bytes + data
        frame_bytes = self.channels * self.sample_width
        usable = len(combined) - (len(combined) % frame_bytes)
        self._pending_bytes = combined[usable:]
        samples = _decode_pcm(
            combined[:usable],
            self.channels,
            self.sample_width,
            self.pcm_format,
        )
        if samples.shape[0] == 0:
            return np.empty(0, dtype=np.float32)

        mono = np.mean(samples, axis=1, dtype=np.float32)
        mono = np.clip(mono, -1.0, 1.0)

        if self._resampler is None:
            return mono.astype(np.float32)
        return np.asarray(
            self._resampler.resample_chunk(mono, last=False),
            dtype=np.float32,
        )

    def flush(self) -> np.ndarray:
        if self._resampler is None:
            return np.empty(0, dtype=np.float32)
        try:
            return np.asarray(
                self._resampler.resample_chunk(
                    np.empty(0, dtype=np.float32),
                    last=True,
                ),
                dtype=np.float32,
            )
        except RuntimeError as exc:
            raise ConversionError(f"Failed to flush audio resampler: {exc}") from exc

    def canonical_frames(self, data: bytes) -> list[bytes]:
        return self._append(self.process(data))

    def canonical_flush(self) -> list[bytes]:
        return self._append(self.flush())

    def _append(self, samples: np.ndarray) -> list[bytes]:
        if samples.size:
            self._pending = np.concatenate((self._pending, samples))

        frames: list[bytes] = []
        complete = (
            len(self._pending) // AUDIO_FRAME_SAMPLES
        ) * AUDIO_FRAME_SAMPLES
        for offset in range(0, complete, AUDIO_FRAME_SAMPLES):
            frames.append(pcm16_bytes(self._pending[offset : offset + AUDIO_FRAME_SAMPLES]))
        if complete:
            self._pending = self._pending[complete:].copy()
        return frames
