"""List Windows WASAPI loopback devices."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from copilot.audio.devices import (  # noqa: E402
    DeviceError,
    enumerate_devices,
)


def main() -> int:
    try:
        devices = enumerate_devices()
    except DeviceError as exc:
        print(f"Device enumeration error: {exc}", file=sys.stderr)
        return 2

    print("WASAPI loopback devices:")
    for device in devices:
        marker = " (default)" if device.is_default else ""
        print(
            f"- [{device.index}] {device.name}{marker}\n"
            f"  Host API: {device.host_api}; "
            f"input channels: {device.input_channels}; "
            f"native rate: {device.sample_rate:g} Hz"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
