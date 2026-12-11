"""Classify sentence fixtures or run question detection over a WAV file."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import heapq
import itertools
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from copilot.config import ConfigError, load_config  # noqa: E402
from copilot.detect.pipeline import TurnAggregator  # noqa: E402
from copilot.event_bus import EventBus  # noqa: E402
from copilot.events import QuestionDetected, TranscriptFinal  # noqa: E402
from copilot.llm.context import ContextTurn, ConversationContext  # noqa: E402


_TIMED_LINE = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)\s*-\s*(-?\d+(?:\.\d+)?)\s*\|(.*)$"
)


@dataclass(frozen=True, slots=True)
class _Sentence:
    start: float
    end: float
    text: str
    explicit_timing: bool


@dataclass(slots=True)
class _ScheduledCall:
    when: float
    sequence: int
    callback: Callable[[], None]
    cancelled: bool = False

    def cancel(self) -> None:
        self.cancelled = True


class _FakeTimeline:
    def __init__(self) -> None:
        self.now = 0.0
        self._sequence = itertools.count()
        self._calls: list[tuple[float, int, _ScheduledCall]] = []

    def __call__(self) -> float:
        return self.now

    def call_later(self, delay_s: float, fn: Callable[[], None]):
        sequence = next(self._sequence)
        call = _ScheduledCall(self.now + delay_s, sequence, fn)
        heapq.heappush(self._calls, (call.when, sequence, call))
        return call

    def advance(self, seconds: float) -> None:
        target = self.now + seconds
        while self._calls and self._calls[0][0] <= target:
            when, _, call = heapq.heappop(self._calls)
            self.now = when
            if not call.cancelled:
                call.callback()
        self.now = target


def _positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive number") from exc
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return number


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Detect question turns in sentence fixtures or a WAV file."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sentences", type=Path)
    source.add_argument("--wav", type=Path)
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--language", choices=("pl", "en", "ru", "uk"))
    parser.add_argument("--mode", choices=("questions", "answer_all"))
    parser.add_argument("--merge-window", type=_positive_float)
    parser.add_argument("--backend", choices=("local", "deepgram", "auto"))
    parser.add_argument("--model")
    parser.add_argument("--realtime", action="store_true")
    parser.add_argument("--show-skipped", action="store_true")
    return parser.parse_args()


def _read_sentences(path: Path) -> list[_Sentence]:
    if not path.is_file():
        raise OSError(f"Sentence file not found: {path}")
    sentences: list[_Sentence] = []
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(),
        1,
    ):
        if not raw_line.strip():
            continue
        match = _TIMED_LINE.match(raw_line)
        if match is None:
            start = float(len(sentences) * 2)
            sentences.append(_Sentence(start, start + 1.0, raw_line.strip(), False))
            continue
        start, end = float(match.group(1)), float(match.group(2))
        if (
            not math.isfinite(start)
            or not math.isfinite(end)
            or start < 0
            or end < start
        ):
            raise ValueError(f"Invalid timestamps on line {line_number}.")
        sentences.append(_Sentence(start, end, match.group(3).strip(), True))
    return sentences


def _print_turn(turn: ContextTurn, question: QuestionDetected | None) -> None:
    span = f"[{turn.t_start:.2f}–{turn.t_end:.2f}]"
    if question is None:
        return
    print(
        f"{span} ({question.lang}, {question.reason}, turn {question.turn_id}) "
        f"{question.text}"
    )


def _report_turn(
    turn: ContextTurn,
    question: QuestionDetected | None,
    show_skipped: bool,
) -> None:
    if question is not None:
        _print_turn(turn, question)
    elif show_skipped:
        print(
            f"- [{turn.t_start:.2f}–{turn.t_end:.2f}] "
            f"({turn.speaker}) {turn.text}"
        )


async def _run_sentences(
    sentences: list[_Sentence],
    language: str,
    mode: str,
    merge_window_s: float,
    context_turns: int,
    show_skipped: bool,
) -> int:
    timeline = _FakeTimeline()
    bus = EventBus()
    context = ConversationContext(max_turns=context_turns)
    aggregator = TurnAggregator(
        bus,
        language=language,
        mode=mode,
        merge_window_s=merge_window_s,
        context=context,
        clock=timeline,
        scheduler=timeline,
        on_turn=lambda turn, question: _report_turn(
            turn,
            question,
            show_skipped,
        ),
    )
    aggregator.start()
    previous: _Sentence | None = None
    try:
        for sentence in sentences:
            if previous is not None:
                if not previous.explicit_timing and not sentence.explicit_timing:
                    gap = 2.0
                else:
                    gap = max(0.0, sentence.start - previous.end)
                timeline.advance(gap)
            bus.publish(
                TranscriptFinal(
                    sentence.text,
                    language,
                    sentence.start,
                    sentence.end,
                )
            )
            previous = sentence
    finally:
        aggregator.close()
    return 0


async def _run_wav(
    wav: Path,
    args: argparse.Namespace,
    language: str,
    mode: str,
    merge_window_s: float,
    context_turns: int,
) -> int:
    if not wav.is_file():
        print(f"WAV file not found: {wav}", file=sys.stderr)
        return 2
    from argparse import Namespace

    from transcribe import transcribe

    bus = EventBus()
    context = ConversationContext(max_turns=context_turns)
    aggregator = TurnAggregator(
        bus,
        language=language,
        mode=mode,
        merge_window_s=merge_window_s,
        context=context,
        on_turn=lambda turn, question: _report_turn(
            turn,
            question,
            args.show_skipped,
        ),
    )
    aggregator.start()
    transcribe_args = Namespace(
        wav=wav,
        live=False,
        config=args.config,
        model=args.model,
        backend=args.backend,
        language=language,
        no_partials=False,
        realtime=args.realtime,
    )
    try:
        return await transcribe(transcribe_args, event_bus=bus)
    finally:
        aggregator.close()


async def run(args: argparse.Namespace) -> int:
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    language = args.language or config.stt.language
    mode = args.mode or config.detect.mode
    merge_window_s = args.merge_window or config.detect.merge_window_s

    try:
        if args.sentences is not None:
            sentences = _read_sentences(args.sentences)
            return await _run_sentences(
                sentences,
                language,
                mode,
                merge_window_s,
                config.llm.context_turns,
                args.show_skipped,
            )
        return await _run_wav(
            args.wav,
            args,
            language,
            mode,
            merge_window_s,
            config.llm.context_turns,
        )
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"Input error: {exc}", file=sys.stderr)
        return 2


def main() -> int:
    args = parse_args()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nQuestion detection stopped by user.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
