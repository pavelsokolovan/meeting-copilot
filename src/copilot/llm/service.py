"""Event-driven answer lifecycle and cancellation management."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import threading
import time
from typing import Literal

from ..event_bus import EventBus
from ..events import (
    AnswerAborted,
    AnswerDelta,
    AnswerDone,
    AnswerStarted,
    ErrorEvent,
    QuestionDetected,
    StatusChanged,
)
from ..config import LlmSettings
from .client import Completion, LLMClient, LLMError, TextDelta
from .context import ConversationContext, ContextTurn
from .prompts import LLMRequest, ModePrompt, build_request
from .session_context import ContextDocument, SessionContext


_logger = logging.getLogger("copilot.llm")
_Style = Literal["same", "shorter", "longer"]
_AbortReason = Literal["superseded", "cancelled", "failed", "refused"]


@dataclass(frozen=True, slots=True)
class _AnswerInput:
    question: QuestionDetected
    history: tuple[ContextTurn, ...]
    documents: tuple[ContextDocument, ...]
    prompt: ModePrompt
    received_at: float


@dataclass(slots=True)
class _AnswerRun:
    answer_input: _AnswerInput
    task: asyncio.Task[None] | None = None
    terminal: bool = False
    had_delta: bool = False
    retries: int = 0
    first_token_at: float | None = None


class AnswerService:
    """Subscribe to questions and publish exactly one terminal event per answer."""

    def __init__(
        self,
        bus: EventBus,
        *,
        client: LLMClient,
        prompts: ModePrompt,
        context: ConversationContext,
        session_context: SessionContext,
        settings: LlmSettings,
        auto_answer: bool = True,
        clock=time.monotonic,
    ) -> None:
        self.bus = bus
        self.client = client
        self.prompts = prompts
        self.context = context
        self.session_context = session_context
        self.settings = settings
        self._auto_answer = auto_answer
        self._clock = clock
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._active: _AnswerRun | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._last_input: _AnswerInput | None = None
        self._question_inputs: dict[str, _AnswerInput] = {}
        self._documents: tuple[ContextDocument, ...] = ()
        self._started = False
        self._closed = False
        self._state_lock = threading.RLock()

    def start(self) -> None:
        if self._started:
            return
        if self._closed:
            raise RuntimeError("A closed AnswerService cannot be restarted.")
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self._documents = self.session_context.documents()
        self._started = True
        self.bus.subscribe(QuestionDetected, self._on_question)
        self.bus.publish(
            StatusChanged(
                "llm",
                "ready",
                f"model={self.settings.model}; mode={self.prompts.mode}; "
                f"context_documents={len(self._documents)}",
            )
        )

    def _on_question(self, question: QuestionDetected) -> None:
        if question.reason != "manual" and not self._auto_answer:
            return
        # Snapshot history in the synchronous event handler before any task yields.
        history = self.context.history_before(
            question.turn_id,
            limit=self.settings.context_turns,
        )
        excluded_turns = set(question.exclude_turn_ids)
        if excluded_turns:
            history = tuple(
                turn for turn in history if turn.turn_id not in excluded_turns
            )
        answer_input = _AnswerInput(
            question=question,
            history=history,
            documents=self._documents,
            prompt=self.prompts,
            received_at=self._clock(),
        )
        question_key = str(question.question_id)
        with self._state_lock:
            self._question_inputs[question_key] = answer_input
            while len(self._question_inputs) > 3:
                self._question_inputs.pop(next(iter(self._question_inputs)))
        loop = self._loop
        if loop is None or self._closed:
            return
        if threading.get_ident() == self._loop_thread:
            self._accept_question(answer_input, "same")
        elif loop.is_running():
            loop.call_soon_threadsafe(self._accept_question, answer_input, "same")

    def _request(self, answer_input: _AnswerInput, style: _Style) -> LLMRequest:
        return build_request(
            prompt=answer_input.prompt,
            model=self.settings.model,
            max_tokens=self.settings.max_tokens,
            documents=answer_input.documents,
            history=answer_input.history,
            question=answer_input.question,
            user_language=self.settings.user_language,
            style=style,
        )

    def set_prompt(self, prompt: ModePrompt) -> None:
        self.prompts = prompt

    def set_settings(self, settings: LlmSettings) -> None:
        self.settings = settings

    def set_documents(self, documents: tuple[ContextDocument, ...]) -> None:
        self._documents = tuple(documents)

    def reset(self) -> None:
        self._abort_active("cancelled")
        with self._state_lock:
            self._last_input = None
            self._question_inputs.clear()
        self._documents = self.session_context.documents()

    def _accept_question(self, answer_input: _AnswerInput, style: _Style) -> None:
        if self._closed:
            return
        self._abort_active("superseded")
        with self._state_lock:
            self._last_input = answer_input
        self._start_run(answer_input, style)

    def _start_run(self, answer_input: _AnswerInput, style: _Style) -> None:
        question_id = str(answer_input.question.question_id)
        request = self._request(answer_input, style)
        run = _AnswerRun(answer_input)
        self._active = run
        self.bus.publish(AnswerStarted(question_id))
        if run.terminal:
            return
        try:
            task = asyncio.create_task(self._answer(run, request))
        except Exception as error:
            _logger.error(
                "Could not start answer task class=%s",
                type(error).__name__,
            )
            self._fail(run, "Claude request failed.")
            return
        run.task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _is_current(self, run: _AnswerRun) -> bool:
        return self._active is run and not run.terminal and not self._closed

    def _finish_aborted(self, run: _AnswerRun, reason: _AbortReason) -> None:
        if run.terminal:
            return
        run.terminal = True
        if self._active is run:
            self._active = None
        self.bus.publish(
            AnswerAborted(str(run.answer_input.question.question_id), reason)
        )
        task = run.task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()

    def _abort_active(self, reason: _AbortReason) -> None:
        active = self._active
        if active is not None:
            self._finish_aborted(active, reason)

    async def _answer(self, run: _AnswerRun, request: LLMRequest) -> None:
        try:
            completion: Completion | None = None
            while True:
                try:
                    async for item in self.client.stream(request):
                        if not self._is_current(run):
                            return
                        if isinstance(item, TextDelta):
                            if item.text:
                                run.had_delta = True
                                if run.first_token_at is None:
                                    run.first_token_at = self._clock()
                                self.bus.publish(
                                    AnswerDelta(
                                        str(run.answer_input.question.question_id),
                                        item.text,
                                    )
                                )
                        elif isinstance(item, Completion):
                            completion = item
                    if completion is None:
                        raise RuntimeError("LLM stream ended without completion.")
                    break
                except LLMError as error:
                    if error.transient and not run.had_delta and run.retries == 0:
                        run.retries = 1
                        await asyncio.sleep(0.3)
                        if not self._is_current(run):
                            return
                        continue
                    self._fail(run, error.safe_message)
                    return

            if not self._is_current(run):
                return
            question_id = str(run.answer_input.question.question_id)
            if completion.stop_reason == "refusal":
                self._finish_aborted(run, "refused")
                return
            if completion.stop_reason == "max_tokens" and not run.had_delta:
                self._fail(run, "Claude returned no answer.")
                return

            now = self._clock()
            timings = {
                "first_token_s": (
                    max(0.0, run.first_token_at - run.answer_input.received_at)
                    if run.first_token_at is not None
                    else 0.0
                ),
                "total_s": max(0.0, now - run.answer_input.received_at),
                "retries": float(run.retries),
                "input_tokens": float(completion.input_tokens),
                "output_tokens": float(completion.output_tokens),
                "cache_read_tokens": float(completion.cache_read_tokens),
                "cache_write_tokens": float(completion.cache_write_tokens),
                "truncated": float(completion.stop_reason == "max_tokens"),
            }
            run.terminal = True
            self._active = None
            self.bus.publish(AnswerDone(question_id, timings))
            _logger.info(
                "Answer completed total_s=%.3f first_token_s=%.3f retries=%d "
                "input_tokens=%d output_tokens=%d cache_read_tokens=%d "
                "cache_write_tokens=%d truncated=%s",
                timings["total_s"],
                timings["first_token_s"],
                run.retries,
                completion.input_tokens,
                completion.output_tokens,
                completion.cache_read_tokens,
                completion.cache_write_tokens,
                bool(timings["truncated"]),
            )
        except asyncio.CancelledError:
            if self._active is run and not run.terminal:
                self._finish_aborted(run, "cancelled")
            return
        except Exception as error:
            _logger.error(
                "Unexpected answer failure class=%s",
                type(error).__name__,
            )
            self._fail(run, "Claude request failed.")

    def _fail(self, run: _AnswerRun, message: str) -> None:
        if not self._is_current(run):
            return
        self.bus.publish(ErrorEvent("llm", message, True))
        self._finish_aborted(run, "failed")

    def cancel(self, question_id: str | int | None = None) -> bool:
        loop = self._loop
        if loop is None or self._closed:
            return False
        key = str(question_id) if question_id is not None else None
        if threading.get_ident() == self._loop_thread:
            return self._cancel_active(key)
        elif loop.is_running():
            loop.call_soon_threadsafe(self._cancel_active, key)
            return True
        return False

    def _cancel_active(self, question_id: str | None) -> bool:
        active = self._active
        if active is None:
            return False
        if (
            question_id is not None
            and str(active.answer_input.question.question_id) != question_id
        ):
            return False
        self._finish_aborted(active, "cancelled")
        return True

    def regenerate(
        self,
        style: _Style = "same",
        question_id: str | int | None = None,
    ) -> bool:
        if style not in {"same", "shorter", "longer"}:
            raise ValueError(f"Unsupported regeneration style: {style}")
        with self._state_lock:
            answer_input = (
                self._question_inputs.get(str(question_id))
                if question_id is not None
                else self._last_input
            )
            loop = self._loop
            if answer_input is None or loop is None or self._closed:
                return False
            regenerated = _AnswerInput(
                question=answer_input.question,
                history=answer_input.history,
                documents=self._documents,
                prompt=self.prompts,
                received_at=self._clock(),
            )
        if threading.get_ident() == self._loop_thread:
            self._accept_question(regenerated, style)
        elif loop.is_running():
            loop.call_soon_threadsafe(self._accept_question, regenerated, style)
        else:
            return False
        return True

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.bus.unsubscribe(QuestionDetected, self._on_question)
        self._abort_active("cancelled")
        await self.drain()
        await self.client.close()
        if self._started:
            self.bus.publish(StatusChanged("llm", "stopped", ""))
