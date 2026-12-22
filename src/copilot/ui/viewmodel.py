"""Pure-Python reduction of application events into overlay display state."""

from __future__ import annotations

from dataclasses import dataclass, field
import time

from ..events import (
    AnswerAborted,
    AnswerDelta,
    AnswerDone,
    AnswerSkipped,
    AnswerStarted,
    AudioLevel,
    ErrorEvent,
    ManualAskRejected,
    QuestionDetected,
    SessionCleared,
    StatusChanged,
    TranscriptFinal,
    TranscriptPartial,
    TurnCommitted,
)


_REASONS = {
    "punctuation": "?",
    "keyword": "keyword",
    "all": "all",
    "llm_gate": "AI-checked",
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
class TurnRow:
    turn_id: int
    text: str
    lang: str
    outcome: str
    status: str
    question_id: str | None = None
    answer: str = ""
    reason: str = ""
    t_start: float = 0.0
    t_end: float = 0.0
    speaker: str = "THEM"


class TurnListModel:
    """Keep stable transcript rows and manual-ask state without Qt."""

    def __init__(self, retain_turns: int = 20) -> None:
        if retain_turns < 1:
            raise ValueError("retain_turns must be at least one")
        self.retain_turns = retain_turns
        self.rows: list[TurnRow] = []
        self.question_turns: dict[str, int] = {}
        self.skipped_turn_ids: set[int] = set()
        self.hovered = False
        self.scrolled_up = False
        self.new_count = 0
        self.selection: tuple[str, tuple[int, ...], str] = ("", (), "en")

    def apply(self, event: object) -> None:
        if isinstance(event, TurnCommitted):
            row = self._find(event.turn_id)
            status = (
                "not_answered"
                if event.turn_id in self.skipped_turn_ids
                else {
                    "question": "question",
                    "unclear": "unclear",
                    "dropped": "not_answered",
                    "manual": "manual",
                    "voice": "not_answered",
                }[event.outcome]
            )
            if row is None:
                row = TurnRow(
                    event.turn_id,
                    event.text,
                    event.lang,
                    event.outcome,
                    status,
                    t_start=event.t_start,
                    t_end=event.t_end,
                    speaker=event.speaker,
                )
                self.rows.append(row)
            else:
                row.text = event.text
                row.lang = event.lang
                row.outcome = event.outcome
                row.t_start = event.t_start
                row.t_end = event.t_end
                row.speaker = event.speaker
                if row.status not in {"answering", "answered"}:
                    row.status = status
            self.rows.sort(key=lambda item: item.turn_id)
            if self.hovered or self.scrolled_up:
                self.new_count += 1
            self._trim()
        elif isinstance(event, QuestionDetected):
            row = self._find(event.turn_id)
            if row is None:
                row = TurnRow(
                    event.turn_id,
                    event.text,
                    event.lang,
                    "manual" if event.reason == "manual" else "question",
                    "manual" if event.reason == "manual" else "question",
                    t_start=event.t_start,
                    t_end=event.t_end,
                )
                self.rows.append(row)
                self.rows.sort(key=lambda item: item.turn_id)
                self._trim()
            row.question_id = str(event.question_id)
            row.reason = event.reason
            if event.turn_id in self.skipped_turn_ids:
                row.status = "not_answered"
            self.question_turns[str(event.question_id)] = event.turn_id
        elif isinstance(event, AnswerStarted):
            row = self._row_for_question(event.question_id)
            if row is not None:
                row.status = "answering"
                row.answer = ""
        elif isinstance(event, AnswerDelta):
            row = self._row_for_question(event.question_id)
            if row is not None:
                row.answer += event.text
        elif isinstance(event, AnswerDone):
            row = self._row_for_question(event.question_id)
            if row is not None:
                row.status = "answered"
        elif isinstance(event, AnswerSkipped):
            self.skipped_turn_ids.add(event.turn_id)
            row = self._find(event.turn_id)
            if row is not None:
                row.status = "not_answered"
        elif isinstance(event, AnswerAborted):
            row = self._row_for_question(event.question_id)
            if row is not None:
                if event.reason == "superseded":
                    row.status = "superseded"
                else:
                    row.status = "aborted"

    def set_hovered(self, hovered: bool) -> None:
        self.hovered = hovered

    def set_scrolled_up(self, scrolled_up: bool) -> None:
        self.scrolled_up = scrolled_up

    def scroll_to_latest(self) -> None:
        self.scrolled_up = False
        self.new_count = 0

    def set_selection(
        self,
        text: str,
        source_turn_ids: tuple[int, ...],
        lang: str,
    ) -> None:
        self.selection = (text, tuple(source_turn_ids), lang)

    def ids_with_previous(self, turn_id: int, previous_count: int) -> tuple[int, ...]:
        if previous_count < 0:
            raise ValueError("previous_count must be non-negative")
        index = next(
            (i for i, row in enumerate(self.rows) if row.turn_id == turn_id),
            None,
        )
        if index is None:
            return ()
        start = max(0, index - previous_count)
        return tuple(row.turn_id for row in self.rows[start:index + 1])

    def _find(self, turn_id: int) -> TurnRow | None:
        return next((row for row in self.rows if row.turn_id == turn_id), None)

    def _row_for_question(self, question_id: str) -> TurnRow | None:
        turn_id = self.question_turns.get(str(question_id))
        return self._find(turn_id) if turn_id is not None else None

    def _trim(self) -> None:
        if len(self.rows) > self.retain_turns:
            removed = self.rows[:-self.retain_turns]
            self.rows = self.rows[-self.retain_turns:]
            removed_ids = {row.turn_id for row in removed}
            self.skipped_turn_ids.difference_update(removed_ids)
            self.question_turns = {
                question_id: turn_id
                for question_id, turn_id in self.question_turns.items()
                if turn_id not in removed_ids
            }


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
    question_card: QuestionCard | None = None
    selected_question_id: str | None = None
    answer: str = ""
    answer_question_id: str | None = None
    answer_active: bool = False
    llm_enabled: bool = False
    timing_text: str = ""
    error: str = ""
    error_persistent: bool = False
    manual_notice: str = ""
    level: float = 0.0
    voice_state: str = "idle"
    voice_notice: str = ""
    no_audio_warning: bool = False
    can_force_answer: bool = False
    last_question: bool = False
    transcript_state: str = "off"
    transcript_path: str = ""
    transcript_error: str = ""
    mic_mode: str = "hold"
    mic_state: str = "muted"
    mic_notice: str = ""
    _low_level_since: float | None = field(default=None, repr=False)
    _transient_until: float | None = field(default=None, repr=False)
    _error_component: str | None = field(default=None, repr=False)
    _voice_notice_until: float | None = field(default=None, repr=False)


class OverlayViewModel:
    """Translate events and time-based conditions without importing Qt."""

    def __init__(
        self,
        *,
        configured_backend: str = "auto",
        retain_turns: int = 20,
        auto_answer: bool = True,
    ) -> None:
        self.configured_backend = configured_backend
        self.auto_answer = auto_answer
        self.state = ViewState()
        self.turn_list = TurnListModel(retain_turns)

    def apply(
        self,
        event: object,
        *,
        active_backend: str | None = None,
        now: float | None = None,
    ) -> ViewState:
        current_time = time.monotonic() if now is None else now
        state = self.state
        self.turn_list.apply(event)
        if isinstance(event, SessionCleared):
            self._clear_session_content()
        elif isinstance(event, ManualAskRejected):
            state.manual_notice = {
                "no_turn": "Nothing to answer yet.",
                "no_them_turn": "Select transcript speech to ask.",
                "empty_text": "Enter or select some text.",
                "not_running": "Start listening before asking.",
            }[event.reason]
            state.error = state.manual_notice
            state._error_component = "manual"
            state._transient_until = current_time + 2.0
        elif isinstance(event, StatusChanged):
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
                    state.transcript_state = "off"
                    state.transcript_path = ""
                    state.transcript_error = ""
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
                    if state._error_component == "stt":
                        state.error = ""
                        state.error_persistent = False
                        state._error_component = None
                        state._transient_until = None
                    if (
                        state.backend == "local"
                        and self.configured_backend != "local"
                    ):
                        state.banner = "Using local STT — higher latency"
                        state.banner_tooltip = event.detail
                    elif state.banner == "Using local STT — higher latency":
                        state.banner = ""
                        state.banner_tooltip = ""
                    if state.session_state == "paused":
                        state.status_text = "Paused"
                    elif state.session_state == "listening":
                        state.status_text = "Listening"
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
            elif event.component == "hotkeys" and event.state == "error":
                state.banner = event.detail
                state.banner_tooltip = event.detail
            elif event.component == "voice":
                state.voice_state = event.state
                if event.state == "idle" and event.detail:
                    state.voice_notice = event.detail
                    state._voice_notice_until = current_time + 2.0
                elif event.state != "idle":
                    state.voice_notice = ""
                    state._voice_notice_until = None
            elif event.component == "transcript":
                state.transcript_state = event.state
                state.transcript_path = event.detail
                if event.state in {"off", "saving"}:
                    state.transcript_error = ""
                    if state._error_component == "transcript":
                        state.error = ""
                        state.error_persistent = False
                        state._error_component = None
                        state._transient_until = None
            elif event.component == "mic":
                if event.state in {"hold", "always"}:
                    state.mic_mode = event.state
                else:
                    state.mic_mode = "always"
                    state.mic_state = event.state
                state.mic_notice = event.detail
        elif isinstance(event, TranscriptPartial):
            state.partial = event.text
        elif isinstance(event, TranscriptFinal):
            state.partial = ""
            if event.text:
                state.heard.append(event.text)
                self._trim_heard()
                state.can_force_answer = True
        elif isinstance(event, QuestionDetected):
            if (
                not self.auto_answer
                and event.reason != "manual"
                and state.answer
                and state.answer_question_id is not None
                and state.answer_question_id != str(event.question_id)
            ):
                return state
            question_id = str(event.question_id)
            card = self._find_question(question_id)
            if card is None:
                card = QuestionCard(
                    question_id,
                    event.text,
                    _REASONS.get(event.reason, event.reason),
                )
                state.question_card = card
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
                if state.question_card is not None:
                    return state
                card = QuestionCard(event.question_id, "", "")
                state.question_card = card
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
                    if event.reason == "cancelled":
                        card.answer += "\n(Cancelled)"
                        card.status = "cancelled"
                    else:
                        message = (
                            state.error
                            if state._error_component == "llm" and state.error
                            else "Claude could not complete the request. "
                            "Please try again."
                        )
                        card.answer = (
                            f"{card.answer}\n\n{message}".strip()
                        )
                        card.status = "failed"
                    card.active = False
                if event.question_id == state.selected_question_id:
                    self._sync_selected()
        elif isinstance(event, AnswerSkipped):
            row = self.turn_list._find(event.turn_id)
            if row is not None:
                row.status = "not_answered"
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
            state._error_component = event.component
            state.error_persistent = not event.recoverable
            state._transient_until = (
                current_time + 8.0 if event.recoverable else None
            )
            if not event.recoverable and event.component != "stt":
                state.session_state = "error"
                state.status_text = "Error"
            if event.component == "transcript":
                state.transcript_state = "error"
                state.transcript_error = event.message
        return state

    def tick(self, *, now: float | None = None) -> ViewState:
        current_time = time.monotonic() if now is None else now
        state = self.state
        if state._transient_until is not None and current_time >= state._transient_until:
            state.error = ""
            state.manual_notice = ""
            state._transient_until = None
        if (
            state.session_state == "listening"
            and state._low_level_since is not None
            and current_time - state._low_level_since >= 20.0
        ):
            state.no_audio_warning = True
        if (
            state._voice_notice_until is not None
            and current_time >= state._voice_notice_until
        ):
            state.voice_notice = ""
            state._voice_notice_until = None
        return state

    def _clear_session_content(self) -> None:
        state = self.state
        state.partial = ""
        state.heard.clear()
        if state.manual_notice and state.error == state.manual_notice:
            state.error = ""
            state._transient_until = None
        state.manual_notice = ""
        state.question = ""
        state.question_reason = ""
        state.question_card = None
        state.selected_question_id = None
        state.answer = ""
        state.answer_question_id = None
        state.answer_active = False
        state.timing_text = ""
        state.can_force_answer = False
        state.last_question = False
        state.voice_state = "idle"
        state.voice_notice = ""
        state._voice_notice_until = None
        self.turn_list.rows.clear()
        self.turn_list.question_turns.clear()
        self.turn_list.skipped_turn_ids.clear()
        self.turn_list.selection = ("", (), "en")
        self.turn_list.scroll_to_latest()

    def _find_question(self, question_id: str) -> QuestionCard | None:
        card = self.state.question_card
        return card if card is not None and card.question_id == str(question_id) else None

    def _sync_selected(self) -> None:
        state = self.state
        card = (
            state.question_card
            if (
                state.question_card is not None
                and state.question_card.question_id == state.selected_question_id
            )
            else None
        )
        if card is None:
            state.question = ""
            state.question_reason = ""
            state.answer = ""
            state.answer_question_id = None
            state.answer_active = False
            state.timing_text = ""
            state.last_question = state.question_card is not None
            return
        state.question = card.text
        state.question_reason = card.reason
        state.answer = card.answer
        state.answer_question_id = card.question_id
        state.answer_active = card.active
        state.timing_text = card.timing_text
        state.last_question = True

    def _trim_heard(self) -> None:
        lines = self.state.heard
        while len(lines) > 8 or sum(map(len, lines)) > 1500:
            lines.pop(0)
