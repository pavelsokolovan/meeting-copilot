"""Transcribe a WAV file or live WASAPI loopback audio to the console."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
from ctypes import wintypes
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from copilot.audio.devices import (  # noqa: E402
    DeviceError,
    enumerate_devices,
    resolve_loopback_device,
)
from copilot.audio.file_source import WavFileSource, WavSourceError  # noqa: E402
from copilot.audio.loopback import LoopbackAudioSource, LoopbackError  # noqa: E402
from copilot.config import ConfigError, load_config  # noqa: E402
from copilot.event_bus import EventBus  # noqa: E402
from copilot.events import (  # noqa: E402
    ErrorEvent,
    StatusChanged,
    TranscriptFinal,
    TranscriptPartial,
)
from copilot.logging_utils import setup_logging  # noqa: E402
from copilot.stt import STTBackendError, STTManager, STTSelectionError  # noqa: E402
from copilot.stt.pump import pump_audio  # noqa: E402
from copilot.vad import VADUnavailableError  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Transcribe a WAV file or live system output locally."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--wav", type=Path)
    source.add_argument("--live", action="store_true")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--model")
    parser.add_argument("--backend", choices=("local", "deepgram", "auto"))
    parser.add_argument("--language", choices=("pl", "en", "ru", "uk"))
    parser.add_argument("--no-partials", action="store_true")
    parser.add_argument(
        "--realtime",
        action="store_true",
        help="Pace WAV input as if it were a live call (WAV input only).",
    )
    return parser.parse_args()


def lower_process_priority() -> None:
    if os.name != "nt":
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetPriorityClass.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    kernel32.SetPriorityClass.restype = wintypes.BOOL
    process = kernel32.GetCurrentProcess()
    if not kernel32.SetPriorityClass(process, 0x00004000):
        error = ctypes.get_last_error()
        if error:
            raise ctypes.WinError(error)
        raise OSError("SetPriorityClass failed without a Windows error code")


async def transcribe(
    args: argparse.Namespace,
    event_bus: EventBus | None = None,
) -> int:
    setup_logging()
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    if args.realtime and args.wav is None:
        print("Argument error: --realtime can only be used with --wav", file=sys.stderr)
        return 2
    if args.wav is not None and not args.wav.is_file():
        print(f"WAV file not found: {args.wav}", file=sys.stderr)
        return 2
    resolved_selection = args.backend or config.stt.backend
    if args.model and resolved_selection in {"deepgram", "auto"}:
        print("Argument error: --model applies only to local STT", file=sys.stderr)
        return 2
    if config.audio.sample_rate != 16_000:
        print(
            "Configuration error: audio.sample_rate must be 16000 for M3",
            file=sys.stderr,
        )
        return 2

    local_settings = config.stt.local
    if args.model:
        local_settings = local_settings.model_copy(update={"model": args.model})
    stt_settings = config.stt.model_copy(
        update={
            "backend": args.backend or config.stt.backend,
            "language": args.language or config.stt.language,
            "local": local_settings,
        }
    )
    bus = event_bus if event_bus is not None else EventBus()
    last_latency: float | None = None

    def report_latency(seconds: float) -> None:
        nonlocal last_latency
        last_latency = seconds

    def print_final(event: TranscriptFinal) -> None:
        nonlocal last_latency, last_partial_text
        last_partial_text = None
        latency = (
            f"{last_latency:.2f}s"
            if last_latency is not None
            else "unavailable"
        )
        print(
            f"[{event.t_start:.2f}–{event.t_end:.2f}] "
            f"({event.lang}, latency {latency}) {event.text}",
            flush=True,
        )
        last_latency = None

    def print_error(event: ErrorEvent) -> None:
        if event.component == "stt" and event.recoverable:
            print(f"STT error: {event.message}", file=sys.stderr, flush=True)

    last_partial_text: str | None = None

    def print_partial(event: TranscriptPartial) -> None:
        nonlocal last_partial_text
        if args.no_partials or event.text == last_partial_text:
            return
        last_partial_text = event.text
        print(f"~ ({event.lang}) {event.text}", flush=True)

    bus.subscribe(TranscriptFinal, print_final)
    bus.subscribe(TranscriptPartial, print_partial)
    bus.subscribe(ErrorEvent, print_error)
    bus.subscribe(
        StatusChanged,
        lambda event: print(
            f"STT {event.state}: {event.detail}",
            flush=True,
        )
        if event.component == "stt"
        and event.state in {"selected", "switching", "ready", "failed"}
        else None,
    )
    lossless = args.wav is not None
    manager = STTManager(
        stt_settings,
        bus,
        lossless=lossless,
        config_path=args.config,
        latency_callback=report_latency,
    )
    try:
        device = None
        if args.wav is None:
            lower_process_priority()
            devices = enumerate_devices()
            device = resolve_loopback_device(
                devices,
                config.audio.output_device,
            )
            print(
                "Consent reminder: capturing meeting output may require participant "
                "consent and must follow local law and organizational policy."
            )
            print(f"Selected device: [{device.index}] {device.name}")
        await manager.start(stt_settings.language)
        print(f"Active backend: {manager.active_backend}", flush=True)
        if manager.active_backend == "deepgram":
            print("Audio is sent to Deepgram (cloud).", flush=True)
        if args.wav is not None:
            realtime = args.realtime or manager.active_backend == "deepgram"
            if realtime and not args.realtime:
                print("WAV input is paced in real time for Deepgram.", flush=True)
            source = WavFileSource(args.wav, real_time=realtime)
        else:
            assert device is not None
            source = LoopbackAudioSource(device)
        await pump_audio(
            source,
            manager,
            stt_settings.language,
            lossless=lossless,
            backend_started=True,
        )
        terminal_error = manager.terminal_error
        if terminal_error is not None:
            print(f"Transcription error: {terminal_error}", file=sys.stderr)
            return 2
    except (
        DeviceError,
        LoopbackError,
        STTBackendError,
        STTSelectionError,
        VADUnavailableError,
        WavSourceError,
    ) as exc:
        await manager.abort()
        print(f"Transcription error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        await manager.abort()
        print(f"Transcription error: {exc}", file=sys.stderr)
        return 2
    except BaseException:
        await manager.abort()
        raise

    logging.getLogger("copilot.stt").info("Transcription completed")
    return 0


def main() -> int:
    args = parse_args()
    try:
        return asyncio.run(transcribe(args))
    except KeyboardInterrupt:
        print("\nTranscription stopped by user.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
