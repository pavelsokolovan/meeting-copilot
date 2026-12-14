import asyncio
import logging

import pytest

from copilot.config import LlmSettings
from copilot.detect.pipeline import TurnAggregator
from copilot.event_bus import EventBus
from copilot.events import (
    AnswerAborted,
    AnswerDelta,
    AnswerDone,
    AnswerStarted,
    ErrorEvent,
    QuestionDetected,
    TranscriptFinal,
)
from copilot.llm.client import Completion, LLMError, TextDelta
from copilot.llm.context import ConversationContext
from copilot.llm.prompts import ModePrompt
from copilot.llm.service import AnswerService
from copilot.llm.session_context import ContextDocument, SessionContext


class FakeClient:
    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.requests = []
        self.closed = False

    def stream(self, request):
        self.requests.append(request)
        return self.scripts.pop(0)()

    async def close(self):
        self.closed = True


def stream_items(*items):
    async def generate():
        for item in items:
            yield item

    return generate


def raising(error):
    async def generate():
        raise error
        yield

    return generate


def question(bus, context, *, question_id=1, turn_id=2, text="What is next?"):
    context.add_turn("THEM", text, turn_id, turn_id + 0.1, turn_id=turn_id)
    bus.publish(
        QuestionDetected(
            text=text,
            reason="manual",
            question_id=question_id,
            turn_id=turn_id,
            lang="en",
        )
    )


def make_service(scripts, *, clock=lambda: 10.0, session_documents=()):
    bus = EventBus()
    context = ConversationContext(max_turns=4)
    context.add_turn("THEM", "Earlier meeting detail", 0, 1, turn_id=1)
    client = FakeClient(scripts)
    session_context = SessionContext()
    for name, text in session_documents:
        session_context.add_text(text, name=name)
    service = AnswerService(
        bus,
        client=client,
        prompts=ModePrompt("sales", "Answer from notes."),
        context=context,
        session_context=session_context,
        settings=LlmSettings(
            model="claude-haiku-5-5",
            max_tokens=300,
            context_turns=4,
            mode="sales",
        ),
        clock=clock,
    )
    events = []
    for event_type in (AnswerStarted, AnswerDelta, AnswerDone, AnswerAborted, ErrorEvent):
        bus.subscribe(event_type, events.append)
    service.start()
    return bus, context, client, service, events


@pytest.mark.asyncio
async def test_success_streams_in_order_and_reports_history_and_metrics():
    bus, context, client, service, events = make_service(
        [stream_items(TextDelta("Two "), TextDelta("weeks."), Completion("end_turn", 20, 4))]
    )
    question(bus, context)

    await service.drain()

    assert [type(event) for event in events] == [
        AnswerStarted,
        AnswerDelta,
        AnswerDelta,
        AnswerDone,
    ]
    assert events[0].question_id == events[-1].question_id == "1"
    assert events[1].text + events[2].text == "Two weeks."
    assert events[-1].timings["total_s"] == 0
    assert events[-1].timings["input_tokens"] == 20
    assert "THEM: Earlier meeting detail" in client.requests[0].user_text
    await service.close()


@pytest.mark.asyncio
async def test_manual_selection_excludes_source_turn_from_prompt_history():
    bus, context, client, service, _ = make_service(
        [stream_items(Completion("end_turn", 10, 2))]
    )
    context.add_turn(
        "THEM",
        "They work with Python in the full transcript.",
        2,
        3,
        turn_id=2,
    )
    context.add_turn("THEM", "Python?", 3, 3, turn_id=3)
    bus.publish(
        QuestionDetected(
            "Python?",
            "manual",
            question_id=4,
            turn_id=3,
            lang="en",
            exclude_turn_ids=(2,),
        )
    )

    await service.drain()

    prompt = client.requests[0].user_text
    assert "They work with Python in the full transcript." not in prompt
    assert prompt.count("Python?") == 1
    await service.close()


@pytest.mark.asyncio
async def test_reset_cancels_stream_and_discards_previous_answer_state():
    entered = asyncio.Event()
    wait_forever = asyncio.Event()

    async def blocked_stream():
        entered.set()
        await wait_forever.wait()
        yield TextDelta("late answer")

    bus, context, _, service, events = make_service(
        [blocked_stream],
        session_documents=(("notes.txt", "Old session note"),),
    )
    question(bus, context)
    await entered.wait()

    service.session_context.clear()
    service.reset()
    await service.drain()

    assert any(
        isinstance(event, AnswerAborted) and event.reason == "cancelled"
        for event in events
    )
    assert not service.regenerate()
    assert service._documents == ()
    await service.close()


@pytest.mark.asyncio
async def test_superseding_question_aborts_old_answer_and_ignores_old_deltas():
    entered = asyncio.Event()
    release = asyncio.Event()

    async def old_stream():
        entered.set()
        await release.wait()
        yield TextDelta("stale")

    bus, context, client, service, events = make_service(
        [old_stream, stream_items(TextDelta("current"), Completion("end_turn"))]
    )
    question(bus, context, question_id=1, turn_id=2)
    await entered.wait()
    question(bus, context, question_id=2, turn_id=3, text="What is different?")
    release.set()
    await service.drain()

    assert [event for event in events if isinstance(event, AnswerAborted)] == [
        AnswerAborted("1", "superseded")
    ]
    assert [event.text for event in events if isinstance(event, AnswerDelta)] == [
        "current"
    ]
    assert len([event for event in events if isinstance(event, AnswerDone)]) == 1
    await service.close()


@pytest.mark.asyncio
async def test_retries_once_only_before_first_delta():
    calls = 0

    def fail_transiently():
        async def generate():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise LLMError("busy", True, "Claude is busy.")
            yield TextDelta("retry result")
            yield Completion("end_turn")

        return generate()

    bus, context, client, service, events = make_service(
        [
            fail_transiently,
            stream_items(TextDelta("retry result"), Completion("end_turn")),
        ]
    )
    question(bus, context)
    await service.drain()

    assert calls == 1
    assert len(client.requests) == 2
    done = next(event for event in events if isinstance(event, AnswerDone))
    assert done.timings["retries"] == 1
    assert [event for event in events if isinstance(event, AnswerAborted)] == []
    await service.close()


@pytest.mark.asyncio
async def test_transient_error_after_partial_text_does_not_retry():
    calls = 0

    def partial_then_fail():
        async def generate():
            nonlocal calls
            calls += 1
            yield TextDelta("partial")
            raise LLMError("busy", True, "Claude is busy.")

        return generate()

    bus, context, client, service, events = make_service([partial_then_fail])
    question(bus, context)
    await service.drain()

    assert calls == 1
    assert any(event == AnswerDelta("1", "partial") for event in events)
    assert any(event == ErrorEvent("llm", "Claude is busy.", True) for event in events)
    assert any(event == AnswerAborted("1", "failed") for event in events)
    await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("completion", "with_delta", "terminal"),
    [
        (Completion("refusal"), True, AnswerAborted("1", "refused")),
        (Completion("max_tokens"), True, AnswerDone),
        (Completion("max_tokens"), False, AnswerAborted("1", "failed")),
    ],
)
async def test_refusal_and_truncated_completion_paths(completion, with_delta, terminal):
    items = ([TextDelta("some text")] if with_delta else []) + [completion]
    bus, context, client, service, events = make_service([stream_items(*items)])
    question(bus, context)
    await service.drain()

    if terminal is AnswerDone:
        done = next(event for event in events if isinstance(event, AnswerDone))
        assert done.timings["truncated"] == 1
    else:
        assert terminal in events
    assert len(
        [event for event in events if isinstance(event, (AnswerDone, AnswerAborted))]
    ) == 1
    await service.close()


@pytest.mark.asyncio
async def test_regenerate_reuses_question_and_history_with_style_and_close_aborts():
    script = stream_items(TextDelta("answer"), Completion("end_turn"))
    bus, context, client, service, events = make_service([script, script])
    assert service.regenerate() is False
    question(bus, context)
    await service.drain()

    assert service.regenerate("longer")
    await service.drain()

    starts = [event for event in events if isinstance(event, AnswerStarted)]
    assert [event.question_id for event in starts] == ["1", "1"]
    assert client.requests[0].user_text == client.requests[1].user_text.split(
        "\nUp to 6 bullets"
    )[0]
    assert client.requests[1].max_tokens == 600
    await service.close()
    assert client.closed


@pytest.mark.asyncio
async def test_regenerate_uses_current_prompt_and_document_snapshot():
    script = stream_items(TextDelta("answer"), Completion("end_turn"))
    bus, context, client, service, events = make_service([script, script])
    question(bus, context)
    await service.drain()

    service.set_prompt(ModePrompt("notes", "Use the updated mode."))
    service.set_documents((ContextDocument("reference.md", "Current reference."),))
    assert service.regenerate()
    await service.drain()

    assert "Answer from notes." in client.requests[0].system_prefix
    assert "Use the updated mode." in client.requests[1].system_prefix
    assert "Current reference." in client.requests[1].system_prefix
    await service.close()


@pytest.mark.asyncio
async def test_language_helper_suggests_reply_without_translation():
    script = stream_items(TextDelta("answer"), Completion("end_turn"))
    bus, context, client, service, events = make_service([script])
    service.set_prompt(ModePrompt("language_helper", "Help with the language."))
    service.set_settings(
        LlmSettings(
            model="claude-haiku-5-5",
            max_tokens=300,
            context_turns=4,
            mode="language_helper",
        )
    )

    question(bus, context)
    await service.drain()

    assert "Suggest the reply in English." in client.requests[0].user_text
    assert "Translate the question" not in client.requests[0].user_text
    await service.close()


@pytest.mark.asyncio
async def test_regenerate_and_cancel_target_a_selected_recent_question():
    old_stream = stream_items(TextDelta("old"), Completion("end_turn"))
    current_stream = stream_items(TextDelta("current"), Completion("end_turn"))
    bus, context, client, service, events = make_service(
        [old_stream, current_stream, current_stream]
    )
    question(bus, context, question_id=1, turn_id=2, text="Older question?")
    await service.drain()
    question(bus, context, question_id=2, turn_id=3, text="Current question?")
    await service.drain()

    assert service.regenerate("shorter", question_id=1)
    await service.drain()

    assert "Older question?" in client.requests[-1].user_text
    assert "At most 2 bullets" in client.requests[-1].user_text
    assert service.cancel(question_id=1) is False
    assert service.cancel(question_id=2) is False
    await service.close()


@pytest.mark.asyncio
async def test_cancel_only_aborts_the_requested_active_answer():
    entered = asyncio.Event()

    async def waiting_stream():
        entered.set()
        await asyncio.Event().wait()
        yield TextDelta("unreachable")

    bus, context, client, service, events = make_service([waiting_stream])
    question(bus, context, question_id=7, turn_id=8)
    await entered.wait()

    assert service.cancel(question_id=6) is False
    assert service.cancel(question_id=7) is True
    await service.drain()

    assert AnswerAborted("7", "cancelled") in events
    await service.close()


@pytest.mark.asyncio
async def test_cancel_from_another_thread_aborts_once():
    entered = asyncio.Event()

    async def waiting_stream():
        entered.set()
        await asyncio.Event().wait()
        yield TextDelta("unreachable")

    bus, context, client, service, events = make_service([waiting_stream])
    question(bus, context)
    await entered.wait()

    await asyncio.to_thread(service.cancel)
    await asyncio.sleep(0)
    await service.drain()

    assert [event for event in events if isinstance(event, AnswerAborted)] == [
        AnswerAborted("1", "cancelled")
    ]
    await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first_script",
    [
        stream_items(TextDelta("answer"), Completion("end_turn")),
        raising(LLMError("request", False, "Request rejected; check llm.model.")),
    ],
)
async def test_real_turn_aggregator_gate_releases_after_done_or_abort(first_script):
    bus = EventBus()
    context = ConversationContext(max_turns=4)
    aggregator = TurnAggregator(
        bus,
        language="en",
        mode="questions",
        merge_window_s=1.5,
        context=context,
    )
    client = FakeClient(
        [
            first_script,
            stream_items(TextDelta("second answer"), Completion("end_turn")),
        ]
    )
    service = AnswerService(
        bus,
        client=client,
        prompts=ModePrompt("sales", "Answer from notes."),
        context=context,
        session_context=SessionContext(),
        settings=LlmSettings(
            model="claude-haiku-5-5",
            max_tokens=300,
            context_turns=4,
            mode="sales",
        ),
    )
    detected = []
    bus.subscribe(QuestionDetected, detected.append)
    bus.subscribe(
        AnswerStarted,
        lambda event: aggregator.notify_answer_started(event.question_id),
    )
    bus.subscribe(
        AnswerDone,
        lambda event: aggregator.notify_answer_done(event.question_id),
    )
    bus.subscribe(
        AnswerAborted,
        lambda event: aggregator.notify_answer_done(event.question_id),
    )
    aggregator.start()
    service.start()

    bus.publish(TranscriptFinal("What is the price?", "en", 0, 1))
    bus.publish(TranscriptFinal("What is the price?", "en", 2, 3))
    assert len(detected) == 1
    await service.drain()
    bus.publish(TranscriptFinal("What is the price?", "en", 4, 5))
    assert len(detected) == 2
    await service.drain()

    aggregator.close()
    await service.close()


@pytest.mark.asyncio
async def test_logs_do_not_include_question_answer_context_or_document_name(caplog):
    private_question = "private question 71b"
    private_answer = "private answer 82c"
    private_context = "private context 93d"
    private_document_name = "private-document-name-104e"
    bus, context, client, service, events = make_service(
        [stream_items(TextDelta(private_answer), Completion("end_turn"))],
        session_documents=[(private_document_name, private_context)],
    )
    caplog.set_level(logging.INFO, logger="copilot.llm")
    question(bus, context, text=private_question)

    await service.drain()
    await service.close()

    for private_value in (
        private_question,
        private_answer,
        private_context,
        private_document_name,
    ):
        assert private_value not in caplog.text
