"""Pure, language-specific question classification."""

from dataclasses import dataclass
import re
import unicodedata
from typing import Literal

from .lexicon import AUX_FOLLOWERS, AUXILIARIES, FILLERS, INITIAL, PHRASES


QuestionRule = Literal["punctuation", "keyword", "all"]
ANSWER_ALL_MIN_WORDS = 4
_SUPPORTED_LANGUAGES = frozenset({"pl", "en", "ru", "uk"})
_CLOSING_MARKS = "\"'”’»)]}"
_WORD_PATTERN = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)
_SENTENCE_END = re.compile(r"[.!?…]+[\"'”’»)\]}]*(?=\s|$)")


@dataclass(frozen=True, slots=True)
class Classification:
    reason: QuestionRule


def _normalized(text: str) -> str:
    return " ".join(
        unicodedata.normalize("NFC", text).replace("？", "?").casefold().split()
    )


def _words(text: str) -> list[str]:
    return _WORD_PATTERN.findall(_normalized(text))


def has_words(text: str) -> bool:
    """Return whether text contains at least one Unicode word token."""
    return bool(_words(text))


def ends_with_question_mark(text: str) -> bool:
    terminal = text.rstrip()
    while terminal and terminal[-1] in _CLOSING_MARKS:
        terminal = terminal[:-1].rstrip()
    return bool(re.search(r"\?[.!?…]*$", terminal))


def _sentences(text: str) -> list[str]:
    sentences: list[str] = []
    start = 0
    for match in _SENTENCE_END.finditer(text):
        sentences.append(text[start : match.end()].strip())
        start = match.end()
    if start < len(text):
        sentences.append(text[start:].strip())
    return [sentence for sentence in sentences if sentence]


def _contains_phrase(words: list[str], phrase: tuple[str, ...]) -> bool:
    width = len(phrase)
    return any(
        tuple(words[index : index + width]) == phrase
        for index in range(len(words) - width + 1)
    )


def _keyword_match(sentence: str, lang: str) -> bool:
    words = _words(sentence)
    first = 0
    while first < len(words) and words[first] in FILLERS[lang]:
        first += 1

    if first < len(words):
        initial = words[first]
        if initial in INITIAL[lang]:
            return True
        if (
            lang == "en"
            and initial in AUXILIARIES
            and first + 1 < len(words)
            and words[first + 1] in AUX_FOLLOWERS
        ):
            return True

    return any(_contains_phrase(words, phrase) for phrase in PHRASES[lang])


def classify(text: str, lang: str, mode: str) -> Classification | None:
    """Classify a finalized turn without I/O or side effects."""
    if lang not in _SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported language: {lang}")
    if mode not in {"questions", "answer_all"}:
        raise ValueError(f"Unsupported detection mode: {mode}")

    normalized = _normalized(text)
    if not has_words(normalized):
        return None

    sentences = _sentences(normalized)
    if any(ends_with_question_mark(sentence) for sentence in sentences):
        return Classification("punctuation")
    if any(_keyword_match(sentence, lang) for sentence in sentences):
        return Classification("keyword")
    if mode == "answer_all" and len(_words(normalized)) >= ANSWER_ALL_MIN_WORDS:
        return Classification("all")
    return None
