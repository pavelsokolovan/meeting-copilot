"""Benchmark locally available faster-whisper models on fixed VAD utterances."""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from copilot.audio.file_source import WavFileSource, WavSourceError  # noqa: E402
from copilot.config import AppConfig, ConfigError, load_config  # noqa: E402
from copilot.vad import Utterance, VADSegmenter, WebRtcSpeechClassifier  # noqa: E402
from copilot.stt.whisper_backend import _transcribe_sync  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark local Whisper models.")
    parser.add_argument("--wav", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--models", default="base,small,medium,large-v3-turbo")
    parser.add_argument("--language", choices=("pl", "en", "ru", "uk"))
    parser.add_argument("--threads", default="2,4")
    return parser.parse_args()


def percentile(values: list[float], percentile_value: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(percentile_value * len(ordered)) - 1)]


async def segment_wav(path: Path, config: AppConfig) -> list[Utterance]:
    source = WavFileSource(path)
    segmenter = VADSegmenter(
        WebRtcSpeechClassifier(),
        vad_silence_ms=config.stt.local.vad_silence_ms,
        max_utterance_s=config.stt.local.max_utterance_s,
    )
    utterances: list[Utterance] = []
    source.start()
    try:
        async for frame in source.frames():
            utterances.extend(segmenter.process(frame))
        utterances.extend(segmenter.flush())
    finally:
        source.stop()
    return utterances


def main() -> int:
    args = parse_args()
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    if not args.wav.is_file():
        print(f"WAV file not found: {args.wav}", file=sys.stderr)
        return 2

    try:
        models = [value.strip() for value in args.models.split(",") if value.strip()]
        threads = [int(value.strip()) for value in args.threads.split(",")]
        if not models or not threads or any(value <= 0 for value in threads):
            raise ValueError
    except ValueError:
        print("--models and --threads must be comma-separated valid values", file=sys.stderr)
        return 2

    try:
        utterances = asyncio.run(segment_wav(args.wav, config))
    except (OSError, ValueError, RuntimeError, WavSourceError) as exc:
        print(f"Could not segment benchmark WAV: {exc}", file=sys.stderr)
        return 2
    if not utterances:
        print("No speech utterances found by the production VAD.", file=sys.stderr)
        return 2

    try:
        from faster_whisper import WhisperModel
    except ImportError:
        print(
            'faster-whisper is unavailable. Install it with '
            'python -m pip install -e ".[stt-local]".',
            file=sys.stderr,
        )
        return 2

    language = args.language or config.stt.language
    logical_cores = os.cpu_count() or 1
    audio_duration = sum(len(item.pcm16) / 32_000 for item in utterances)
    print(
        f"Utterances: {len(utterances)} | speech: {audio_duration:.2f}s | "
        f"logical cores: {logical_cores}"
    )
    for model_name in models:
        for cpu_threads in threads:
            load_started = time.perf_counter()
            try:
                model = WhisperModel(
                    model_name,
                    device="cpu",
                    compute_type=config.stt.local.compute_type,
                    cpu_threads=cpu_threads,
                    local_files_only=True,
                )
            except Exception as exc:
                print(
                    f"SKIPPED model={model_name} threads={cpu_threads}: "
                    f"{type(exc).__name__}: {exc}"
                )
                continue
            load_time = time.perf_counter() - load_started

            durations: list[float] = []
            total_inference = 0.0
            for utterance in utterances:
                started = time.perf_counter()
                _transcribe_sync(model, utterance, language)
                elapsed = time.perf_counter() - started
                durations.append(elapsed)
                total_inference += elapsed

            print(
                f"model={model_name} threads={cpu_threads} "
                f"load={load_time:.2f}s "
                f"p50={percentile(durations, 0.50):.2f}s/utterance "
                f"p95={percentile(durations, 0.95):.2f}s/utterance "
                f"total_RTF={total_inference / audio_duration:.3f}"
            )
            del model
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
