import os

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QMessageBox

from copilot.config import load_config
from copilot.event_bus import EventBus
from copilot.events import (
    AnswerDelta,
    AnswerDone,
    AnswerStarted,
    QuestionDetected,
    SessionCleared,
    TranscriptPartial,
    TurnCommitted,
)
from copilot.manual import ManualAskController, SelectionState
from copilot.ui.bridge import QtEventBridge
from copilot.ui.overlay import OverlayWindow


class FakeAggregator:
    def __init__(self):
        self.calls = []

    def ask_turns(self, turn_ids, lang=None):
        self.calls.append(("turns", tuple(turn_ids), lang))
        return True

    def ask_last(self, n, lang=None):
        self.calls.append(("last", n, lang))
        return True

    def ask_text(self, text, lang, source_turn_ids=()):
        self.calls.append(("text", text, tuple(source_turn_ids), lang))
        return True


class FakeRuntime:
    def __init__(self, bus):
        self.event_bus = bus
        self.clear_calls = 0

    def clear_session(self):
        from concurrent.futures import Future

        self.clear_calls += 1
        future = Future()
        future.set_result(None)
        return future

    def manual_aggregator(self):
        return self.aggregator

    def answer_service(self):
        return None

    def active_backend(self):
        return None


class FakeStore:
    window = None


def test_overlay_shows_transcript_actions_and_preserves_selection_for_input(
    tmp_path,
    monkeypatch,
):
    app = QApplication.instance() or QApplication([])
    bus = EventBus()
    runtime = FakeRuntime(bus)
    runtime.aggregator = FakeAggregator()
    bridge = QtEventBridge(bus, runtime)
    config = load_config()
    selection = SelectionState()
    manual = ManualAskController(
        bus,
        runtime.manual_aggregator,
        runtime.answer_service,
        language=lambda: "uk",
    )
    window = OverlayWindow(
        config,
        runtime,
        bridge,
        FakeStore(),
        tmp_path / "config.toml",
        lambda: None,
        lambda *_: None,
        lambda *_: None,
        manual,
        selection,
    )
    bus.publish(TranscriptPartial("live words", "uk", 0.5))
    assert window.partial_label.parentWidget() is window.heard_panel
    assert "LIVE · UNFINISHED" in window.partial_label.text()
    assert "live words" in window.partial_label.text()
    bus.publish(TranscriptPartial("updated live words", "uk", 1.0))
    assert "updated live words" in window.partial_label.text()
    bus.publish(TranscriptPartial("", "uk", 1.1))
    assert window.partial_label.isHidden()
    bus.publish(TurnCommitted(7, "selected phrase in this line", "uk", 1, 2, "dropped"))

    assert "selected phrase in this line" in window.heard.toPlainText()
    assert "not answered" in window.heard.toPlainText()

    window._on_transcript_link(type("Url", (), {"toString": lambda self: "ask:7"})())
    assert runtime.aggregator.calls == [("turns", (7,), "uk")]
    window.last_two_button.click()
    assert runtime.aggregator.calls[-1] == ("last", 2, "uk")

    cursor = window.heard.document().find("selected phrase")
    window.heard.setTextCursor(cursor)
    window._selection_released()
    assert selection.get().text == "selected phrase"
    assert selection.get().source_turn_ids == (7,)

    window.open_input()
    assert window.input_text.toPlainText() == "selected phrase"
    assert window.input_panel.isVisible()
    window.close_input()
    window._ask_selection()
    assert runtime.aggregator.calls[-1] == (
        "text",
        "selected phrase",
        (7,),
        "uk",
    )

    window.open_input("phrase to edit", (7,))
    assert "selected phrase in this line" in window.heard.toPlainText()
    window.close_input()
    assert "selected phrase in this line" in window.heard.toPlainText()
    assert window.input_text.toPlainText() == ""
    assert window.ask_last_button.height() == window.language.height()
    assert len({
        button.y()
        for button in (
            window.ask_last_button,
            window.last_two_button,
            window.last_three_button,
            window.type_button,
            window.help_button,
        )
    }) == 1
    assert all(
        button.height() == window.language.height()
        for button in window.centralWidget().findChildren(type(window.ask_last_button))
    )

    window._on_transcript_link(
        type("Url", (), {"toString": lambda self: "edit:7"})()
    )
    assert window.input_text.toPlainText() == "selected phrase in this line"
    window.close_input()
    assert "selected phrase in this line" in window.heard.toPlainText()
    assert "edit:7" in window.heard.toHtml()
    window._on_transcript_link(
        type("Url", (), {"toString": lambda self: "edit:7"})()
    )
    window.input_text.setPlainText("edited question")
    window._send_input()
    assert runtime.aggregator.calls[-1] == (
        "text",
        "edited question",
        (7,),
        "uk",
    )
    assert "selected phrase in this line" in window.heard.toPlainText()

    window._apply_font_size(20)
    app.processEvents()
    assert window.heard.font().pointSize() == 20
    assert window.heard.document().defaultFont().pointSize() == 20
    assert window.answer.font().pointSize() == 20
    assert window.answer.document().defaultFont().pointSize() == 20
    assert all(
        button.height() == window.language.height()
        for button in window.centralWidget().findChildren(type(window.ask_last_button))
    )

    bus.publish(TurnCommitted(8, "another line in this transcript", "uk", 2, 3, "dropped"))
    first = window.heard.document().find("selected phrase")
    last = window.heard.document().find("another line in this transcript")
    cursor = QTextCursor(window.heard.document())
    cursor.setPosition(first.selectionStart())
    cursor.setPosition(last.selectionEnd(), QTextCursor.MoveMode.KeepAnchor)
    window.heard.setTextCursor(cursor)
    window._selection_released()
    assert selection.get().text == (
        "selected phrase in this line\nanother line in this transcript"
    )
    assert selection.get().source_turn_ids == (7, 8)

    for question_id in range(1, 4):
        bus.publish(
            QuestionDetected(
                f"Question {question_id}?",
                "punctuation",
                question_id=question_id,
                turn_id=question_id + 6,
                lang="uk",
            )
        )
        bus.publish(AnswerStarted(str(question_id)))
        bus.publish(AnswerDelta(str(question_id), f"Saved answer {question_id}"))
        bus.publish(AnswerDone(str(question_id), {}))

    assert window.view_model.state.question_card.question_id == "3"
    assert window.view_model.state.question == "Question 3?"
    assert window.view_model.state.answer == "Saved answer 3"
    assert not hasattr(window, "questions_container")
    assert not hasattr(window, "previous_button")
    window._on_transcript_link(
        type("Url", (), {"toString": lambda self: "ask:7"})()
    )
    assert runtime.aggregator.calls[-1] == ("turns", (7,), "uk")
    bus.publish(
        QuestionDetected(
            "Re-asked old question?",
            "manual",
            question_id=4,
            turn_id=7,
            lang="uk",
        )
    )
    bus.publish(AnswerStarted("4"))
    bus.publish(AnswerDelta("4", "A fresh answer"))
    bus.publish(AnswerDone("4", {}))
    assert window.asked_question.text().startswith('"Re-asked old question?"')
    assert window.view_model.state.answer == "A fresh answer"
    bus.publish(TranscriptPartial("new partial text", "uk", 4.0))

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.No,
    )
    window.clear_button.click()
    assert runtime.clear_calls == 0
    assert window.view_model.state.answer == "A fresh answer"

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    window.clear_button.click()
    assert runtime.clear_calls == 1
    bus.publish(SessionCleared())
    assert window.heard.toPlainText() == ""
    assert window.view_model.state.answer == ""
    assert window.view_model.state.partial == ""
    assert window.partial_label.isHidden()
    assert selection.get().text == ""

    window._tick_timer.stop()
    window._geometry_timer.stop()
    bridge.close()
    window.deleteLater()
    app.processEvents()
