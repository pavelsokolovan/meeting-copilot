"""Typed in-process event contracts."""

from dataclasses import dataclass
from typing import Literal


QuestionReason = Literal["punctuation", "keyword", "manual", "all", "llm_gate"]


@dataclass(frozen=True, slots=True)
class AudioLevel:
    """Audio RMS normalized to the inclusive 0.0–1.0 PCM16 range."""

    rms: float


@dataclass(frozen=True, slots=True)
class TranscriptPartial:
    """Partial text; t is the end of audio covered by the result, in seconds."""

    text: str
    lang: str
    t: float


@dataclass(frozen=True, slots=True)
class TranscriptFinal:
    """Final transcript timestamps are stream seconds from STT start.

    They exclude VAD pre-roll and trailing silence; they are not wall-clock
    timestamps.
    """

    text: str
    lang: str
    t_start: float
    t_end: float
    speech_end_mono: float | None = None
    final_mono: float | None = None


@dataclass(frozen=True, slots=True)
class QuestionDetected:
    """A detected turn; t_start/t_end use the TranscriptFinal stream clock."""

    text: str
    reason: QuestionReason
    question_id: int = 0
    turn_id: int = 0
    t_start: float = 0.0
    t_end: float = 0.0
    lang: str = ""
    exclude_turn_ids: tuple[int, ...] = ()
    speech_end_mono: float | None = None
    final_mono: float | None = None


@dataclass(frozen=True, slots=True)
class ManualAskRejected:
    reason: Literal["no_turn", "no_them_turn", "empty_text", "not_running"]


@dataclass(frozen=True, slots=True)
class SessionCleared:
    """The active session's in-memory conversation data was cleared."""


@dataclass(frozen=True, slots=True)
class TurnCommitted:
    turn_id: int
    text: str
    lang: str
    t_start: float
    t_end: float
    outcome: Literal["question", "unclear", "dropped", "manual", "voice"]
    speaker: Literal["THEM", "ME"] = "THEM"


@dataclass(frozen=True, slots=True)
class AnswerSkipped:
    turn_id: int
    reason: str = "not_a_question"


@dataclass(frozen=True, slots=True)
class AnswerStarted:
    question_id: str


@dataclass(frozen=True, slots=True)
class AnswerDelta:
    question_id: str
    text: str


@dataclass(frozen=True, slots=True)
class AnswerDone:
    question_id: str
    timings: dict[str, float]


@dataclass(frozen=True, slots=True)
class AnswerAborted:
    question_id: str
    reason: Literal["superseded", "cancelled", "failed", "refused"]


@dataclass(frozen=True, slots=True)
class AnswerPainted:
    question_id: str
    t: float


@dataclass(frozen=True, slots=True)
class StatusChanged:
    component: str
    state: str
    detail: str


@dataclass(frozen=True, slots=True)
class ErrorEvent:
    component: str
    message: str
    recoverable: bool
