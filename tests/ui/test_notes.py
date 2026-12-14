import os
from concurrent.futures import Future

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from copilot.event_bus import EventBus
from copilot.llm.session_context import SessionContext
from copilot.ui.notes_card import NotesCard
from copilot.ui.notes_editor import NotesEditor
from copilot.ui.overlay import OverlayWindow
from copilot.config import load_config
from copilot.manual import ManualAskController, SelectionState
from copilot.ui.bridge import QtEventBridge


class FakeRuntime:
    def __init__(self):
        self.session_context = SessionContext()
        self.documents_calls = []

    def set_documents(self, documents):
        self.documents_calls.append(tuple(documents))


@pytest.fixture
def qt_app():
    return QApplication.instance() or QApplication([])


def test_editor_add_remove_and_over_limit(qt_app, tmp_path):
    runtime = FakeRuntime()
    editor = NotesEditor(runtime.session_context, runtime)
    editor.text.setPlainText("A useful note")
    assert editor.commit_pending()
    assert len(editor.context.documents()) == 1
    assert runtime.documents_calls[-1][0].text == "A useful note"

    editor.remove(0)
    assert len(editor.context.documents()) == 0

    editor.text.setPlainText("x" * 40001)
    assert not editor.commit_pending()
    assert editor.text.toPlainText()
    assert "exceed" in editor.message.text()


def test_editor_paste_empty_and_mixed_files(qt_app, tmp_path):
    runtime = FakeRuntime()
    editor = NotesEditor(runtime.session_context, runtime)
    clipboard = qt_app.clipboard()
    clipboard.clear()
    editor._paste()
    assert editor.message.text() == "Clipboard has no text."

    clipboard.setText("Pasted from clipboard")
    editor._paste()
    assert len(editor.context.documents()) == 1

    md = tmp_path / "facts.md"
    md.write_text("# Facts", encoding="utf-8")
    pdf = tmp_path / "facts.pdf"
    pdf.write_text("not text", encoding="utf-8")
    editor.add_paths([str(md), str(pdf)])
    assert len(editor.context.documents()) == 2
    assert "facts.pdf" in editor.message.text()


def test_card_button_states(qt_app):
    runtime = FakeRuntime()
    card = NotesCard(runtime.session_context, runtime)
    assert card.action.text() == "Skip, continue without notes"

    card.editor.text.setPlainText("Pending")
    assert card.action.text() == "Done"

    card.editor.commit_pending()
    assert card.action.text() == "Done, 1 note added"


def test_overlay_exposes_notes_card_on_startup(qt_app, tmp_path):
    bus = EventBus()
    runtime = FakeRuntime()
    runtime.event_bus = bus
    runtime.config = load_config()
    bridge = QtEventBridge(bus, runtime)
    selection = SelectionState()
    manual = ManualAskController(
        bus,
        runtime.manual_aggregator if hasattr(runtime, "manual_aggregator") else lambda: None,
        runtime.answer_service if hasattr(runtime, "answer_service") else lambda: None,
        language=lambda: "en",
    )
    window = OverlayWindow(
        runtime.config,
        runtime,
        bridge,
        type(
            "Store",
            (),
            {"window": None, "layout": {}, "save_layout": lambda *_: None},
        )(),
        tmp_path / "config.toml",
        lambda: None,
        lambda *_: None,
        lambda *_: None,
        manual,
        selection,
    )
    window.show()
    window.show_notes_card()
    assert window.notes_card.isVisible()
    assert window.splitter.isHidden()
