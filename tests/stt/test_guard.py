from types import SimpleNamespace

import pytest

from copilot.stt.guard import drop_reason, normalize_text
from copilot.vad import Utterance


def utterance(duration=0.5):
    return Utterance(
        pcm16=b"",
        t_start=0.0,
        t_end=duration,
        speech_duration_s=duration,
        speech_end_monotonic=1.0,
        segment_closed_monotonic=1.2,
        frame_count=25,
    )


@pytest.mark.parametrize(
    "text",
    [
        "Thanks for watching",
        "Napisy stworzone przez społeczność Amara.org",
        "Продолжение следует",
        "Субтитры сделал DimaTorzok",
        "Дякую за перегляд",
    ],
)
def test_blocklist_matches_only_whole_normalized_text(text):
    assert drop_reason(utterance(), text, [0.1]) == (
        "transcription matched the hallucination blocklist"
    )
    assert drop_reason(utterance(), f"{text} again", [0.1]) is None


def test_guard_drops_short_empty_punctuation_and_no_speech_results():
    assert "under 0.4" in drop_reason(utterance(0.38), "yes", [0.1])
    assert "empty" in drop_reason(utterance(), " \n ", [])
    assert "punctuation" in drop_reason(utterance(), "—?!", [])
    assert "no-speech" in drop_reason(utterance(), "words", [0.7, 0.61])
    assert drop_reason(utterance(), "words", [0.7, 0.2]) is None


@pytest.mark.parametrize("language", ["pl", "en", "ru", "uk"])
def test_legitimate_replies_are_not_overfiltered(language):
    replies = {
        "pl": "Dziękuję.",
        "en": "Thank you.",
        "ru": "Спасибо.",
        "uk": "Дякую.",
    }
    assert drop_reason(utterance(), replies[language], [0.2]) is None


def test_whitespace_is_normalized_before_blocklist_comparison():
    assert normalize_text("  Thanks \n for\twatching ") == "Thanks for watching"
