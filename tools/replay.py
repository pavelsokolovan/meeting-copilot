"""Replay a canonical WAV file through the M1 AudioSource contract."""

from __future__ import annotations

import argparse
import asyncio
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from copilot.audio.base import (  # noqa: E402
    AUDIO_FRAME_BYTES,
    AUDIO_FRAME_DURATION_MS,
)
from copilot.audio.file_source import WavFileSource, WavSourceError  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Replay canonical WAV frames without playing through speakers."
    )
    parser.add_argument("wav_path", type=Path)
    parser.add_argument(
        "--fast",
        action="store_true",
        help="Yield frames as quickly as possible instead of pacing at real time.",
    )
    return parser.parse_args()


def wav_metadata(path: Path) -> tuple[int, int, float]:
    with wave.open(str(path), "rb") as wav_file:
        frame_count = wav_file.getnframes()
        sample_rate = wav_file.getframerate()
        duration = frame_count / sample_rate if sample_rate else 0.0
        return frame_count, sample_rate, duration


async def replay(path: Path, *, fast: bool) -> int:
    source = WavFileSource(path, real_time=not fast)
    try:
        source.start()
        frame_count, sample_rate, duration = wav_metadata(path)
        print(
            f"WAV: {path} | {sample_rate} Hz | 1 channel | "
            f"16-bit PCM | {duration:.3f}s"
        )
        print(
            f"Replay mode: {'fast' if fast else 'real-time'} "
            f"(frame {AUDIO_FRAME_DURATION_MS} ms / "
            f"{AUDIO_FRAME_BYTES} bytes)"
        )

        yielded = 0
        async for frame in source.frames():
            yielded += 1
            if frame_count:
                progress = min(
                    1.0,
                    yielded * AUDIO_FRAME_BYTES / (frame_count * 2),
                )
            else:
                progress = 0.0
            print(
                f"\rFrames: {yielded} | progress: {progress * 100:.1f}%",
                end="",
                flush=True,
            )
        print()
        print(f"Replay complete: {yielded} canonical frames.")
        return 0
    except WavSourceError as exc:
        print(f"Replay error: {exc}", file=sys.stderr)
        return 2
    except asyncio.CancelledError:
        raise
    finally:
        source.stop()


def main() -> int:
    args = parse_args()
    try:
        return asyncio.run(replay(args.wav_path, fast=args.fast))
    except KeyboardInterrupt:
        print("\nReplay stopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
