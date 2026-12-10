"""Explicitly download a local faster-whisper model."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from copilot.config import ConfigError, load_config  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download a faster-whisper model for offline use."
    )
    parser.add_argument("--model")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    model_name = args.model or config.stt.local.model
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print(
            'faster-whisper is unavailable. Install it with '
            'python -m pip install -e ".[stt-local]".',
            file=sys.stderr,
        )
        return 2

    try:
        WhisperModel(
            model_name,
            device="cpu",
            compute_type=config.stt.local.compute_type,
            cpu_threads=config.stt.local.cpu_threads,
            local_files_only=False,
        )
    except Exception as exc:
        print(f"Could not download/load Whisper model {model_name!r}: {exc}", file=sys.stderr)
        return 2

    print(f"Model {model_name!r} is downloaded and ready for offline use.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
