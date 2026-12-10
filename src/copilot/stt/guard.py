"""Pure acceptance checks for local Whisper results."""

import unicodedata

from ..vad import Utterance


MIN_SPEECH_SPAN_S = 0.4
MAX_NO_SPEECH_PROBABILITY = 0.6
HALLUCINATION_BLOCKLIST = frozenset(
    {
        "thanks for watching",
        "napisy stworzone przez społeczność amara.org",
        "продолжение следует",
        "субтитры сделал dimatorzok",
        "дякую за перегляд",
    }
)


def speech_span_drop_reason(utterance: Utterance) -> str | None:
    if utterance.speech_duration_s < MIN_SPEECH_SPAN_S:
        return "speech span under 0.4 seconds"
    return None


def normalize_text(text: str) -> str:
    return " ".join(text.split())


def drop_reason(
    utterance: Utterance,
    text: str,
    no_speech_probabilities: list[float],
) -> str | None:
    """Return the reason to discard a candidate, or None to accept it."""
    reason = speech_span_drop_reason(utterance)
    if reason is not None:
        return reason

    normalized = normalize_text(text)
    if not normalized or all(
        character.isspace()
        or unicodedata.category(character).startswith("P")
        for character in normalized
    ):
        return "empty or punctuation-only transcription"

    if no_speech_probabilities and all(
        probability > MAX_NO_SPEECH_PROBABILITY
        for probability in no_speech_probabilities
    ):
        return "all segments have high no-speech probability"

    if normalized.casefold() in HALLUCINATION_BLOCKLIST:
        return "transcription matched the hallucination blocklist"
    return None
