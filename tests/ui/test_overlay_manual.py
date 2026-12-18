import os
from concurrent.futures import Future
from threading import Thread, get_ident
from unittest.mock import Mock

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QToolTip

from copilot.config import load_config
from copilot.event_bus import EventBus
from copilot.events import (
    AnswerDelta,
    AnswerDone,
    AnswerStarted,
    QuestionDetected,
    StatusChanged,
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

    def ask_selection(self, text, source_turn_ids, lang):
        self.calls.append(("text", text, tuple(source_turn_ids), lang))
        return True

    def cancel(self):
        self.calls.append(("cancel",))

    def regenerate(self, length, question_id):
        self.calls.append(("regenerate", length, question_id))


class FakeRuntime:
    def __init__(self, bus):
        self.event_bus = bus
        self.clear_calls = 0
        self.aggregator = FakeAggregator()
        self.manual_aggregator = lambda: self.aggregator
        self.answer_service = lambda: None
        self.config = None

    def clear_session(self):
        from concurrent.futures import Future

        self.clear_calls += 1
        future = Future()
        future.set_result(None)
        return future

    def active_backend(self):
        return "deepgram"

    def start_listening(self):
        from concurrent.futures import Future

        future = Future()
        future.set_result(True)
        return future

    def stop_listening(self):
        from concurrent.futures import Future

        future = Future()
        future.set_result(True)
        return future

    def pause(self):
        from concurrent.futures import Future

        future = Future()
        future.set_result(True)
        return future

    def resume(self):
        from concurrent.futures import Future

        future = Future()
        future.set_result(True)
        return future


class FakeStore:
    window = None
    layout = {"answer_height": 200}

    def save_layout(self, layout):
        self.layout = dict(layout)


@pytest.mark.parametrize("state", ["starting", "listening"])
def test_restart_timer_stops_only_on_ui_status_delivery(window, state):
    app, bus, runtime, widget = window
    future = Future()
    runtime.restart = lambda **kwargs: future
    runtime.restart_listening = lambda: future
    widget.view_model.state.session_state = state
    stopped_on = []
    timer = Mock()
    timer.stop.side_effect = lambda: stopped_on.append(get_ident())
    widget._start_timeout_timer = timer
    widget._restart_listening()

    def finish_restart():
        future.set_result(None)
        bus.publish(StatusChanged("session", "listening", ""))

    worker = Thread(target=finish_restart)
    worker.start()
    worker.join(timeout=1)
    assert not worker.is_alive()
    assert stopped_on == []
    app.processEvents()
    assert stopped_on == [get_ident()]


@pytest.fixture
def window(tmp_path):
    app = QApplication.instance() or QApplication([])
    bus = EventBus()
    runtime = FakeRuntime(bus)
    runtime.config = load_config()
    bridge = QtEventBridge(bus, runtime)
    config = runtime.config
    selection = SelectionState()
    manual = ManualAskController(
        bus,
        runtime.manual_aggregator,
        runtime.answer_service,
        language=lambda: "uk",
    )
    widget = OverlayWindow(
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
    return app, bus, runtime, widget


def test_overlay_transcript_rows_and_manual_actions(window):
    _, bus, runtime, widget = window
    bus.publish(StatusChanged("llm", "ready", ""))
    bus.publish(TranscriptPartial("live words", "uk", 0.5))
    assert "live words" in widget.partial_label.text()
    bus.publish(TurnCommitted(7, "selected phrase in this line", "uk", 1, 2, "question"))
    pair = widget.heard._widgets[7]
    row = pair[1]
    assert row.text_label.text() == "selected phrase in this line"
    assert row.ask_button.isHidden()
    row.hovered = True
    row._update_action_visibility()
    assert not row.ask_button.isHidden()

    row.ask_button.click()
    assert runtime.aggregator.calls[-1] == ("turns", (7,), "uk")
    row.hovered = False
    row._update_action_visibility()
    assert row.ask_button.isHidden()


def test_selection_in_row_and_font(window):
    app, bus, _, widget = window
    bus.publish(TurnCommitted(7, "selected phrase", "uk", 1, 2, "dropped"))
    row = widget.heard._widgets[7][1]
    row.text_label.setSelection(0, len("selected"))
    widget._selection_released("selected", (7,))
    assert widget.selection_state.get().text == "selected"
    assert widget.selection_state.get().source_turn_ids == (7,)

    widget._apply_font_size(20)
    app.processEvents()
    assert row.text_label.font().pointSize() == 20
    assert widget.answer.font().pointSize() == 20


def test_auto_detect_disables_overlay_selector_and_uses_row_language(window):
    _, bus, _, widget = window
    auto_config = widget.config.model_copy(
        update={
            "stt": widget.config.stt.model_copy(
                update={"auto_detect_language": True}
            )
        }
    )
    widget._settings_saved(auto_config)
    bus.publish(TurnCommitted(7, "Вибраний текст", "uk", 1, 2, "dropped"))

    widget._selection_released("Вибраний", (7,))

    assert not widget.language.isEnabled()
    assert widget.language.toolTip() == "Auto-detect is on (see Settings)"
    assert widget.selection_state.get().lang == "uk"
    widget.open_input("Редагувати", (7,))
    assert widget.input_language.currentText() == "uk"


def test_ask_hint_describes_hover_action(window):
    _, bus, _, widget = window
    bus.publish(StatusChanged("llm", "ready", ""))
    assert widget.ask_hint.text() == "Hover a line, then click Ask"
    bus.publish(StatusChanged("session", "listening", ""))
    assert widget.ask_hint.text() == "Hover a line, then click Ask"


def test_banner_can_be_dismissed(window):
    app, bus, _, widget = window
    widget.show()
    message = "Global hotkey ctrl+alt+r for regenerate is unavailable."
    bus.publish(StatusChanged("hotkeys", "error", message))
    app.processEvents()
    assert widget.banner_container.isVisible()
    assert widget.banner.text() == message

    widget._dismiss_banner()
    app.processEvents()
    assert widget.banner_container.isHidden()

    bus.publish(StatusChanged("session", "idle", ""))
    app.processEvents()
    assert widget.banner_container.isHidden()


def test_main_menu_keeps_notes_and_settings_separate(window, monkeypatch):
    _, _, _, widget = window
    calls = []
    monkeypatch.setattr(widget, "_show_notes", lambda: calls.append("notes"))
    monkeypatch.setattr(widget, "_show_settings", lambda: calls.append("settings"))

    menu = widget._create_main_menu()
    actions = {action.text().replace("\t", " ").strip(): action for action in menu.actions()}
    actions["Session notes…"].trigger()
    actions["Settings…"].trigger()

    assert calls == ["notes", "settings"]


@pytest.mark.parametrize(
    ("busy_state", "ready_state"),
    [("starting", "listening"), ("stopping", "idle")],
)
def test_type_button_recovers_after_session_transition(window, busy_state, ready_state):
    app, bus, runtime, widget = window
    widget.show()
    bus.publish(StatusChanged("session", busy_state, ""))
    assert not widget.type_button.isEnabled()
    bus.publish(StatusChanged("session", ready_state, ""))
    assert widget.type_button.isEnabled()
    bus.publish(TurnCommitted(7, "Question to edit", "uk", 1, 2, "question"))

    widget.type_button.click()
    app.processEvents()
    assert widget.input_panel.isVisible()
    assert widget.input_text.toPlainText() == "Question to edit"
    widget.input_text.setPlainText("Edited question")
    widget._send_input()
    assert runtime.aggregator.calls[-1] == ("text", "Edited question", (7,), "uk")
    assert widget.input_panel.isHidden()


def test_transcript_controls_are_compact_and_answered_status_is_explained(window):
    _, bus, _, widget = window
    bus.publish(StatusChanged("llm", "ready", ""))
    bus.publish(TurnCommitted(7, "Question?", "uk", 1, 2, "question"))
    bus.publish(QuestionDetected("Question?", "punctuation", question_id=7, turn_id=7))
    bus.publish(AnswerStarted("7"))
    bus.publish(AnswerDone("7", {}))

    row = widget.heard._widgets[7][1]
    assert row.time_label.width() == 34
    assert row.ask_button.isHidden()
    assert row.ask_button.height() == 38
    assert not hasattr(row, "edit_button")
    assert row.status_label.text() == "✔"
    assert row.status_label.toolTip() == "Answered"


def test_transcript_resize_does_not_force_layout_recursion(window, monkeypatch):
    app, bus, _, widget = window
    bus.publish(TurnCommitted(7, "Question?", "uk", 1, 2, "question"))
    widget.heard.show()
    app.processEvents()

    monkeypatch.setattr(
        widget.heard,
        "doItemsLayout",
        Mock(
            side_effect=AssertionError(
                "resize recursion must not force doItemsLayout"
            )
        ),
    )
    widget.heard.resize(widget.heard.width() + 20, widget.heard.height())
    app.processEvents()

    assert widget.heard._updating_item_size_hints is False


def test_transcript_rows_have_only_small_spacing_beyond_wrapped_text(window):
    app, bus, _, widget = window
    widget.resize(440, 700)
    widget.show()
    app.processEvents()
    bus.publish(
        TurnCommitted(
            7,
            "A long transcript sentence wraps over multiple lines in the current window width.",
            "uk",
            1,
            2,
            "dropped",
        )
    )
    app.processEvents()
    item, row = widget.heard._widgets[7]

    assert item.sizeHint().height() <= row.text_label.height() + 12
    assert widget.heard.spacing() == 4


def test_answer_panel_grows_when_window_is_resized(window):
    app, _, _, widget = window
    widget.resize(440, 700)
    widget.show()
    app.processEvents()
    initial_height = widget.splitter.sizes()[1]

    widget.resize(440, 800)
    app.processEvents()

    assert widget.splitter.sizes()[1] > initial_height


def test_answer_card_stop_answer_and_actions(window):
    _, bus, runtime, widget = window
    bus.publish(StatusChanged("llm", "ready", ""))
    widget.show()
    bus.publish(TurnCommitted(7, "Question?", "uk", 1, 2, "question"))
    bus.publish(QuestionDetected("Question?", "punctuation", question_id=7, turn_id=7))
    bus.publish(AnswerStarted("7"))
    bus.publish(AnswerDelta("7", "Streaming answer"))
    assert widget.stop_answer_button.isVisible()
    assert not widget.answer_card.retry_button.isVisible()
    assert not widget.shorter_button.isEnabled()
    widget.manual_controller.cancel = lambda: runtime.aggregator.calls.append(("cancel",))
    widget.manual_controller.cancel()
    assert runtime.aggregator.calls[-1] == ("cancel",)

    bus.publish(AnswerDone("7", {"first_token_s": 0.2, "total_s": 0.8}))
    assert not widget.stop_answer_button.isVisible()
    assert widget.answer_card.retry_button.isVisible()
    assert widget.answer_card.toolTip() == "First token 0.20s · total 0.80s"


@pytest.mark.parametrize(
    ("session_state", "title", "pause_label"),
    [
        ("idle", "Ready", "Pause"),
        ("starting", "Starting…", "Pause"),
        ("listening", "Listening", "Pause"),
        ("paused", "Paused", "Resume"),
        ("stopping", "Stopping…", "Pause"),
        ("error", "Error", "Pause"),
    ],
)
def test_visual_states(window, session_state, title, pause_label):
    _, bus, _, widget = window
    bus.publish(StatusChanged("session", session_state, ""))
    assert widget.status.text() == title
    assert widget.pause_button.accessibleName() == pause_label
    assert widget.pause_button.paused == (session_state == "paused")


def test_cancel_start_is_visible_in_normal_and_compact_footer(window):
    app, bus, _, widget = window
    widget.show()
    bus.publish(StatusChanged("session", "starting", ""))
    app.processEvents()

    assert widget.footer.start_button.isVisible()
    assert widget.footer.start_button.isEnabled()
    assert widget.footer.start_button.text() == "Cancel start"

    widget.footer.set_compact(True)
    app.processEvents()
    assert widget.footer.start_button.isVisible()
    assert widget.footer.compact_row.indexOf(widget.footer.start_button) >= 0


def test_menu_items_exist_and_answer_height_is_saved(window):
    _, _, _, widget = window
    menu = widget.menu_button
    assert menu.toolTip() == "Main menu"
    assert widget.stop_answer_button.accessibleName() != "Stop"
    menu_widget = widget._create_main_menu()
    actions = menu_widget.actions()
    mode_action = next(action for action in actions if action.text().startswith("Mode\t"))
    labels = [action.text() for action in actions]
    assert mode_action.menu() is not None
    assert not mode_action.text().endswith("›")
    assert any(label.startswith("Speech engine\t") for label in labels)
    assert "Clear session…" in labels

    old_layout = widget.store.layout
    widget.store.layout = old_layout
    widget.splitter.setSizes([500, 240])
    widget._answer_height_changed()
    assert widget.store.layout["answer_height"] >= 120


def test_keyboard_shortcut_menu_action_uses_live_menu_button_as_tooltip_owner(
    window,
    monkeypatch,
):
    _, _, _, widget = window
    calls = []
    monkeypatch.setattr(QToolTip, "showText", lambda *args: calls.append(args))

    widget._show_hotkey_help()

    assert calls
    assert calls[0][2] is widget.menu_button


def test_compact_footer_wraps_below_420_and_selected_question_stays_prominent(window):
    _, bus, _, widget = window
    widget.resize(360, 700)
    widget.footer.set_compact(True)
    assert not widget.footer.compact_row_widget.isHidden()
    assert widget.footer.row.indexOf(widget.ask_last_button) >= 0
    assert widget.footer.compact_row.indexOf(widget.type_button) >= 0

    widget.show()
    bus.publish(StatusChanged("llm", "ready", ""))
    bus.publish(TurnCommitted(7, "Question?", "uk", 1, 2, "question"))
    bus.publish(QuestionDetected("Question?", "punctuation", question_id=7, turn_id=7))
    bus.publish(AnswerStarted("7"))
    bus.publish(AnswerDelta("7", "Answer"))
    row = widget.heard._widgets[7][1]
    assert not row.ask_button.isVisible()
