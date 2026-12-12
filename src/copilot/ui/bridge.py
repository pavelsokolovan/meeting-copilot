"""Qt signal bridge for the synchronous core EventBus."""

from __future__ import annotations

from time import perf_counter

from PySide6.QtCore import QObject, Signal

from ..event_bus import EventBus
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


class QtEventBridge(QObject):
    audio_level = Signal(object)
    transcript_partial = Signal(object)
    transcript_final = Signal(object)
    turn_committed = Signal(object)
    question_detected = Signal(object)
    answer_skipped = Signal(object)
    manual_ask_rejected = Signal(object)
    session_cleared = Signal()
    answer_started = Signal(object)
    answer_delta = Signal(object, float)
    answer_done = Signal(object)
    answer_aborted = Signal(object)
    status_changed = Signal(object, object)
    error_event = Signal(object)

    def __init__(self, bus: EventBus, runtime, parent=None) -> None:
        super().__init__(parent)
        self.bus = bus
        self.runtime = runtime
        self._subscriptions = [
            (AudioLevel, self._audio_level),
            (TranscriptPartial, self._transcript_partial),
            (TranscriptFinal, self._transcript_final),
            (TurnCommitted, self._turn_committed),
            (QuestionDetected, self._question_detected),
            (AnswerSkipped, self._answer_skipped),
            (ManualAskRejected, self._manual_ask_rejected),
            (SessionCleared, self._session_cleared),
            (AnswerStarted, self._answer_started),
            (AnswerDelta, self._answer_delta),
            (AnswerDone, self._answer_done),
            (AnswerAborted, self._answer_aborted),
            (StatusChanged, self._status_changed),
            (ErrorEvent, self._error_event),
        ]
        for event_type, handler in self._subscriptions:
            bus.subscribe(event_type, handler)

    def _audio_level(self, event: AudioLevel) -> None:
        self.audio_level.emit(event)

    def _transcript_partial(self, event: TranscriptPartial) -> None:
        self.transcript_partial.emit(event)

    def _transcript_final(self, event: TranscriptFinal) -> None:
        self.transcript_final.emit(event)

    def _turn_committed(self, event: TurnCommitted) -> None:
        self.turn_committed.emit(event)

    def _question_detected(self, event: QuestionDetected) -> None:
        self.question_detected.emit(event)

    def _answer_skipped(self, event: AnswerSkipped) -> None:
        self.answer_skipped.emit(event)

    def _manual_ask_rejected(self, event: ManualAskRejected) -> None:
        self.manual_ask_rejected.emit(event)

    def _session_cleared(self, event: SessionCleared) -> None:
        self.session_cleared.emit()

    def _answer_started(self, event: AnswerStarted) -> None:
        self.answer_started.emit(event)

    def _answer_delta(self, event: AnswerDelta) -> None:
        self.answer_delta.emit(event, perf_counter())

    def _answer_done(self, event: AnswerDone) -> None:
        self.answer_done.emit(event)

    def _answer_aborted(self, event: AnswerAborted) -> None:
        self.answer_aborted.emit(event)

    def _status_changed(self, event: StatusChanged) -> None:
        backend = self.runtime.active_backend() if event.component == "stt" else None
        self.status_changed.emit(event, backend)

    def _error_event(self, event: ErrorEvent) -> None:
        self.error_event.emit(event)

    def close(self) -> None:
        for event_type, handler in self._subscriptions:
            self.bus.unsubscribe(event_type, handler)
        self._subscriptions.clear()
