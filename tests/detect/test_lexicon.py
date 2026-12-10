from copilot.detect.lexicon import AUX_FOLLOWERS, FILLERS, INITIAL, PHRASES


def test_lexicon_entries_are_normalized_and_unique():
    assert set(INITIAL) == set(FILLERS) == set(PHRASES) == {"pl", "en", "ru", "uk"}
    for language in INITIAL:
        assert INITIAL[language]
        assert FILLERS[language]
        assert len(INITIAL[language]) == len(set(INITIAL[language]))
        for word in INITIAL[language] | FILLERS[language]:
            assert word == word.casefold()
            assert word == word.strip()
        phrases = PHRASES[language]
        assert phrases
        assert len(phrases) == len(set(phrases))
        for phrase in phrases:
            assert phrase
            assert all(word == word.casefold() and word == word.strip() for word in phrase)
    assert AUX_FOLLOWERS
