"""Pure-Python reduction of application events into overlay display state."""

from __future__ import annotations

from dataclasses import dataclass, field
import time

from ..events import (
    AnswerAborted,
    AnswerDelta,
    AnswerDone,
    AnswerStarted,
    AudioLevel,
    ErrorEvent,
    QuestionDetected,
    StatusChanged,
    TranscriptFinal,
    TranscriptPartial,
)


_REASONS = {
    "punctuation": "?",
    "keyword": "keyword",
    "all": "all",
    "manual": "manual",
}


@dataclass(slots=True)
class QuestionCard:
    question_id: str
    text: str
    reason: str
    answer: str = ""
    timing_text: str = ""
    status: str = "waiting"
    active: bool = False


@dataclass(slots=True)
class ViewState:
    session_state: str = "idle"
    status_text: str = "Idle"
    backend: str = ""
    banner: str = ""
    banner_tooltip: str = ""
    partial: str = ""
    heard: list[str] = field(default_factory=list)
    question: str = ""
    question_reason: str = ""
    questions: list[QuestionCard] = field(default_factory=list)
    selected_question_id: str | None = None
    answer: str = ""
    answer_question_id: str | None = None
    answer_active: bool = False
    llm_enabled: bool = False
    timing_text: str = ""
    error: str = ""
    error_persistent: bool = False
    level: float = 0.0
    no_audio_warning: bool = False
    can_force_answer: bool = False
    last_question: bool = False
    _low_level_since: float | None = field(default=None, repr=False)
    _transient_until: float | None = field(default=None, repr=False)


class OverlayViewModel:
    """Translate events and time-based conditions without importing Qt."""

    def __init__(self, *, configured_backend: str = "auto") -> None:
        self.configured_backend = configured_backend
        self.state = ViewState()

    def apply(
        self,
        event: object,
        *,
        active_backend: str | None = None,
        now: float | None = None,
    ) -> ViewState:
        current_time = time.monotonic() if now is None else now
        state = self.state
        if isinstance(event, StatusChanged):
            if event.component == "session":
                previous = state.session_state
                state.session_state = event.state
                if event.state == "starting":
                    if previous in {"idle", "error"}:
                        self._clear_session_content()
                    state.error = ""
                    state.error_persistent = False
                    state.banner = ""
                    state.no_audio_warning = False
                    state._low_level_since = None
                    state.llm_enabled = False
                    state.status_text = "Starting…"
                elif event.state == "listening":
                    state.status_text = "Listening"
                    state._low_level_since = current_time
                elif event.state == "paused":
                    state.status_text = "Paused"
                elif event.state == "stopping":
                    state.status_text = "Stopping…"
                elif event.state == "idle":
                    state.status_text = "Idle"
                    state.banner = ""
                    state.no_audio_warning = False
                elif event.state == "error":
                    state.status_text = "Error"
            elif event.component == "stt":
                if event.state == "loading":
                    state.status_text = "Loading model…"
                elif event.state == "connecting":
                    state.status_text = "Connecting to Deepgram…"
                elif event.state == "reconnecting":
                    state.status_text = "Reconnecting…"
                elif event.state == "switching":
                    state.status_text = "Switching STT…"
                elif event.state == "selected":
                    state.backend = active_backend or state.backend
                elif event.state == "ready":
                    state.backend = active_backend or state.backend
                    if (
                        state.backend == "local"
                        and self.configured_backend != "local"
                    ):
                        state.banner = "Using local STT — higher latency"
                        state.banner_tooltip = event.detail
                elif event.state == "failed":
                    state.status_text = "STT unavailable"
            elif event.component == "llm" and event.state == "disabled":
                state.llm_enabled = False
                state.answer = event.detail or "Claude answers are disabled."
                state.status_text = "Transcription only"
            elif event.component == "llm" and event.state == "ready":
                state.llm_enabled = True
            elif event.component == "llm" and event.state == "stopped":
                state.llm_enabled = False
        elif isinstance(event, TranscriptPartial):
            state.partial = event.text
        elif isinstance(event, TranscriptFinal):
            state.partial = ""
            if event.text:
                state.heard.append(event.text)
                self._trim_heard()
                state.can_force_answer = True
        elif isinstance(event, QuestionDetected):
            question_id = str(event.question_id)
            card = self._find_question(question_id)
            if card is None:
                card = QuestionCard(
                    question_id,
                    event.text,
                    _REASONS.get(event.reason, event.reason),
                )
                state.questions.append(card)
                del state.questions[:-3]
            else:
                card.text = event.text
                card.reason = _REASONS.get(event.reason, event.reason)
            state.selected_question_id = question_id
            state.last_question = True
            state.can_force_answer = True
            self._sync_selected()
        elif isinstance(event, AnswerStarted):
            card = self._find_question(event.question_id)
            if card is None:
                card = QuestionCard(event.question_id, "", "")
                state.questions.append(card)
                del state.questions[:-3]
            card.answer = ""
            card.timing_text = ""
            card.status = "answering"
            card.active = True
            state.selected_question_id = event.question_id
            self._sync_selected()
            state.status_text = "Answering…"
        elif isinstance(event, AnswerDelta):
            card = self._find_question(event.question_id)
            if card is not None:
                card.answer += event.text
                if event.question_id == state.selected_question_id:
                    self._sync_selected()
        elif isinstance(event, AnswerDone):
            card = self._find_question(event.question_id)
            if card is not None:
                card.active = False
                card.status = "answered"
                first = event.timings.get("first_token_s", 0.0)
                total = event.timings.get("total_s", 0.0)
                card.timing_text = (
                    f"First token {first:.2f}s · total {total:.2f}s"
                )
                if event.timings.get("truncated", 0.0):
                    card.timing_text += " · cut at max_tokens"
                if event.question_id == state.selected_question_id:
                    self._sync_selected()
                if state.session_state in {"listening", "paused"}:
                    state.status_text = (
                        "Paused" if state.session_state == "paused" else "Listening"
                    )
        elif isinstance(event, AnswerAborted):
            card = self._find_question(event.question_id)
            if card is not None:
                if event.reason == "superseded":
                    card.status = "superseded"
                    card.active = False
                elif event.reason == "refused":
                    card.answer = "Claude declined to answer."
                    card.status = "refused"
                    card.active = False
                else:
                    suffix = "cancelled" if event.reason == "cancelled" else "failed"
                    card.answer += f"\n({suffix})"
                    card.status = suffix
                    card.active = False
                if event.question_id == state.selected_question_id:
                    self._sync_selected()
        elif isinstance(event, AudioLevel):
            state.level = min(1.0, max(0.0, event.rms))
            if state.level >= 0.002:
                state._low_level_since = None
                state.no_audio_warning = False
            elif state.session_state == "listening":
                if state._low_level_since is None:
                    state._low_level_since = current_time
                state.no_audio_warning = (
                    current_time - state._low_level_since >= 20.0
                )
        elif isinstance(event, ErrorEvent):
            if event.recoverable and state.error_persistent:
                return state
            state.error = event.message
            state.error_persistent = not event.recoverable
            state._transient_until = (
                current_time + 8.0 if event.recoverable else None
            )
            if not event.recoverable:
                state.session_state = "error"
                state.status_text = "Error"
        return state

    def tick(self, *, now: float | None = None) -> ViewState:
        current_time = time.monotonic() if now is None else now
        state = self.state
        if state._transient_until is not None and current_time >= state._transient_until:
            state.error = ""
            state._transient_until = None
        if (
            state.session_state == "listening"
            and state._low_level_since is not None
            and current_time - state._low_level_since >= 20.0
        ):
            state.no_audio_warning = True
        return state

    def _clear_session_content(self) -> None:
        state = self.state
        state.partial = ""
        state.heard.clear()
        state.question = ""
        state.question_reason = ""
        state.questions.clear()
        state.selected_question_id = None
        state.answer = ""
        state.answer_question_id = None
        state.answer_active = False
        state.timing_text = ""
        state.can_force_answer = False
        state.last_question = False

    def select_question(self, question_id: str | int) -> bool:
        question_key = str(question_id)
        if self._find_question(question_key) is None:
            return False
        self.state.selected_question_id = question_key
        self._sync_selected()
        return True

    def _find_question(self, question_id: str) -> QuestionCard | None:
        return next(
            (
                question
                for question in self.state.questions
                if question.question_id == str(question_id)
            ),
            None,
        )

    def _sync_selected(self) -> None:
        state = self.state
        card = (
            self._find_question(state.selected_question_id)
            if state.selected_question_id is not None
            else None
        )
        if card is None:
            state.question = ""
            state.question_reason = ""
            state.answer = ""
            state.answer_question_id = None
            state.answer_active = False
            state.timing_text = ""
            state.last_question = bool(state.questions)
            return
        state.question = card.text
        state.question_reason = card.reason
        state.answer = card.answer
        state.answer_question_id = card.question_id
        state.answer_active = card.active
        state.timing_text = card.timing_text
        state.last_question = bool(state.questions)

    def _trim_heard(self) -> None:
        lines = self.state.heard
        while len(lines) > 8 or sum(map(len, lines)) > 1500:
            lines.pop(0)
