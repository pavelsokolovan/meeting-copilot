import ctypes
import os

import pytest

pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QAbstractNativeEventFilter
from PySide6.QtWidgets import QApplication

from copilot.config import load_config
from copilot.event_bus import EventBus
from copilot.ui.hotkeys import (
    GlobalHotkeys,
    _NativeMessage,
    _WM_HOTKEY,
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
