"""Pure conversion of Deepgram streaming messages into transcript actions."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

from ..events import TranscriptFinal, TranscriptPartial


_WHITESPACE = re.compile(r"\s+")
_SUPPORTED_LANGUAGES = frozenset({"pl", "en", "ru", "uk"})


def normalize_text(text: str) -> str:
    return _WHITESPACE.sub(" ", text or "").strip()


@dataclass(slots=True)
class FinalizedSegment:
    text: str
    t_start: float
    t_end: float
    language_counts: Counter[str] = field(default_factory=Counter)


@dataclass
class DeepgramUtterance:
    language: str
    auto_detect: bool = False
    last_language: str = field(init=False)
    segments: list[FinalizedSegment] = field(default_factory=list)
    map_frame_time: object = None

    def __post_init__(self) -> None:
        self.last_language = self.language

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
        language = self.language
        if self.auto_detect:
            language = self._majority_language(
                sum(
                    (segment.language_counts for segment in self.segments),
                    Counter(),
                )
            )
            self.last_language = language
        event = TranscriptFinal(
            text=text,
            lang=language,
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
            language = self.language
            if self.auto_detect:
                counts = sum(
                    (segment.language_counts for segment in self.segments),
                    Counter(),
                )
                counts.update(_word_language_counts(alternative))
                language = self._majority_language(counts)
            return TranscriptPartial(combined, language, covered_end), None

        if text:
            result_start, result_end = _result_times(message)
            if result_end <= result_start:
                result_start, result_end = _result_times_from_words(alternative)
            self.segments.append(
                FinalizedSegment(
                    text,
                    result_start,
                    result_end,
                    _word_language_counts(alternative)
                    if self.auto_detect
                    else Counter(),
                )
            )

        final = None
        if speech_final:
            final = self.emit_final()
        elif self.span() >= 15.0:
            final = self.emit_final()
        return None, final

    def _majority_language(self, counts: Counter[str]) -> str:
        supported = [
            (language, count)
            for language, count in counts.items()
            if language in _SUPPORTED_LANGUAGES and count > 0
        ]
        if not supported:
            return self.last_language
        return max(supported, key=lambda item: item[1])[0]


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


def _word_language_counts(alternative: dict) -> Counter[str]:
    counts: Counter[str] = Counter()
    for word in alternative.get("words") or []:
        language = word.get("language")
        if language in _SUPPORTED_LANGUAGES:
            counts[language] += 1
    return counts


def process_deepgram_message(
    utterance: DeepgramUtterance,
    message: dict,
) -> tuple[TranscriptPartial | None, TranscriptFinal | None]:
    return utterance.process(message)

