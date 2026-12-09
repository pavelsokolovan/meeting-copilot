"""Record selected WASAPI loopback output to a canonical WAV file."""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from copilot.config import ConfigError, load_config  # noqa: E402
from copilot.logging_utils import setup_logging  # noqa: E402
from copilot.audio.devices import (  # noqa: E402
    DeviceError,
    enumerate_devices,
    resolve_loopback_device,
)
from copilot.audio.loopback import LoopbackError, LoopbackAudioSource  # noqa: E402
from copilot.audio.wav_recorder import RecorderError, WavRecorder  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Capture Windows system output for a fixed duration."
    )
    parser.add_argument("--seconds", type=float, default=15.0)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--overwrite", action="store_true")
    return parser.parse_args()


async def record(args: argparse.Namespace) -> int:
    if args.seconds <= 0:
        print("Recording error: --seconds must be greater than zero", file=sys.stderr)
        return 2

    setup_logging()
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if config.audio.sample_rate != 16_000:
        print(
            "Configuration error: audio.sample_rate must be 16000 for M1",
            file=sys.stderr,
        )
        return 2

    try:
        devices = enumerate_devices()
        device = resolve_loopback_device(devices, config.audio.output_device)
    except DeviceError as exc:
        print(f"Device error: {exc}", file=sys.stderr)
        return 2

    print(
        "Consent reminder: capturing meeting output may require participant "
        "consent and must follow local law and organizational policy."
    )
    print(
        f"Selected device: [{device.index}] {device.name} "
        f"(host: {device.host_api}, {device.sample_rate:g} Hz)"
    )
    print(f"Target duration: {args.seconds:.2f}s")
    print(f"Output: {args.output}")

    source = LoopbackAudioSource(device)
    try:
        source.start()
        with WavRecorder(args.output, overwrite=args.overwrite) as recorder:
            deadline = time.monotonic() + args.seconds
            async for frame in source.frames():
                recorder.write_frame(frame)
                elapsed = max(0.0, args.seconds - (deadline - time.monotonic()))
                print(
                    f"\rElapsed: {elapsed:.1f}s / {args.seconds:.1f}s "
                    f"| captured: {recorder.duration_seconds:.3f}s",
                    end="",
                    flush=True,
                )
                if time.monotonic() >= deadline:
                    break

            print()
            print(
                f"Recording complete: {args.output}; "
                f"{recorder.duration_seconds:.3f}s; "
                "16 kHz, mono, 16-bit PCM"
            )
            if source.dropped_blocks:
                print(
                    f"Dropped callback blocks: {source.dropped_blocks}",
                    file=sys.stderr,
                )
            return 0
    except (LoopbackError, RecorderError) as exc:
        print(f"Recording error: {exc}", file=sys.stderr)
        return 2
    except asyncio.CancelledError:
        raise
    finally:
        source.stop()


def main() -> int:
    args = parse_args()
    try:
        return asyncio.run(record(args))
    except KeyboardInterrupt:
        print("\nRecording stopped by user.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
