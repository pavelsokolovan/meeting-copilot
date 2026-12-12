import ctypes
import os

import pytest

pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QAbstractNativeEventFilter
from PySide6.QtWidgets import QApplication

from copilot.config import load_config
from copilot.event_bus import EventBus
from copilot.events import ErrorEvent, StatusChanged
from copilot.ui.hotkeys import (
    GlobalHotkeys,
    _NativeMessage,
    _WM_HOTKEY,
    register_actions,
)


def test_native_event_filter_overrides_qt_virtual_method():
    assert (
        GlobalHotkeys.nativeEventFilter
        is not QAbstractNativeEventFilter.nativeEventFilter
    )


@pytest.mark.skipif(os.name == "nt", reason="Avoid registering real system hotkeys.")
def test_native_event_filter_dispatches_registered_command():
    app = QApplication.instance() or QApplication([])
    hotkeys = GlobalHotkeys(app, EventBus(), load_config().ui.hotkeys, {})
    called = []
    hotkeys._ids = {3: "pause"}
    hotkeys.actions = {"pause": lambda: called.append("pause")}
    message = _NativeMessage()
    message.message = _WM_HOTKEY
    message.wParam = 3

    handled, result = hotkeys.nativeEventFilter(
        b"windows_generic_MSG",
        ctypes.addressof(message),
    )

    assert (handled, result) == (True, 0)
    assert called == ["pause"]
    hotkeys.close()


def test_fake_backend_reports_conflict_with_combo_and_keeps_other_bindings():
    class FakeBackend:
        def __init__(self):
            self.registered = []

        def register(self, combo, callback):
            if combo == "ctrl+alt+q":
                raise OSError("in use")
            self.registered.append((combo, callback))

        def unregister_all(self):
            self.registered.clear()

    bus = EventBus()
    events = []
    bus.subscribe(StatusChanged, events.append)
    bus.subscribe(ErrorEvent, events.append)
    called = []
    backend = FakeBackend()

    failed = register_actions(
        backend,
        bus,
        (
            ("ask_last_one", "ctrl+alt+q", lambda: called.append("blocked")),
            ("ask_last", "ctrl+alt+a", lambda: called.append("working")),
        ),
    )

    assert failed == ("ask_last_one",)
    assert len(backend.registered) == 1
    backend.registered[0][1]()
    assert called == ["working"]
    assert events[0] == StatusChanged(
        "hotkeys",
        "error",
        "Global hotkey ctrl+alt+q for ask last one is unavailable "
        "(already registered by another app).",
    )
