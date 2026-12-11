"""Generate streamed LLM answers from typed text, a WAV, or live audio."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from copilot.config import ConfigError, load_config  # noqa: E402
from copilot.detect.pipeline import TurnAggregator  # noqa: E402
from copilot.event_bus import EventBus  # noqa: E402
from copilot.events import (  # noqa: E402
    AnswerAborted,
    AnswerDelta,
    AnswerDone,
    AnswerStarted,
    AnswerAborted,
    ErrorEvent,
    QuestionDetected,
    StatusChanged,
)
from copilot.llm.client import AnthropicClient  # noqa: E402
from copilot.llm.context import ConversationContext  # noqa: E402
from copilot.llm.prompts import PromptError, load_prompt  # noqa: E402
from copilot.llm.service import AnswerService  # noqa: E402
from copilot.llm.session_context import SessionContext, SessionContextError  # noqa: E402
from copilot.logging_utils import setup_logging  # noqa: E402
from copilot.secrets import get_anthropic_api_key  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Stream a Claude answer from typed text, a WAV, or live audio."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", action="append", metavar="TEXT")
    source.add_argument("--wav", type=Path)
    source.add_argument("--live", action="store_true")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument(
        "--language",
        choices=("pl", "en", "ru", "uk"),
        help="Language of the meeting question and answer.",
    )
    parser.add_argument(
        "--mode",
        choices=(
            "meeting_copilot",
            "sales",
            "language_helper",
            "interview_practice",
            "notes",
        ),
        help="LLM answer mode (defaults to llm.mode in the config).",
    )
    parser.add_argument("--backend", choices=("local", "deepgram", "auto"))
    parser.add_argument("--model", help="Local STT model name.")
    parser.add_argument(
        "--context-file",
        action="append",
        type=Path,
        default=[],
        metavar="PATH",
    )
    parser.add_argument(
        "--context-text",
        action="append",
        default=[],
        metavar="TEXT",
    )
    parser.add_argument(
        "--realtime",
        action="store_true",
        help="Pace WAV input as if it were live audio.",
    )
    return parser.parse_args()


def _subscribe_console(bus: EventBus) -> dict[str, bool]:
    state = {"failed": False}
    bus.subscribe(
        QuestionDetected,
        lambda event: print(
            f"\nQuestion ({event.lang}): {event.text}",
            flush=True,
        ),
    )
    bus.subscribe(
        AnswerStarted,
        lambda _event: (print("Answer: ", end="", flush=True)),
    )
    bus.subscribe(
        AnswerDelta,
        lambda event: (print(event.text, end="", flush=True)),
    )
    bus.subscribe(
        AnswerDone,
        lambda event: (
            print(
                "\n"
                f"Timing: first token {event.timings['first_token_s']:.2f}s; "
                f"total {event.timings['total_s']:.2f}s; "
                f"tokens in/out "
                f"{int(event.timings['input_tokens'])}/"
                f"{int(event.timings['output_tokens'])}; "
                f"cache read/write "
                f"{int(event.timings['cache_read_tokens'])}/"
                f"{int(event.timings['cache_write_tokens'])}; "
                f"retries {int(event.timings['retries'])}; "
                f"truncated {bool(event.timings['truncated'])}",
                flush=True,
            )
        ),
    )
    bus.subscribe(
        AnswerAborted,
        lambda _event: print(flush=True),
    )
    def print_error(event: ErrorEvent) -> None:
        if event.component == "llm":
            state["failed"] = True
            print(f"LLM error: {event.message}", file=sys.stderr, flush=True)

    bus.subscribe(ErrorEvent, print_error)
    bus.subscribe(
        StatusChanged,
        lambda event: print(f"LLM {event.state}: {event.detail}", flush=True)
        if event.component == "llm" and event.state in {"disabled", "ready"}
        else None,
    )
    return state


def _add_session_context(args: argparse.Namespace) -> SessionContext:
    session_context = SessionContext()
    for path in args.context_file:
        session_context.add_file(path)
    for index, text in enumerate(args.context_text, 1):
        session_context.add_text(text, name=f"pasted {index}")
    return session_context


def _publish_typed_question(
    bus: EventBus,
    context: ConversationContext,
    texts: list[str],
    language: str,
) -> None:
    now = time.monotonic()
    for index, text in enumerate(texts[:-1], 1):
        context.add_turn("THEM", text, now + index, now + index + 0.1, turn_id=index)
    question_id = len(texts)
    turn_id = question_id
    question_text = texts[-1]
    context.add_turn(
        "THEM",
        question_text,
        now + turn_id,
        now + turn_id + 0.1,
        turn_id=turn_id,
    )
    bus.publish(
        QuestionDetected(
            text=question_text,
            reason="manual",
            question_id=1,
            turn_id=turn_id,
            t_start=now + turn_id,
            t_end=now + turn_id + 0.1,
            lang=language,
        )
    )


async def run(args: argparse.Namespace) -> int:
    if args.realtime and args.wav is None:
        print("Argument error: --realtime can only be used with --wav", file=sys.stderr)
        return 2
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        session_context = _add_session_context(args)
        prompt = load_prompt(args.config, args.mode or config.llm.mode)
    except (SessionContextError, PromptError) as exc:
        print(f"LLM setup error: {exc}", file=sys.stderr)
        return 2

    bus = EventBus()
    console_state = _subscribe_console(bus)
    api_key = get_anthropic_api_key(args.config)
    if api_key is None:
        message = "ANTHROPIC_API_KEY is missing."
        bus.publish(StatusChanged("llm", "disabled", message))
        print(f"LLM disabled: {message}", file=sys.stderr)
        return 2
    try:
        client = AnthropicClient(api_key)
    except ImportError:
        message = 'Anthropic SDK is missing; install with: python -m pip install -e ".[llm]"'
        bus.publish(StatusChanged("llm", "disabled", message))
        print(f"LLM disabled: {message}", file=sys.stderr)
        return 2

    setup_logging()
    language = args.language or config.stt.language
    context = ConversationContext(max_turns=config.llm.context_turns)
    service = AnswerService(
        bus,
        client=client,
        prompts=prompt,
        context=context,
        session_context=session_context,
        settings=config.llm,
    )
    aggregator: TurnAggregator | None = None

    try:
        print(
            "Consent reminder: capture only with any required participant consent "
            "and in accordance with local law and organizational policy."
        )
        print("Text and supplied context are sent to Anthropic.", flush=True)

        if args.text is not None:
            if any(not item.strip() for item in args.text):
                print("Input error: --text values must not be empty.", file=sys.stderr)
                return 2
            service.start()
            _publish_typed_question(bus, context, args.text, language)
            await service.drain()
            return 2 if console_state["failed"] else 0

        from argparse import Namespace

        from transcribe import transcribe

        aggregator = TurnAggregator(
            bus,
            language=language,
            mode=config.detect.mode,
            merge_window_s=config.detect.merge_window_s,
            context=context,
        )
        bus.subscribe(
            AnswerStarted,
            lambda event: aggregator.notify_answer_started(event.question_id),
        )
        bus.subscribe(
            AnswerDone,
            lambda event: aggregator.notify_answer_done(event.question_id),
        )
        bus.subscribe(
            AnswerAborted,
            lambda event: aggregator.notify_answer_done(event.question_id),
        )
        aggregator.start()
        service.start()
        transcribe_args = Namespace(
            wav=args.wav,
            live=args.live,
            config=args.config,
            model=args.model,
            backend=args.backend,
            language=language,
            no_partials=True,
            realtime=args.realtime,
        )
        result = await transcribe(transcribe_args, event_bus=bus)
        aggregator.close()
        await service.drain()
        return 2 if console_state["failed"] else result
    finally:
        if aggregator is not None:
            aggregator.close()
        await service.close()


def main() -> int:
    args = parse_args()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nAnswer session stopped by user.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
