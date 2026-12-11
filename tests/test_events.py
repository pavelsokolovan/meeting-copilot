from copilot.events import (
    AnswerAborted,
    AnswerDone,
    AudioLevel,
    QuestionDetected,
    TranscriptFinal,
)


def test_event_dataclasses_can_be_instantiated():
    assert AudioLevel(rms=0.25).rms == 0.25
    assert TranscriptFinal("hello", "en", 1.0, 2.5).t_end == 2.5
    assert QuestionDetected("What is the timeline?", "keyword").reason == "keyword"
    assert AnswerDone("q1", {"model": 0.4, "total": 1.2}).timings["total"] == 1.2
    assert AnswerAborted("q1", "failed").reason == "failed"
