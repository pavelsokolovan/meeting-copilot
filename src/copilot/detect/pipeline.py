"""Final-transcript turn merging, classification, and question publication."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import logging
import re
import threading
import time
from typing import Protocol

from ..event_bus import EventBus
from ..events import (
    ErrorEvent,
    ManualAskRejected,
    QuestionDetected,
    QuestionReason,
    StatusChanged,
    TranscriptFinal,
    TurnCommitted,
)
from ..llm.context import ConversationContext, ContextTurn
from .question import classify, ends_with_question_mark, has_words
from .similarity import is_clearly_different


MAX_QUESTION_CHARS = 1000
_CLOCK_RESTART_TOLERANCE_S = 0.05
_logger = logging.getLogger("copilot.detect")


class TimerHandle(Protocol):
    def cancel(self) -> None: ...


class Scheduler(Protocol):
    def call_later(self, delay_s: float, fn: Callable[[], None]) -> TimerHandle: ...


@dataclass(slots=True)
class _PendingTurn:
    text: str
    lang: str
    t_start: float
    t_end: float
    t_final: float
    arrival: float
    speech_end_mono: float | None = None
    final_mono: float | None = None
    word_count: int = 0


class _LoopScheduler:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def call_later(
        self,
        delay_s: float,
        fn: Callable[[], None],
    ) -> asyncio.TimerHandle:
        return self._loop.call_later(delay_s, fn)


class TurnAggregator:
    """Merge final transcript events and publish answerable turns."""

    def __init__(
        self,
        bus: EventBus,
        *,
        language: str,
        mode: str,
        merge_window_s: float,
        context: ConversationContext,
        retain_turns: int = 20,
        auto_detect: bool = False,
        clock=time.monotonic,
        scheduler: Scheduler | None = None,
        on_turn: Callable[[ContextTurn, QuestionDetected | None], None] | None = None,
    ) -> None:
        if language not in {"pl", "en", "ru", "uk"}:
            raise ValueError(f"Unsupported language: {language}")
        if mode not in {"questions", "answer_all"}:
            raise ValueError(f"Unsupported detection mode: {mode}")
        if merge_window_s <= 0:
            raise ValueError("merge_window_s must be greater than zero")
        if retain_turns < 1:
            raise ValueError("retain_turns must be at least one")
        self.bus = bus
        self.language = language
        self.mode = mode
        self.merge_window_s = merge_window_s
        self.context = context
        self.retain_turns = retain_turns
        self.auto_detect = auto_detect
        self.on_turn = on_turn
        self._clock = clock
        self._scheduler: Scheduler | None = scheduler
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._lock = threading.RLock()
        self._pending: _PendingTurn | None = None
        self._timer: TimerHandle | None = None
        self._last_turn: ContextTurn | None = None
        self._last_turn_lang = language
        self._turn_languages: dict[int, str] = {}
        self._manual_turn_ids: set[int] = set()
        self._turns: deque[ContextTurn] = deque(maxlen=retain_turns)
        self._turn_id = 0
        self._question_id = 0
        self._active_question_id: int | str | None = None
        self._active_question_text: str | None = None
        self._question_texts: dict[int, str] = {}
        self._started = False
        self._closed = False
        self._origin = self._clock()
        self._counts = {"detected": 0, "suppressed": 0, "manual": 0, "dropped": 0}
        self._reasons = {
            "punctuation": 0,
            "keyword": 0,
            "all": 0,
            "llm_gate": 0,
            "manual": 0,
        }

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            if self._closed:
                raise RuntimeError("A closed TurnAggregator cannot be restarted.")
            self._loop = asyncio.get_running_loop()
            self._loop_thread = threading.get_ident()
            if self._scheduler is None:
                self._scheduler = _LoopScheduler(self._loop)
            self._origin = self._clock()
            self._started = True
        self.bus.subscribe(TranscriptFinal, self._on_final)
        self.bus.publish(
            StatusChanged(
                "detect",
                "ready",
                f"mode={self.mode}; language={self.language}; "
                f"merge_window_s={self.merge_window_s:g}",
            )
        )

    def _on_final(self, event: TranscriptFinal) -> None:
        loop = self._loop
        if loop is not None and threading.get_ident() != self._loop_thread:
            if loop.is_running():
                loop.call_soon_threadsafe(self._accept_final, event)
            return
        self._accept_final(event)

    def _accept_final(self, event: TranscriptFinal) -> None:
        if not has_words(event.text):
            return
        lang = (
            event.lang
            if event.lang in {"pl", "en", "ru", "uk"}
            else self._last_turn_lang
        )
        word_count = len(re.findall(r"\w+", event.text, flags=re.UNICODE))
        arrival = self._clock()
        flush_current = False
        with self._lock:
            if not self._started or self._closed:
                return
            pending = self._pending
            if pending is not None:
                gap = event.t_start - pending.t_end
                mergeable = (
                    -_CLOCK_RESTART_TOLERANCE_S <= gap <= self.merge_window_s
                    and (self.auto_detect or lang == pending.lang)
                )
                if not mergeable:
                    flush_current = True
                else:
                    pending.text = f"{pending.text} {event.text}"
                    if self.auto_detect and word_count > pending.word_count:
                        pending.lang = lang
                    pending.word_count += word_count
                    pending.t_end = event.t_end
                    pending.t_final = arrival
                    pending.arrival = arrival
                    pending.speech_end_mono = event.speech_end_mono
                    pending.final_mono = event.final_mono
            if not flush_current and self._pending is None:
                self._pending = _PendingTurn(
                    text=event.text,
                    lang=lang,
                    t_start=event.t_start,
                    t_end=event.t_end,
                    t_final=arrival,
                    arrival=arrival,
                    speech_end_mono=event.speech_end_mono,
                    final_mono=event.final_mono,
                    word_count=word_count,
                )

        if flush_current:
            self._flush()
            with self._lock:
                if not self._started or self._closed:
                    return
                self._pending = _PendingTurn(
                    text=event.text,
                    lang=lang,
                    t_start=event.t_start,
                    t_end=event.t_end,
                    t_final=arrival,
                    arrival=arrival,
                    speech_end_mono=event.speech_end_mono,
                    final_mono=event.final_mono,
                    word_count=word_count,
                )

        with self._lock:
            pending = self._pending
            if pending is None:
                return
            self._cancel_timer_locked()
            if ends_with_question_mark(pending.text):
                immediate = True
            else:
                immediate = False
                assert self._scheduler is not None
                self._timer = self._scheduler.call_later(
                    self.merge_window_s, self._flush
                )
        if immediate:
            self._flush()

    def _cancel_timer_locked(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            timer.cancel()

    def _flush(self, *, manual: bool = False) -> ContextTurn | None:
        with self._lock:
            pending = self._pending
            if pending is None:
                return None
            self._pending = None
            self._cancel_timer_locked()
            self._turn_id += 1
            text = " ".join(pending.text.split())
            if len(text) > MAX_QUESTION_CHARS:
                text = text[-MAX_QUESTION_CHARS :]
            turn_id = self._turn_id

        turn = self.context.add_turn(
            "THEM",
            text,
            pending.t_start,
            pending.t_end,
            turn_id=turn_id,
        )
        with self._lock:
            self._last_turn = turn
            self._last_turn_lang = pending.lang
            self._turn_languages[turn.turn_id] = pending.lang
            self._turns.append(turn)
            self._trim_turn_tracking_locked()

        wait_s = max(0.0, self._clock() - pending.arrival)
        if manual:
            question = self._emit(
                turn,
                "manual",
                pending.t_final,
                wait_s,
                pending.lang,
                speech_end_mono=pending.speech_end_mono,
                final_mono=pending.final_mono,
            )
            self._report_turn(turn, question, pending.lang)
            return turn

        try:
            result = classify(text, pending.lang, self.mode)
        except Exception:
            _logger.error("Question classification failed")
            self.bus.publish(
                ErrorEvent("detect", "Question classification failed.", True)
            )
            self._report_turn(turn, None, pending.lang)
            return turn
        if result is None:
            with self._lock:
                self._counts["dropped"] += 1
            self._report_turn(turn, None, pending.lang)
            return turn
        question = self._emit(
            turn,
            result.reason,
            pending.t_final,
            wait_s,
            pending.lang,
            speech_end_mono=pending.speech_end_mono,
            final_mono=pending.final_mono,
        )
        self._report_turn(turn, question, pending.lang)
        return turn

    def _emit(
        self,
        turn: ContextTurn,
        reason: QuestionReason,
        t_final: float,
        wait_s: float,
        lang: str,
        exclude_turn_ids: tuple[int, ...] = (),
        speech_end_mono: float | None = None,
        final_mono: float | None = None,
    ) -> QuestionDetected | None:
        with self._lock:
            if (
                reason != "manual"
                and self._active_question_id is not None
                and (
                    self._active_question_text is None
                    or not is_clearly_different(
                        self._active_question_text,
                        turn.text,
                    )
                )
            ):
                self._counts["suppressed"] += 1
                _logger.info("Question trigger suppressed=duplicate")
                return None
            self._question_id += 1
            question_id = self._question_id
            self._question_texts.clear()
            self._question_texts[question_id] = turn.text
            self._counts["detected"] += 1
            self._reasons[reason] += 1
            if reason == "manual":
                self._counts["manual"] += 1
        question = QuestionDetected(
            text=turn.text,
            reason=reason,
            question_id=question_id,
            turn_id=turn.turn_id,
            t_start=turn.t_start,
            t_end=turn.t_end,
            lang=lang,
            exclude_turn_ids=exclude_turn_ids,
            speech_end_mono=speech_end_mono,
            final_mono=final_mono,
        )
        self.bus.publish(question)
        now = self._clock()
        _logger.info(
            "Question detected reason=%s final_to_flush_s=%.6f "
            "final_to_question_s=%.6f",
            reason,
            wait_s,
            max(0.0, now - t_final),
        )
        return question

    def _report_turn(
        self,
        turn: ContextTurn,
        question: QuestionDetected | None,
        lang: str,
    ) -> None:
        outcome = (
            "manual"
            if question is not None and question.reason == "manual"
            else "unclear"
            if question is not None and question.reason == "llm_gate"
            else "question"
            if question is not None
            else "dropped"
        )
        self.bus.publish(
            TurnCommitted(
                turn_id=turn.turn_id,
                text=turn.text,
                lang=lang,
                t_start=turn.t_start,
                t_end=turn.t_end,
                outcome=outcome,
            )
        )
        if self.on_turn is not None:
            self.on_turn(turn, question)

    def reserve_user_turn(self) -> tuple[int, float]:
        """Flush pending system speech and reserve the next display/context ID."""
        self._flush()
        with self._lock:
            if not self._started or self._closed:
                raise RuntimeError("The turn aggregator is not running.")
            self._turn_id += 1
            return self._turn_id, max(0.0, self._clock() - self._origin)

    def commit_user_turn(
        self,
        turn_id: int,
        text: str,
        lang: str,
        t_start: float,
        t_end: float,
    ) -> None:
        """Commit an already-reserved user turn without triggering detection."""
        clean_text = " ".join(text.split())
        if not has_words(clean_text):
            return
        if lang not in {"pl", "en", "ru", "uk"}:
            raise ValueError(f"Unsupported language: {lang}")
        with self._lock:
            if not self._started or self._closed:
                return
            if turn_id > self._turn_id:
                raise ValueError("Cannot commit an unreserved user turn.")
        turn = self.context.add_turn(
            "ME",
            clean_text,
            t_start,
            max(t_start, t_end),
            turn_id=turn_id,
        )
        with self._lock:
            self._turn_languages[turn.turn_id] = lang
            self._turns.append(turn)
            self._trim_turn_tracking_locked()
        self.bus.publish(
            TurnCommitted(
                turn_id=turn.turn_id,
                text=turn.text,
                lang=lang,
                t_start=turn.t_start,
                t_end=turn.t_end,
                outcome="voice",
                speaker="ME",
            )
        )
        if self.on_turn is not None:
            self.on_turn(turn, None)

    def commit_mic_turn(
        self,
        text: str,
        lang: str,
        t_start: float,
        t_end: float,
    ) -> ContextTurn | None:
        """Commit continuous microphone speech without flushing remote audio."""
        clean_text = " ".join(text.split())
        if not has_words(clean_text):
            return None
        if lang not in {"pl", "en", "ru", "uk"}:
            lang = self.language
        with self._lock:
            if not self._started or self._closed:
                return None
            self._turn_id += 1
            turn_id = self._turn_id
        turn = self.context.add_turn(
            "ME",
            clean_text,
            t_start,
            max(t_start, t_end),
            turn_id=turn_id,
        )
        with self._lock:
            self._turn_languages[turn.turn_id] = lang
            self._turns.append(turn)
            self._trim_turn_tracking_locked()
        self.bus.publish(
            TurnCommitted(
                turn_id=turn.turn_id,
                text=turn.text,
                lang=lang,
                t_start=turn.t_start,
                t_end=turn.t_end,
                outcome="voice",
                speaker="ME",
            )
        )
        if self.on_turn is not None:
            self.on_turn(turn, None)
        return turn

    def trigger_manual(self) -> bool:
        loop = self._loop
        if loop is None:
            self.bus.publish(ManualAskRejected("not_running"))
            return False
        with self._lock:
            if not self._started or self._closed:
                self.bus.publish(ManualAskRejected("not_running"))
                return False
            available = self._pending is not None or self._last_turn is not None
        if not available:
            self.bus.publish(ManualAskRejected("no_turn"))
            return False
        if threading.get_ident() == self._loop_thread:
            self._manual_on_loop()
        elif loop.is_running():
            loop.call_soon_threadsafe(self._manual_on_loop)
        else:
            return False
        return True

    def _manual_on_loop(self) -> None:
        with self._lock:
            if not self._started or self._closed:
                return
            has_pending = self._pending is not None
        if has_pending:
            turn = self._flush(manual=True)
        else:
            with self._lock:
                turn = self._last_turn
        if turn is not None and not has_pending:
            with self._lock:
                lang = self._last_turn_lang
            question = self._emit(turn, "manual", self._clock(), 0.0, lang)
            self._report_turn(turn, question, lang)
        elif turn is None:
            self.bus.publish(ManualAskRejected("no_turn"))

    def ask_last(self, n: int, lang: str | None = None) -> bool:
        if n < 1:
            self.bus.publish(ManualAskRejected("no_turn"))
            return False
        return self._dispatch_manual(lambda: self._ask_last_on_loop(n, lang))

    def _ask_last_on_loop(self, n: int, lang: str | None) -> None:
        turns = tuple(
            turn
            for turn in self._turns
            if turn.turn_id not in self._manual_turn_ids
        )[-n:]
        if not turns:
            self.bus.publish(ManualAskRejected("no_turn"))
            return
        self._ask_turns_on_loop(tuple(turn.turn_id for turn in turns), lang)

    def ask_turns(
        self,
        turn_ids: Sequence[int],
        lang: str | None = None,
    ) -> bool:
        requested = tuple(dict.fromkeys(int(turn_id) for turn_id in turn_ids))
        return self._dispatch_manual(
            lambda: self._ask_turns_on_loop(requested, lang)
        )

    def _ask_turns_on_loop(
        self,
        turn_ids: tuple[int, ...],
        lang: str | None = None,
    ) -> None:
        selected = set(turn_ids)
        turns = tuple(
            turn
            for turn in self._turns
            if turn.turn_id in selected
        )
        if not turns:
            self.bus.publish(ManualAskRejected("no_them_turn"))
            return
        text = " ".join(turn.text for turn in turns)
        selected_lang = lang or next(
            (
                self._turn_languages.get(turn.turn_id)
                for turn in reversed(turns)
                if self._turn_languages.get(turn.turn_id)
            ),
            self.language,
        )
        self._ask_text_on_loop(
            text,
            selected_lang,
            tuple(turn.turn_id for turn in turns),
        )

    def ask_text(
        self,
        text: str,
        lang: str | None = None,
        source_turn_ids: tuple[int, ...] | list[int] = (),
    ) -> bool:
        clean_text = " ".join(text.split())
        sources = tuple(dict.fromkeys(int(turn_id) for turn_id in source_turn_ids))
        return self._dispatch_manual(
            lambda: self._ask_text_on_loop(clean_text, lang, sources)
        )

    def _ask_text_on_loop(
        self,
        text: str,
        lang: str | None,
        source_turn_ids: tuple[int, ...],
    ) -> None:
        if not has_words(text):
            self.bus.publish(ManualAskRejected("empty_text"))
            return
        with self._lock:
            if not self._started or self._closed:
                self.bus.publish(ManualAskRejected("not_running"))
                return
            selected_lang = lang
            if selected_lang is None:
                source_ids = set(source_turn_ids)
                selected_lang = next(
                    (
                        self._turn_languages[turn.turn_id]
                        for turn in reversed(self._turns)
                        if turn.turn_id in source_ids
                        and turn.turn_id in self._turn_languages
                    ),
                    self._last_turn_lang if not source_ids else self.language,
                )
            self._turn_id += 1
            turn_id = self._turn_id
        assert selected_lang is not None
        now = max(0.0, self._clock() - self._origin)
        turn = self.context.add_turn(
            "THEM",
            text,
            now,
            now,
            turn_id=turn_id,
        )
        with self._lock:
            self._last_turn = turn
            self._last_turn_lang = selected_lang
            self._turn_languages[turn.turn_id] = selected_lang
            self._manual_turn_ids.add(turn.turn_id)
            self._turns.append(turn)
            self._trim_turn_tracking_locked()
        question = self._emit(
            turn,
            "manual",
            now,
            0.0,
            selected_lang,
            tuple(source_turn_ids),
        )
        self._report_turn(turn, question, selected_lang)

    def _dispatch_manual(self, action: Callable[[], None]) -> bool:
        loop = self._loop
        if loop is None or not loop.is_running():
            self.bus.publish(ManualAskRejected("not_running"))
            return False
        with self._lock:
            if not self._started or self._closed:
                self.bus.publish(ManualAskRejected("not_running"))
                return False
        if threading.get_ident() == self._loop_thread:
            action()
        else:
            loop.call_soon_threadsafe(action)
        return True

    def _trim_turn_tracking_locked(self) -> None:
        retained = {turn.turn_id for turn in self._turns}
        self._turn_languages = {
            turn_id: lang
            for turn_id, lang in self._turn_languages.items()
            if turn_id in retained
        }
        self._manual_turn_ids.intersection_update(retained)

    def notify_answer_started(self, question_id: int | str) -> None:
        with self._lock:
            self._active_question_id = question_id
            lookup_id = question_id
            if isinstance(question_id, str) and question_id.isdecimal():
                lookup_id = int(question_id)
            self._active_question_text = (
                self._question_texts.get(lookup_id)
                if isinstance(lookup_id, int)
                else None
            )

    def notify_answer_done(self, question_id: int | str) -> None:
        with self._lock:
            if question_id == self._active_question_id:
                self._active_question_id = None
                self._active_question_text = None
                if isinstance(question_id, int):
                    self._question_texts.pop(question_id, None)

    def reset(self) -> None:
        # Keep IDs monotonic so in-flight events cannot collide after reset.
        with self._lock:
            self._cancel_timer_locked()
            self._pending = None
            self._last_turn = None
            self._last_turn_lang = self.language
            self._turn_languages.clear()
            self._manual_turn_ids.clear()
            self._turns.clear()
            self._active_question_id = None
            self._active_question_text = None
            self._question_texts.clear()
            self._counts = {
                "detected": 0,
                "suppressed": 0,
                "manual": 0,
                "dropped": 0,
            }
            self._reasons = {
                "punctuation": 0,
                "keyword": 0,
                "all": 0,
                "llm_gate": 0,
                "manual": 0,
            }
            self.context.reset()

    def close(self) -> None:
        loop = self._loop
        if loop is not None and threading.get_ident() != self._loop_thread:
            if loop.is_running():
                loop.call_soon_threadsafe(self._close_on_loop)
                return
        self._close_on_loop()

    def _close_on_loop(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            was_started = self._started
            self._active_question_id = None
            self._active_question_text = None
        self.bus.unsubscribe(TranscriptFinal, self._on_final)
        self._flush()
        if was_started:
            self.bus.publish(StatusChanged("detect", "stopped", ""))
        with self._lock:
            counts = dict(self._counts)
            reasons = dict(self._reasons)
        _logger.info(
            "Detection stopped turns_dropped=%d questions_detected=%d "
            "questions_suppressed=%d manual_triggers=%d "
            "punctuation=%d keyword=%d all=%d llm_gate=%d manual=%d",
            counts["dropped"],
            counts["detected"],
            counts["suppressed"],
            counts["manual"],
            reasons["punctuation"],
            reasons["keyword"],
            reasons["all"],
            reasons["llm_gate"],
            reasons["manual"],
        )
