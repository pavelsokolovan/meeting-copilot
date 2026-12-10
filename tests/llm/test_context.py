import pytest

from copilot.llm.context import ConversationContext


def test_history_is_limited_before_question_and_oldest_first():
    context = ConversationContext(max_turns=2)
    for index in range(1, 5):
        context.add_turn("THEM", f"turn {index}", index, index + 0.5)

    history = context.history_before(4)
    assert [turn.turn_id for turn in history] == [2, 3]
    assert [turn.turn_id for turn in context.history_before(5, limit=1)] == [4]
    assert context.render(history) == "THEM: turn 2\nTHEM: turn 3"


def test_context_keeps_one_question_beyond_history_capacity():
    context = ConversationContext(max_turns=2)
    first = context.add_turn("THEM", "one", 0, 1)
    second = context.add_turn("ME", "two", 1, 2)
    question = context.add_turn("THEM", "three", 2, 3)

    assert context.history_before(question.turn_id) == (first, second)


def test_character_limit_drops_old_turns_without_truncating():
    context = ConversationContext(max_turns=4, max_chars=40)
    context.add_turn("THEM", "old turn long", 0, 1)
    latest = context.add_turn("THEM", "new latest turn long", 1, 2)

    assert context.history_before(3) == (latest,)
    assert context.render((latest,)) == "THEM: new latest turn long"


def test_reset_and_argument_validation():
    context = ConversationContext(max_turns=1)
    context.add_turn("ME", "hello", 0, 1)
    context.reset()
    assert context.history_before(2) == ()
    with pytest.raises(ValueError):
        ConversationContext(-1)
    with pytest.raises(ValueError):
        context.history_before(2, limit=-1)
