import asyncio
import logging

import pytest

from copilot.detect import pipeline as pipeline_module
from copilot.detect.pipeline import TurnAggregator
from copilot.event_bus import EventBus
from copilot.events import (
    ErrorEvent,
    ManualAskRejected,
    QuestionDetected,
    StatusChanged,
    TranscriptFinal,
    TurnCommitted,
)
from copilot.llm.context import ConversationContext


class FakeClock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value


class FakeHandle:
    def __init__(self, when, callback):
        self.when = when
        self.callback = callback
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class FakeScheduler:
    def __init__(self, clock):
        self.clock = clock
        self.handles = []

    def call_later(self, delay_s, fn):
        handle = FakeHandle(self.clock.value + delay_s, fn)
        self.handles.append(handle)
        return handle

    def advance(self, seconds):
        target = self.clock.value + seconds
        while True:
            ready = [
                handle
                for handle in self.handles
                if not handle.cancelled and handle.when <= target
            ]
            if not ready:
                break
            handle = min(ready, key=lambda item: item.when)
            self.clock.value = handle.when
            handle.cancelled = True
            handle.callback()
        self.clock.value = target


def create_aggregator(
    *,
    mode="questions",
    language="en",
    merge_window_s=1.5,
    auto_detect=False,
):
    clock = FakeClock()
    scheduler = FakeScheduler(clock)
    bus = EventBus()
    context = ConversationContext(max_turns=6)
    aggregator = TurnAggregator(
        bus,
        language=language,
        mode=mode,
        merge_window_s=merge_window_s,
        auto_detect=auto_detect,
        context=context,
        clock=clock,
        scheduler=scheduler,
    )
    questions = []
    errors = []
    statuses = []
    bus.subscribe(QuestionDetected, questions.append)
    bus.subscribe(ErrorEvent, errors.append)
    bus.subscribe(StatusChanged, statuses.append)
    aggregator.start()
    return aggregator, bus, context, clock, scheduler, questions, errors, statuses


def final(text, start, end, lang="en"):
    return TranscriptFinal(text, lang, start, end)


@pytest.mark.asyncio
async def test_merge_within_window_and_reschedule_timer():
    aggregator, bus, _, _, scheduler, questions, _, _ = create_aggregator()
    bus.publish(final("Tell me about", 10, 11.5))
    first_timer = scheduler.handles[-1]
    bus.publish(final("your experience with Python", 12.5, 14))

    assert first_timer.cancelled
    scheduler.advance(1.49)
    assert questions == []
    scheduler.advance(0.01)
    assert len(questions) == 1
    assert questions[0].text == "Tell me about your experience with Python"
    assert questions[0].reason == "keyword"
    assert (questions[0].t_start, questions[0].t_end) == (10, 14)
    aggregator.close()


@pytest.mark.asyncio
async def test_gap_beyond_window_and_clock_restart_do_not_merge():
    aggregator, bus, context, _, _, questions, _, _ = create_aggregator()
    bus.publish(final("Our launch is ready", 10, 11))
    bus.publish(final("What changed", 12.6, 13))
    bus.publish(final("Where are we now", 1, 2))
    aggregator.close()

    assert [question.text for question in questions] == [
        "What changed",
        "Where are we now",
    ]
    assert [turn.turn_id for turn in context.history_before(4)] == [1, 2, 3]
    assert [question.turn_id for question in questions] == [2, 3]


@pytest.mark.asyncio
async def test_question_punctuation_flushes_immediately_and_close_is_idempotent():
    aggregator, bus, context, _, scheduler, questions, _, statuses = create_aggregator()
    bus.publish(final("Is that included in the price?", 1, 2))

    assert [question.reason for question in questions] == ["punctuation"]
    assert aggregator.trigger_manual()
    assert questions[-1].reason == "manual"
    aggregator.close()
    aggregator.close()
    assert [turn.turn_id for turn in context.history_before(2)] == [1]
    assert [event.state for event in statuses] == ["ready", "stopped"]


@pytest.mark.asyncio
async def test_non_question_waits_for_window_and_close_flushes_pending_turn():
    aggregator, bus, _, _, scheduler, questions, _, _ = create_aggregator()
    bus.publish(final("Our team is based in Warsaw", 0, 1))
    scheduler.advance(1.49)
    assert questions == []
    scheduler.advance(0.01)
    assert questions == []

    bus.publish(final("What changed", 2.5, 3))
    aggregator.close()
    assert len(questions) == 1
    assert questions[0].text == "What changed"


@pytest.mark.asyncio
async def test_user_turn_keeps_reserved_order_and_never_detects():
    aggregator, bus, context, clock, scheduler, questions, _, _ = create_aggregator()
    committed = []
    bus.subscribe(TurnCommitted, committed.append)
    bus.publish(final("Their pending line", 0, 1))
    turn_id, t_start = aggregator.reserve_user_turn()
    bus.publish(final("Their later line", 1, 2))
    aggregator.commit_user_turn(turn_id, "My reply", "en", t_start, t_start + 0.5)
    scheduler.advance(1.5)

    assert questions == []
    assert [(turn.turn_id, turn.speaker) for turn in context.history_before(10)] == [
        (1, "THEM"),
        (2, "ME"),
        (3, "THEM"),
    ]
    assert [(turn.turn_id, turn.speaker) for turn in committed] == [
        (1, "THEM"),
        (2, "ME"),
        (3, "THEM"),
    ]
    aggregator.close()


@pytest.mark.asyncio
async def test_manual_and_voice_timestamps_are_relative_to_session_start():
    aggregator, _, _, clock, _, _, _, _ = create_aggregator()
    aggregator._origin = 100.0
    clock.value = 125.0
    turn_id, t_start = aggregator.reserve_user_turn()
    aggregator.commit_user_turn(turn_id, "My reply", "en", t_start, t_start + 1)
    aggregator.ask_text("Typed question", "en")

    voice = aggregator._turns[-2]
    manual = aggregator._turns[-1]
    assert voice.t_start == 25.0
    assert manual.t_start == 25.0
    aggregator.close()


@pytest.mark.asyncio
async def test_manual_ask_actions_include_reserved_voice_turns():
    aggregator, bus, context, _, _, questions, _, _ = create_aggregator()
    first_id, first_start = aggregator.reserve_user_turn()
    aggregator.commit_user_turn(
        first_id,
        "I can confirm the launch date",
        "en",
        first_start,
        first_start + 1,
    )
    second_id, second_start = aggregator.reserve_user_turn()
    aggregator.commit_user_turn(
        second_id,
        "Please summarize the timeline",
        "en",
        second_start,
        second_start + 1,
    )

    assert aggregator.ask_last(2)
    assert questions[-1].reason == "manual"
    assert questions[-1].text == (
        "I can confirm the launch date Please summarize the timeline"
    )
    assert questions[-1].exclude_turn_ids == (first_id, second_id)
    assert [
        (turn.speaker, turn.text)
        for turn in context.history_before(questions[-1].turn_id)
    ] == [
        (
            "ME",
            "I can confirm the launch date Please summarize the timeline",
        )
    ]

    assert aggregator.ask_turns((second_id,))
    assert questions[-1].text == "Please summarize the timeline"
    assert questions[-1].exclude_turn_ids == (second_id,)
    aggregator.close()


@pytest.mark.asyncio
async def test_reset_clears_history_and_pending_turn_but_keeps_aggregator_running():
    aggregator, bus, context, _, scheduler, questions, _, _ = create_aggregator()
    bus.publish(final("Old unfinished turn", 0, 1))

    aggregator.reset()
    scheduler.advance(1.5)

    assert context.history_before(100) == ()
    assert questions == []
    bus.publish(final("What happens next?", 2, 3))
    assert [question.text for question in questions] == ["What happens next?"]
    assert [turn.text for turn in context.history_before(100)] == [
        "What happens next?"
    ]
    aggregator.close()


@pytest.mark.asyncio
async def test_manual_trigger_without_speech_and_manual_gate_bypass():
    aggregator, bus, _, _, _, questions, _, _ = create_aggregator()
    assert not aggregator.trigger_manual()
    bus.publish(final("What is the budget?", 0, 1))
    assert questions[-1].reason == "punctuation"
    aggregator.notify_answer_started(questions[-1].question_id)

    bus.publish(final("I sent the file", 2, 3))
    assert aggregator.trigger_manual()
    assert questions[-1].reason == "manual"
    assert questions[-1].text == "I sent the file"
    assert questions[-1].question_id > questions[-2].question_id
    aggregator.close()


@pytest.mark.asyncio
async def test_manual_trigger_uses_latest_flushed_turn():
    aggregator, bus, _, _, scheduler, questions, _, _ = create_aggregator()
    bus.publish(final("The meeting starts at noon", 0, 1))
    scheduler.advance(1.5)
    assert aggregator.trigger_manual()
    assert questions[-1].reason == "manual"
    assert questions[-1].text == "The meeting starts at noon"
    aggregator.close()


@pytest.mark.asyncio
async def test_active_answer_suppresses_duplicate_but_accepts_new_question():
    aggregator, bus, _, _, _, questions, _, _ = create_aggregator()
    bus.publish(final("What is the project timeline?", 0, 1))
    first = questions[-1]
    aggregator.notify_answer_started(first.question_id)

    bus.publish(final("What is the project timeline?", 2, 3))
    assert len(questions) == 1
    bus.publish(final("Where is the project team?", 4, 5))
    assert [question.text for question in questions] == [
        "What is the project timeline?",
        "Where is the project team?",
    ]
    aggregator.notify_answer_done(first.question_id)
    bus.publish(final("What is the project timeline?", 6, 7))
    assert len(questions) == 3
    assert [question.question_id for question in questions] == [1, 2, 3]
    aggregator.close()


@pytest.mark.asyncio
async def test_answer_all_preserves_keyword_and_punctuation_reasons():
    aggregator, bus, _, _, scheduler, questions, _, _ = create_aggregator(
        mode="answer_all"
    )
    bus.publish(final("We finished the migration", 0, 1))
    scheduler.advance(1.5)
    bus.publish(final("What is next", 2, 3))
    scheduler.advance(1.5)
    bus.publish(final("Is this ready?", 4, 5))

    assert [question.reason for question in questions] == [
        "all",
        "keyword",
        "punctuation",
    ]
    aggregator.close()


@pytest.mark.asyncio
async def test_language_comes_from_final_and_empty_language_falls_back():
    aggregator, bus, _, _, _, questions, _, _ = create_aggregator(language="pl")
    bus.publish(final("Co się zmieniło?", 0, 1, lang=""))
    assert questions[-1].lang == "pl"
    bus.publish(final("What changed?", 2, 3, lang="en"))
    assert questions[-1].lang == "en"
    aggregator.close()


@pytest.mark.asyncio
async def test_auto_detect_merges_languages_and_uses_longer_part_language():
    aggregator, bus, _, _, scheduler, questions, _, _ = create_aggregator(
        auto_detect=True
    )
    bus.publish(final("Скажи про", 0, 1, lang="ru"))
    bus.publish(final("ваш досвід з Python?", 1.1, 2.5, lang="uk"))

    scheduler.advance(1.5)
    assert len(questions) == 1
    assert questions[0].text == "Скажи про ваш досвід з Python?"
    assert questions[0].lang == "uk"
    aggregator.close()


@pytest.mark.asyncio
async def test_manual_auto_detect_uses_newest_source_turn_language():
    aggregator, bus, _, _, scheduler, questions, _, _ = create_aggregator(
        auto_detect=True
    )
    bus.publish(final("first statement", 0, 1, lang="en"))
    scheduler.advance(1.5)
    bus.publish(final("друга заява", 2, 3, lang="uk"))
    scheduler.advance(1.5)

    assert aggregator.ask_turns((1, 2), None)
    assert questions[-1].lang == "uk"
    assert aggregator.ask_text("typed", None)
    assert questions[-1].lang == "uk"
    aggregator.close()


@pytest.mark.asyncio
async def test_classifier_error_is_recoverable_and_does_not_log_transcript(
    monkeypatch,
    caplog,
):
    aggregator, bus, _, _, _, questions, errors, _ = create_aggregator()
    original = pipeline_module.classify

    def fail_once(text, lang, mode):
        if "private phrase" in text:
            raise RuntimeError("private phrase in exception")
        return original(text, lang, mode)

    monkeypatch.setattr(pipeline_module, "classify", fail_once)
    caplog.set_level(logging.INFO, logger="copilot.detect")
    bus.publish(final("What is the private phrase?", 0, 1))
    bus.publish(final("Where is the team", 2, 3))
    aggregator.close()

    assert errors == [ErrorEvent("detect", "Question classification failed.", True)]
    assert [question.text for question in questions] == ["Where is the team"]
    assert "private phrase" not in caplog.text


@pytest.mark.asyncio
async def test_close_cancels_pending_timer():
    aggregator, bus, _, _, scheduler, _, _, _ = create_aggregator()
    bus.publish(final("The meeting starts at noon", 0, 1))
    timer = scheduler.handles[-1]
    aggregator.close()
    assert timer.cancelled


@pytest.mark.asyncio
async def test_final_published_from_other_thread_is_marshaled_to_event_loop():
    aggregator, bus, _, _, _, questions, _, _ = create_aggregator()
    await asyncio.to_thread(bus.publish, final("What is the status?", 0, 1))
    await asyncio.sleep(0)
    assert len(questions) == 1
    aggregator.close()


@pytest.mark.asyncio
async def test_manual_trigger_can_be_called_from_another_thread():
    aggregator, bus, _, _, _, questions, _, _ = create_aggregator()
    bus.publish(final("The meeting starts at noon", 0, 1))

    assert await asyncio.to_thread(aggregator.trigger_manual)
    await asyncio.sleep(0)
    assert [question.reason for question in questions] == ["manual"]
    aggregator.close()


@pytest.mark.asyncio
async def test_manual_text_excludes_source_turn_ids_and_publishes_row_outcomes():
    aggregator, bus, context, _, scheduler, questions, _, _ = create_aggregator()
    committed = []
    bus.subscribe(TurnCommitted, committed.append)
    bus.publish(final("What is the launch date?", 0, 1))
    source_id = questions[-1].turn_id

    assert aggregator.ask_text(
        "launch date",
        "en",
        source_turn_ids=(source_id,),
    )
    manual = questions[-1]
    assert manual.reason == "manual"
    assert manual.text == "launch date"
    assert manual.exclude_turn_ids == (source_id,)
    assert source_id in {
        turn.turn_id for turn in context.history_before(manual.turn_id)
    }

    bus.publish(final("This is an ordinary statement.", 2, 3))
    scheduler.advance(1.5)
    assert [item.outcome for item in committed] == [
        "question",
        "manual",
        "dropped",
    ]
    aggregator.close()


@pytest.mark.asyncio
async def test_manual_ask_rejections_are_published_for_each_invalid_state():
    bus = EventBus()
    rejected = []
    bus.subscribe(ManualAskRejected, rejected.append)
    aggregator = TurnAggregator(
        bus,
        language="en",
        mode="questions",
        merge_window_s=1.5,
        context=ConversationContext(6),
        clock=FakeClock(),
        scheduler=FakeScheduler(FakeClock()),
    )
    assert not aggregator.trigger_manual()
    aggregator.start()
    assert aggregator.ask_turns((42,))
    assert aggregator.ask_text("   ")
    aggregator.close()
    assert not aggregator.ask_text("not running")

    assert [event.reason for event in rejected] == [
        "not_running",
        "no_them_turn",
        "empty_text",
        "not_running",
    ]


@pytest.mark.asyncio
async def test_llm_gate_turn_is_reported_as_unclear(monkeypatch):
    from types import SimpleNamespace

    aggregator, bus, _, _, _, questions, _, _ = create_aggregator()
    committed = []
    bus.subscribe(TurnCommitted, committed.append)
    monkeypatch.setattr(
        pipeline_module,
        "classify",
        lambda text, lang, mode: SimpleNamespace(reason="llm_gate"),
    )
    bus.publish(final("An ambiguous sentence", 0, 1))
    aggregator.close()

    assert [turn.outcome for turn in committed] == ["unclear"]
    assert questions[-1].reason == "llm_gate"
