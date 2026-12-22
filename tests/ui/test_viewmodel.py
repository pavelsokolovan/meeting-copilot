import pytest

from copilot.events import (
    AnswerAborted,
    AnswerDelta,
    AnswerDone,
    AnswerSkipped,
    AnswerStarted,
    AudioLevel,
    ErrorEvent,
    QuestionDetected,
    SessionCleared,
    StatusChanged,
    TranscriptFinal,
    TranscriptPartial,
)
from copilot.events import TurnCommitted
from copilot.ui.viewmodel import OverlayViewModel, TurnListModel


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


def test_llm_failure_is_shown_in_answer_card_with_actionable_message():
    model = OverlayViewModel()
    model.apply(QuestionDetected("Question?", "manual", question_id=8))
    model.apply(AnswerStarted("8"))
    model.apply(
        ErrorEvent(
            "llm",
            "Anthropic rejected the API key. Open Settings and replace it.",
            True,
        )
    )
    model.apply(AnswerAborted("8", "failed"))

    assert model.state.answer == (
        "Anthropic rejected the API key. Open Settings and replace it."
    )
    assert "(failed)" not in model.state.answer


def test_auto_answer_off_keeps_answer_visible_when_non_manual_question_appears():
    model = OverlayViewModel(auto_answer=False)
    model.apply(QuestionDetected("First question?", "manual", question_id=1, turn_id=1))
    model.apply(AnswerStarted("1"))
    model.apply(AnswerDelta("1", "First answer"))
    model.apply(AnswerDone("1", {"first_token_s": 0.2, "total_s": 0.8}))

    model.apply(QuestionDetected("Auto question?", "punctuation", question_id=2, turn_id=2))

    assert model.state.question == "First question?"
    assert model.state.answer == "First answer"
    assert model.state.selected_question_id == "1"

    model.apply(QuestionDetected("Manual follow-up?", "manual", question_id=3, turn_id=3))

    assert model.state.question == "Manual follow-up?"
    assert model.state.answer == ""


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


def test_stt_failure_is_visible_until_a_provider_is_ready():
    model = OverlayViewModel()
    model.apply(StatusChanged("session", "listening", ""), now=0)
    model.apply(StatusChanged("stt", "failed", "network error"), now=0)

    assert model.state.status_text == "STT unavailable"
    assert model.state.session_state == "listening"


@pytest.mark.parametrize(
    ("session_state", "status_text"),
    [("listening", "Listening"), ("paused", "Paused")],
)
def test_provider_failure_and_fallback_do_not_end_the_listening_session(
    session_state, status_text,
):
    model = OverlayViewModel()
    model.apply(StatusChanged("session", session_state, ""))
    model.apply(ErrorEvent("stt", "Deepgram connection failed after retries", False))
    model.apply(StatusChanged("stt", "failed", "retry_limit"))
    model.apply(StatusChanged("stt", "switching", "from=deepgram; to=local"))
    model.apply(
        StatusChanged("stt", "ready", "backend=local; reason=network failure"),
        active_backend="local",
    )

    assert model.state.session_state == session_state
    assert model.state.status_text == status_text
    assert model.state.error == ""
    assert not model.state.error_persistent
    assert model.state.banner

    model.apply(
        StatusChanged("stt", "ready", "backend=deepgram; reason=cloud recovered"),
        active_backend="deepgram",
    )
    assert model.state.status_text == status_text
    assert model.state.backend == "deepgram"
    assert model.state.banner == ""


def test_stt_ready_restores_listening_status_after_provider_failure():
    model = OverlayViewModel()
    model.apply(StatusChanged("session", "listening", ""), now=0)
    model.apply(StatusChanged("stt", "failed", "network error"), now=0)
    assert model.state.status_text == "STT unavailable"

    model.apply(
        StatusChanged("stt", "ready", "backend=deepgram"),
        now=0,
        active_backend="deepgram",
    )
    assert model.state.status_text == "Listening"
    assert model.state.backend == "deepgram"


def test_session_clear_removes_transcript_answer_and_selection():
    model = OverlayViewModel()
    model.apply(TranscriptPartial("unfinished", "uk", 1.0))
    model.apply(TurnCommitted(1, "Earlier question?", "uk", 0, 1, "question"))
    model.apply(QuestionDetected("Earlier question?", "manual", 1, 1))
    model.apply(AnswerStarted("1"))
    model.apply(AnswerDelta("1", "An answer"))
    model.turn_list.set_selection("Earlier", (1,), "uk")

    model.apply(SessionCleared())

    assert model.state.partial == ""
    assert model.state.heard == []
    assert model.state.question == ""
    assert model.state.answer == ""
    assert model.state.question_card is None
    assert model.turn_list.rows == []
    assert model.turn_list.selection == ("", (), "en")


def test_transcript_file_status_and_failure_are_visible():
    model = OverlayViewModel()
    model.apply(StatusChanged("transcript", "saving", r"C:\Meetings\call.txt"))
    assert model.state.transcript_state == "saving"
    assert model.state.transcript_path == r"C:\Meetings\call.txt"

    model.apply(ErrorEvent("transcript", "Cannot write the file.", True))
    assert model.state.transcript_state == "error"
    assert model.state.transcript_error == "Cannot write the file."

    model.apply(StatusChanged("transcript", "saving", r"C:\Meetings\call.txt"))
    assert model.state.transcript_state == "saving"
    assert model.state.transcript_error == ""
    assert model.state.error == ""


def test_always_on_microphone_status_is_separate_from_voice():
    model = OverlayViewModel()
    model.apply(StatusChanged("voice", "idle", ""))
    model.apply(StatusChanged("mic", "on", ""))
    model.apply(StatusChanged("mic", "muted", "Mic muted. Click it to unmute."))

    assert model.state.voice_state == "idle"
    assert model.state.mic_mode == "always"
    assert model.state.mic_state == "muted"
    assert model.state.mic_notice == "Mic muted. Click it to unmute."

    model.apply(StatusChanged("mic", "hold", ""))
    assert model.state.mic_mode == "hold"


def test_keeps_only_the_latest_question_and_answer():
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

    assert model.state.question_card.question_id == "4"
    assert model.state.question == "Question 4?"
    assert model.state.answer == "Answer 4"
    model.apply(AnswerDelta("3", "late answer"))
    assert model.state.answer == "Answer 4"


def test_turn_rows_track_skipped_manual_answers_and_retention():
    turns = TurnListModel(retain_turns=2)
    turns.apply(AnswerSkipped(1))
    turns.apply(TurnCommitted(1, "first", "uk", 0, 1, "unclear"))
    turns.apply(TurnCommitted(2, "second", "uk", 1, 2, "question"))
    turns.apply(QuestionDetected("second", "manual", question_id=2, turn_id=2))
    turns.apply(AnswerStarted("2"))
    turns.apply(AnswerDelta("2", "answer"))
    turns.apply(AnswerDone("2", {}))
    turns.apply(TurnCommitted(3, "third", "uk", 2, 3, "manual"))

    assert [(row.turn_id, row.status) for row in turns.rows] == [
        (2, "answered"),
        (3, "manual"),
    ]


def test_selection_and_scroll_state_survive_new_turns():
    turns = TurnListModel()
    turns.apply(TurnCommitted(4, "selected words", "uk", 0, 1, "dropped"))
    turns.set_selection("selected", (4,), "uk")
    turns.set_hovered(True)
    turns.apply(TurnCommitted(5, "new line", "uk", 1, 2, "dropped"))

    assert turns.selection == ("selected", (4,), "uk")
    assert turns.new_count == 1
    turns.set_hovered(False)
    turns.set_scrolled_up(True)
    turns.apply(TurnCommitted(6, "another line", "uk", 2, 3, "dropped"))
    assert turns.new_count == 2
    turns.scroll_to_latest()
    assert turns.new_count == 0
    assert not turns.scrolled_up
    assert turns.ids_with_previous(6, 2) == (4, 5, 6)


def test_asking_an_earlier_question_replaces_the_current_answer():
    model = OverlayViewModel()
    model.apply(QuestionDetected("First question?", "punctuation", 1, 1))
    model.apply(AnswerStarted("1"))
    model.apply(AnswerDelta("1", "First answer"))
    model.apply(QuestionDetected("Second question?", "manual", 2, 2))
    model.apply(AnswerStarted("2"))
    model.apply(AnswerDelta("2", "Second answer"))
    model.apply(QuestionDetected("First question?", "manual", 3, 1))
    model.apply(AnswerStarted("3"))
    model.apply(AnswerDelta("3", "Answer after asking again"))

    assert model.state.question_card.question_id == "3"
    assert model.state.question == "First question?"
    assert model.state.answer == "Answer after asking again"
