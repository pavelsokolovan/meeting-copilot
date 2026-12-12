from copilot.events import (
    AnswerDelta,
    AnswerDone,
    AnswerStarted,
    AudioLevel,
    ErrorEvent,
    QuestionDetected,
    StatusChanged,
    TranscriptFinal,
    TranscriptPartial,
)
from copilot.ui.viewmodel import OverlayViewModel


def test_partial_is_replaced_and_final_transcript_is_bounded():
    model = OverlayViewModel()
    model.apply(TranscriptPartial("first part", "en", 1))
    model.apply(TranscriptPartial("replacement", "en", 2))
    model.apply(TranscriptFinal("complete", "en", 0, 1))

    assert model.state.partial == ""
    assert model.state.heard == ["complete"]


def test_question_answer_timing_and_transient_error_reduction():
    model = OverlayViewModel()
    model.apply(QuestionDetected("What next?", "punctuation", question_id=8))
    model.apply(AnswerStarted("8"))
    model.apply(AnswerDelta("8", "Proceed."))
    model.apply(AnswerDone("8", {"first_token_s": 0.2, "total_s": 0.8}))

    assert model.state.question_reason == "?"
    assert model.state.answer == "Proceed."
    assert model.state.timing_text == "First token 0.20s · total 0.80s"

    model.apply(ErrorEvent("ui", "temporary", True), now=10)
    assert model.state.error == "temporary"
    model.tick(now=18)
    assert model.state.error == ""


def test_session_start_clears_old_content_and_no_audio_warning_uses_20_seconds():
    model = OverlayViewModel()
    model.apply(TranscriptFinal("old text", "en", 0, 1))
    model.apply(StatusChanged("session", "starting", ""), now=0)
    model.apply(StatusChanged("session", "listening", ""), now=0)
    model.apply(AudioLevel(0.0), now=0)
    model.tick(now=19.9)
    assert not model.state.no_audio_warning
    model.tick(now=20)

    assert model.state.heard == []
    assert model.state.no_audio_warning


def test_keeps_three_questions_and_selects_their_individual_answers():
    model = OverlayViewModel()
    for question_id in range(1, 5):
        model.apply(
            QuestionDetected(
                f"Question {question_id}?",
                "punctuation",
                question_id=question_id,
            )
        )
        model.apply(AnswerStarted(str(question_id)))
        model.apply(AnswerDelta(str(question_id), f"Answer {question_id}"))
        model.apply(
            AnswerDone(
                str(question_id),
                {"first_token_s": 0.1, "total_s": 0.2},
            )
        )

    assert [card.question_id for card in model.state.questions] == ["2", "3", "4"]
    assert model.state.answer == "Answer 4"
    assert model.select_question("2")
    assert model.state.question == "Question 2?"
    assert model.state.answer == "Answer 2"
    assert not model.select_question("1")
