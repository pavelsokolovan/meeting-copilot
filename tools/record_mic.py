"""Record the selected Windows microphone to a canonical WAV file."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from copilot.audio.devices import (  # noqa: E402
    DeviceError,
    enumerate_input_devices,
    resolve_input_device,
)
from copilot.audio.mic import MicRecorder  # noqa: E402
from copilot.audio.wav_recorder import RecorderError, WavRecorder  # noqa: E402
from copilot.config import ConfigError, load_config  # noqa: E402
from copilot.logging_utils import setup_logging  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Capture a Windows microphone for a fixed duration."
    )
    parser.add_argument("--seconds", type=float, default=5.0)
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
        devices = enumerate_input_devices()
        device = resolve_input_device(devices, config.audio.input_device)
    except (ConfigError, DeviceError) as exc:
        print(f"{type(exc).__name__.replace('Error', '')} error: {exc}", file=sys.stderr)
        return 2

    if config.audio.sample_rate != 16_000:
        print(
            "Configuration error: audio.sample_rate must be 16000 for M12",
            file=sys.stderr,
        )
        return 2

    print(
        f"Selected microphone: [{device.index}] {device.name} "
        f"(host: {device.host_api}, {device.sample_rate:g} Hz)"
    )
    print(f"Target duration: {args.seconds:.2f}s")
    print(f"Output: {args.output}")
    try:
        pcm16 = await MicRecorder(device).record(
            asyncio.Event(),
            args.seconds,
            tail_s=0,
        )
        with WavRecorder(args.output, overwrite=args.overwrite) as recorder:
            for offset in range(0, len(pcm16), 640):
                recorder.write_frame(pcm16[offset : offset + 640])
        print(
            f"Recording complete: {args.output}; "
            f"{recorder.duration_seconds:.3f}s; 16 kHz, mono, 16-bit PCM"
        )
        return 0
    except (RecorderError, RuntimeError) as exc:
        print(f"Recording error: {exc}", file=sys.stderr)
        return 2


def main() -> int:
    args = parse_args()
    try:
        return asyncio.run(record(args))
    except KeyboardInterrupt:
        print("\nRecording stopped by user.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
