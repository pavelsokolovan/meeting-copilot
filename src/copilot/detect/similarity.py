"""Text similarity helpers used to suppress duplicate in-flight questions."""

import re
import unicodedata


DUPLICATE_JACCARD = 0.6
_WORD_PATTERN = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)


def normalize(text: str) -> frozenset[str]:
    """Return case-insensitive word tokens with punctuation removed."""
    normalized = unicodedata.normalize("NFC", text).casefold()
    return frozenset(_WORD_PATTERN.findall(normalized))


def is_clearly_different(a: str, b: str) -> bool:
    """Return whether two texts fall below the configured duplicate threshold."""
    left = normalize(a)
    right = normalize(b)
    if not left or not right:
        return left != right
    similarity = len(left & right) / len(left | right)
    return similarity < DUPLICATE_JACCARD
