"""Pure conversion of Deepgram streaming messages into transcript actions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from ..events import TranscriptFinal, TranscriptPartial


_WHITESPACE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    return _WHITESPACE.sub(" ", text or "").strip()


@dataclass(slots=True)
class FinalizedSegment:
    text: str
    t_start: float
    t_end: float


@dataclass
class DeepgramUtterance:
    language: str
    segments: list[FinalizedSegment] = field(default_factory=list)
    map_frame_time: object = None

    def clear(self) -> None:
        self.segments.clear()

    def span(self) -> float:
        if not self.segments:
            return 0.0
        return max(segment.t_end for segment in self.segments) - min(
            segment.t_start for segment in self.segments
        )

    def emit_final(self) -> TranscriptFinal | None:
        if not self.segments:
            return None
        text = normalize_text(" ".join(segment.text for segment in self.segments))
        if not text:
            self.clear()
            return None
        event = TranscriptFinal(
            text=text,
            lang=self.language,
            t_start=min(segment.t_start for segment in self.segments),
            t_end=max(segment.t_end for segment in self.segments),
        )
        self.clear()
        return event

    def process(self, message: dict) -> tuple[TranscriptPartial | None, TranscriptFinal | None]:
        if message.get("type") == "UtteranceEnd":
            return None, self.emit_final()
        if message.get("type") != "Results":
            return None, None

        channel = message.get("channel") or {}
        alternatives = channel.get("alternatives") or []
        if not alternatives:
            return None, None
        alternative = alternatives[0]
        text = normalize_text(alternative.get("transcript") or "")
        is_final = bool(message.get("is_final"))
        speech_final = bool(message.get("speech_final"))

        if not is_final:
            if not text:
                return None, None
            covered_end = _result_end(message)
            buffer_text = normalize_text(" ".join(
                segment.text for segment in self.segments
            ))
            combined = normalize_text(f"{buffer_text} {text}")
            if not combined:
                return None, None
            return TranscriptPartial(combined, self.language, covered_end), None

        if text:
            result_start, result_end = _result_times(message)
            if result_end <= result_start:
                result_start, result_end = _result_times_from_words(alternative)
            self.segments.append(FinalizedSegment(text, result_start, result_end))

        final = None
        if speech_final:
            final = self.emit_final()
        elif self.span() >= 15.0:
            final = self.emit_final()
        return None, final


def _result_times(message: dict) -> tuple[float, float]:
    start = float(message.get("start", 0.0) or 0.0)
    duration = float(message.get("duration", 0.0) or 0.0)
    return start, start + duration


def _result_end(message: dict) -> float:
    start, end = _result_times(message)
    if end > start:
        return end
    alternative = ((message.get("channel") or {}).get("alternatives") or [{}])[0]
    _, word_end = _result_times_from_words(alternative)
    return word_end


def _result_times_from_words(alternative: dict) -> tuple[float, float]:
    words = alternative.get("words") or []
    if not words:
        return 0.0, 0.0
    starts = [float(word["start"]) for word in words if "start" in word]
    ends = [float(word["end"]) for word in words if "end" in word]
    return (
        min(starts) if starts else 0.0,
        max(ends) if ends else 0.0,
    )


def process_deepgram_message(
    utterance: DeepgramUtterance,
    message: dict,
) -> tuple[TranscriptPartial | None, TranscriptFinal | None]:
    return utterance.process(message)

