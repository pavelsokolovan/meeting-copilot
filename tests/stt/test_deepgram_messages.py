from copilot.events import TranscriptFinal, TranscriptPartial
from copilot.stt.deepgram_messages import DeepgramUtterance, normalize_text


def results(
    text,
    *,
    final=False,
    speech_final=False,
    start=1.0,
    duration=0.5,
    languages=(),
):
    return {
        "type": "Results",
        "start": start,
        "duration": duration,
        "is_final": final,
        "speech_final": speech_final,
        "channel": {
            "alternatives": [
                {
                    "transcript": text,
                    "words": [
                        {"language": language} for language in languages
                    ],
                }
            ]
        },
    }


def test_partial_replaces_buffer_and_interim():
    utterance = DeepgramUtterance("en")
    partial, final = utterance.process(results("hello", start=2.0, duration=0.4))
    assert partial == TranscriptPartial("hello", "en", 2.4)
    assert final is None


def test_segments_merge_and_speech_final_emits_once():
    utterance = DeepgramUtterance("pl")
    utterance.process(results("Dzien", final=True, start=1.0, duration=0.5))
    partial, final = utterance.process(results("dobry", final=True, speech_final=True, start=1.5, duration=0.5))
    assert partial is None
    assert final == TranscriptFinal("Dzien dobry", "pl", 1.0, 2.0)
    assert utterance.process({"type": "UtteranceEnd"}) == (None, None)


def test_empty_speech_final_emits_existing_buffer():
    utterance = DeepgramUtterance("ru")
    utterance.process(results("Привет", final=True, start=1.0, duration=0.5))
    _, final = utterance.process(results("", final=True, speech_final=True, start=1.5, duration=0.5))
    assert final.text == "Привет"


def test_15_second_cap_emits_buffer():
    utterance = DeepgramUtterance("uk")
    utterance.process(results("перший", final=True, start=1.0, duration=0.5))
    _, final = utterance.process(results("останній", final=True, start=16.0, duration=0.5))
    assert final is not None
    assert final.text == "перший останній"


def test_normalize_whitespace_and_empty_text():
    assert normalize_text("  Dzień  dobry \n") == "Dzień dobry"


def test_auto_detect_uses_majority_language_across_segments():
    utterance = DeepgramUtterance("en", auto_detect=True)
    utterance.process(
        results("добрый", final=True, languages=("ru", "uk"))
    )
    _, final = utterance.process(
        results(
            "ранок",
            final=True,
            speech_final=True,
            languages=("uk", "uk"),
        )
    )

    assert final.lang == "uk"
    assert utterance.last_language == "uk"


def test_auto_detect_unsupported_or_missing_words_keep_last_language():
    utterance = DeepgramUtterance("en", auto_detect=True)
    _, final = utterance.process(
        results(
            "guten tag",
            final=True,
            speech_final=True,
            languages=("de", "de"),
        )
    )
    assert final.lang == "en"

    _, final = utterance.process(
        results("привіт", final=True, speech_final=True)
    )
    assert final.lang == "en"


def test_manual_mode_ignores_word_languages():
    utterance = DeepgramUtterance("pl")
    _, final = utterance.process(
        results(
            "hello",
            final=True,
            speech_final=True,
            languages=("en", "en"),
        )
    )

    assert final.lang == "pl"
