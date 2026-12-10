from copilot.detect.similarity import (
    DUPLICATE_JACCARD,
    is_clearly_different,
    normalize,
)


def test_similarity_is_case_and_punctuation_insensitive():
    assert normalize("What, IS the price?") == frozenset({"what", "is", "the", "price"})
    assert not is_clearly_different("What is the price?", "WHAT is, the price!")


def test_similarity_boundary_is_duplicate_at_and_below_threshold():
    # Three shared words over a five-word union is exactly 0.6.
    assert DUPLICATE_JACCARD == 0.6
    assert not is_clearly_different("a b c", "a b c d e")
    assert is_clearly_different("a b", "a b c d e")


def test_empty_inputs_are_deterministic():
    assert normalize("") == frozenset()
    assert not is_clearly_different("", "")
    assert is_clearly_different("", "hello")
