"""Typed in-process event contracts."""

from dataclasses import dataclass
from typing import Literal


QuestionReason = Literal["punctuation", "keyword", "manual", "all"]


@dataclass(frozen=True, slots=True)
class AudioLevel:
    rms: float


@dataclass(frozen=True, slots=True)
class TranscriptPartial:
    text: str
    lang: str
    t: float


@dataclass(frozen=True, slots=True)
class TranscriptFinal:
    text: str
    lang: str
    t_start: float
    t_end: float


@dataclass(frozen=True, slots=True)
class QuestionDetected:
    text: str
    reason: QuestionReason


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
class StatusChanged:
    component: str
    state: str
    detail: str


@dataclass(frozen=True, slots=True)
class ErrorEvent:
    component: str
    message: str
    recoverable: bool
