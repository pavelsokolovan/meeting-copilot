from copilot.events import TranscriptFinal, TranscriptPartial
from copilot.stt.deepgram_messages import DeepgramUtterance, normalize_text


def results(text, *, final=False, speech_final=False, start=1.0, duration=0.5):
    return {
        "type": "Results",
        "start": start,
        "duration": duration,
        "is_final": final,
        "speech_final": speech_final,
        "channel": {"alternatives": [{"transcript": text}]},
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
