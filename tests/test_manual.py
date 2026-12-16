import json

from copilot.event_bus import EventBus
from copilot.events import QuestionDetected, TurnCommitted
from copilot.manual import MANUAL_ACTIONS, ManualAskController, MissRecorder


class FakeAggregator:
    def __init__(self):
        self.calls = []

    def ask_last(self, n, lang=None):
        self.calls.append(("ask_last", n, lang))
        return True

    def ask_turns(self, turn_ids, lang=None):
        self.calls.append(("ask_turns", tuple(turn_ids), lang))
        return True

    def ask_text(self, text, lang=None, source_turn_ids=()):
        self.calls.append(("ask_text", text, lang, tuple(source_turn_ids)))
        return True

    def trigger_manual(self):
        self.calls.append(("trigger_manual",))
        return True


class FakeAnswerService:
    def __init__(self):
        self.calls = []

    def cancel(self, question_id=None):
        self.calls.append(("cancel", question_id))
        return True

    def regenerate(self, style="same", question_id=None):
        self.calls.append(("regenerate", style, question_id))
        return True


def test_controller_routes_every_manual_action_to_existing_apis():
    bus = EventBus()
    aggregator = FakeAggregator()
    service = FakeAnswerService()
    controller = ManualAskController(
        bus,
        lambda: aggregator,
        lambda: service,
        language=lambda: "uk",
        last_turn_count=lambda: 3,
    )

    controller.ask_last(1)
    controller.ask_configured_last()
    controller.ask_turns([7, 8])
    controller.ask_selection("part of line", [7], "uk")
    controller.ask_text("typed text")
    controller.cancel()
    controller.regenerate()

    assert aggregator.calls == [
        ("ask_last", 1, "uk"),
        ("ask_last", 3, "uk"),
        ("ask_turns", (7, 8), "uk"),
        ("ask_text", "part of line", "uk", (7,)),
        ("ask_text", "typed text", "uk", ()),
    ]
    assert service.calls == [("cancel", None), ("regenerate", "same", None)]


def test_controller_auto_mode_does_not_override_detected_language():
    aggregator = FakeAggregator()
    controller = ManualAskController(
        EventBus(),
        lambda: aggregator,
        lambda: FakeAnswerService(),
        language=lambda: None,
    )

    controller.ask_last(2)
    controller.ask_turns((7, 8))
    controller.ask_text("typed text")

    assert aggregator.calls == [
        ("ask_last", 2, None),
        ("ask_turns", (7, 8), None),
        ("ask_text", "typed text", None, ()),
    ]


def test_manual_action_registry_always_has_mouse_entry():
    assert MANUAL_ACTIONS
    assert all(action.mouse_entry for action in MANUAL_ACTIONS)


def test_miss_recorder_needs_both_opt_ins_and_records_source_turn_only(tmp_path):
    bus = EventBus()
    path = tmp_path / "local" / "misses.jsonl"
    disabled = MissRecorder(
        bus,
        path,
        enabled=True,
        transcript_logging_allowed=False,
    )
    bus.publish(
        TurnCommitted(7, "Ви працюєте з Python", "uk", 1.0, 2.0, "dropped")
    )
    bus.publish(
        QuestionDetected(
            "Працюєте з Python?",
            "manual",
            question_id=1,
            turn_id=8,
            lang="uk",
            exclude_turn_ids=(7,),
        )
    )
    disabled.close()
    assert not path.exists()

    recorder = MissRecorder(
        bus,
        path,
        enabled=True,
        transcript_logging_allowed=True,
    )
    bus.publish(
        TurnCommitted(9, "Скільки це коштує", "uk", 3.0, 4.0, "dropped")
    )
    bus.publish(
        QuestionDetected(
            "Скільки це коштує?",
            "manual",
            question_id=2,
            turn_id=10,
            lang="uk",
            exclude_turn_ids=(9,),
        )
    )
    recorder.close()

    record = json.loads(path.read_text(encoding="utf-8").strip())
    assert record == {
        "lang": "uk",
        "text": "Скільки це коштує",
        "auto_outcome": "dropped",
        "manual_ask": "Скільки це коштує?",
    }


def test_miss_recorder_clear_discards_candidates_from_before_reset(tmp_path):
    bus = EventBus()
    path = tmp_path / "local" / "misses.jsonl"
    recorder = MissRecorder(
        bus,
        path,
        enabled=True,
        transcript_logging_allowed=True,
    )
    bus.publish(TurnCommitted(1, "Old transcript", "en", 0, 1, "dropped"))

    recorder.clear()
    bus.publish(
        QuestionDetected(
            "Old transcript?",
            "manual",
            question_id=1,
            turn_id=2,
            lang="en",
            exclude_turn_ids=(1,),
        )
    )
    recorder.close()

    assert not path.exists()
