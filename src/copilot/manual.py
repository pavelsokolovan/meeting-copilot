"""Qt-free entry points for manual question actions."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import json
from pathlib import Path
import threading
import time
from typing import Literal, Protocol

from .event_bus import EventBus
from .events import (
    AnswerSkipped,
    AnswerStarted,
    ErrorEvent,
    ManualAskRejected,
    QuestionDetected,
    TurnCommitted,
)


class _ManualAggregator(Protocol):
    def ask_last(self, n: int, lang: str | None = None) -> bool: ...

    def ask_turns(
        self,
        turn_ids: Sequence[int],
        lang: str | None = None,
    ) -> bool: ...

    def ask_text(
        self,
        text: str,
        lang: str | None = None,
        source_turn_ids: Sequence[int] = (),
    ) -> bool: ...

    def trigger_manual(self) -> bool: ...


class _AnswerService(Protocol):
    def cancel(self, question_id: str | int | None = None) -> bool: ...

    def regenerate(
        self,
        style: Literal["same", "shorter", "longer"] = "same",
        question_id: str | int | None = None,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class ManualAction:
    id: str
    label: str
    mouse_entry: str
    hotkey_key: str | None


MANUAL_ACTIONS = (
    ManualAction("ask_last_one", "Ask last", "footer button", "ask_last_one"),
    ManualAction("ask_last", "Ask last N", "footer buttons", "ask_last"),
    ManualAction("ask_turns", "Ask selected lines", "row button and context menu", None),
    ManualAction("ask_selection", "Ask selected text", "selection popup", "ask_selected"),
    ManualAction("ask_text", "Type and ask", "input panel", "open_input"),
    ManualAction("cancel", "Stop", "footer button", "cancel"),
    ManualAction("regenerate", "Regenerate", "answer header button", "regenerate"),
)


@dataclass(frozen=True, slots=True)
class Selection:
    text: str = ""
    source_turn_ids: tuple[int, ...] = ()
    lang: str = "en"


class SelectionState:
    """Share a stable selection snapshot with callbacks on other threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._selection = Selection()

    def set(
        self,
        text: str,
        source_turn_ids: Sequence[int],
        lang: str,
    ) -> None:
        with self._lock:
            self._selection = Selection(
                text=text,
                source_turn_ids=tuple(dict.fromkeys(source_turn_ids)),
                lang=lang,
            )

    def get(self) -> Selection:
        with self._lock:
            return self._selection

    def clear(self) -> None:
        with self._lock:
            self._selection = Selection()


class ManualAskController:
    """The single thread-safe command facade used by UI and hotkeys."""

    def __init__(
        self,
        bus: EventBus,
        aggregator: Callable[[], _ManualAggregator | None],
        answer_service: Callable[[], _AnswerService | None],
        *,
        language: Callable[[], str | None] | None = None,
        last_turn_count: Callable[[], int] | None = None,
    ) -> None:
        self.bus = bus
        self._aggregator = aggregator
        self._answer_service = answer_service
        self._language = language or (lambda: "en")
        self._last_turn_count = last_turn_count or (lambda: 2)

    def ask_last(self, n: int) -> None:
        if n < 1:
            self.bus.publish(ManualAskRejected("no_turn"))
            return
        aggregator = self._get_aggregator()
        if aggregator is not None:
            aggregator.ask_last(n, self._language())

    def ask_turns(self, turn_ids: Sequence[int]) -> None:
        aggregator = self._get_aggregator()
        if aggregator is not None:
            aggregator.ask_turns(tuple(turn_ids), self._language())

    def ask_selection(
        self,
        text: str,
        source_turn_ids: Sequence[int],
        lang: str,
    ) -> None:
        aggregator = self._get_aggregator()
        if aggregator is not None:
            aggregator.ask_text(text, lang, tuple(source_turn_ids))

    def ask_text(self, text: str, lang: str | None = None) -> None:
        aggregator = self._get_aggregator()
        if aggregator is not None:
            aggregator.ask_text(
                text,
                lang if lang is not None else self._language(),
            )

    def cancel(self) -> None:
        service = self._answer_service()
        if service is None:
            self.bus.publish(ManualAskRejected("not_running"))
            return
        service.cancel()

    def regenerate(
        self,
        style: Literal["same", "shorter", "longer"] = "same",
        question_id: str | int | None = None,
    ) -> None:
        service = self._answer_service()
        if service is None:
            self.bus.publish(ManualAskRejected("not_running"))
            return
        service.regenerate(style, question_id)

    def ask_configured_last(self) -> None:
        self.ask_last(self._last_turn_count())

    def _get_aggregator(self) -> _ManualAggregator | None:
        aggregator = self._aggregator()
        if aggregator is None:
            self.bus.publish(ManualAskRejected("not_running"))
        return aggregator


@dataclass(slots=True)
class _MissCandidate:
    lang: str
    text: str
    auto_outcome: str
    created_at: float
    skipped: bool = False


class MissRecorder:
    """Write opted-in manual corrections as privacy-sensitive JSONL records."""

    def __init__(
        self,
        bus: EventBus,
        path: str | Path,
        *,
        enabled: bool,
        transcript_logging_allowed: bool,
        clock=time.monotonic,
        window_s: float = 15.0,
    ) -> None:
        self.bus = bus
        self.path = Path(path)
        self.enabled = enabled and transcript_logging_allowed
        self._clock = clock
        self._window_s = window_s
        self._candidates: dict[int, _MissCandidate] = {}
        self._question_turns: dict[str, int] = {}
        self._closed = False
        self._subscriptions = (
            (TurnCommitted, self._on_turn),
            (AnswerSkipped, self._on_skipped),
            (AnswerStarted, self._on_answer_started),
            (QuestionDetected, self._on_question),
        )
        if self.enabled:
            for event_type, handler in self._subscriptions:
                bus.subscribe(event_type, handler)

    def _on_turn(self, event: TurnCommitted) -> None:
        if event.outcome in {"dropped", "unclear"}:
            self._candidates[event.turn_id] = _MissCandidate(
                event.lang,
                event.text,
                event.outcome,
                self._clock(),
            )
        self._expire()

    def _on_skipped(self, event: AnswerSkipped) -> None:
        candidate = self._candidates.get(event.turn_id)
        if candidate is not None:
            candidate.skipped = True

    def _on_answer_started(self, event: AnswerStarted) -> None:
        turn_id = self._question_turns.pop(event.question_id, None)
        if turn_id is not None:
            self._candidates.pop(turn_id, None)

    def _on_question(self, event: QuestionDetected) -> None:
        question_id = str(event.question_id)
        if event.reason != "manual":
            self._question_turns[question_id] = event.turn_id
            return
        turn_ids = event.exclude_turn_ids or (event.turn_id,)
        now = self._clock()
        for turn_id in turn_ids:
            candidate = self._candidates.get(turn_id)
            if (
                candidate is None
                or now - candidate.created_at > self._window_s
                or (
                    candidate.auto_outcome == "unclear"
                    and not candidate.skipped
                )
            ):
                continue
            self._write(
                {
                    "lang": candidate.lang,
                    "text": candidate.text,
                    "auto_outcome": candidate.auto_outcome,
                    "manual_ask": event.text,
                }
            )
            self._candidates.pop(turn_id, None)
        self._expire()

    def _expire(self) -> None:
        cutoff = self._clock() - self._window_s
        self._candidates = {
            turn_id: candidate
            for turn_id, candidate in self._candidates.items()
            if candidate.created_at >= cutoff
        }

    def clear(self) -> None:
        self._candidates.clear()
        self._question_turns.clear()

    def _write(self, record: dict[str, str]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as file:
                file.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as error:
            self.bus.publish(
                ErrorEvent(
                    "miss-recorder",
                    f"Could not write an opted-in miss record ({type(error).__name__}).",
                    True,
                )
            )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.enabled:
            for event_type, handler in self._subscriptions:
                self.bus.unsubscribe(event_type, handler)
        self.clear()
