"""Windows-only registered global hotkeys without a keyboard logging hook."""

from __future__ import annotations

import ctypes
import os
from collections.abc import Callable, Sequence
from typing import Protocol

from PySide6.QtCore import QAbstractNativeEventFilter

from ..event_bus import EventBus
from ..events import ErrorEvent, StatusChanged


_WM_HOTKEY = 0x0312
_MODIFIERS = {"alt": 0x0001, "ctrl": 0x0002, "shift": 0x0004, "win": 0x0008}


class HotkeyBackend(Protocol):
    """Small adapter contract for registering and releasing global shortcuts."""

    def register(self, combo: str, callback: Callable[[], None]) -> None: ...

    def unregister_all(self) -> None: ...


def register_actions(
    backend: HotkeyBackend,
    bus: EventBus,
    bindings: Sequence[tuple[str, str, Callable[[], None]]],
) -> tuple[str, ...]:
    """Register available bindings and report conflicts by action and combo."""
    failed = []
    for action, combo, callback in bindings:
        try:
            backend.register(combo, callback)
        except OSError:
            message = (
                f"Global hotkey {combo} for {action.replace('_', ' ')} is unavailable "
                "(already registered by another app)."
            )
            bus.publish(StatusChanged("hotkeys", "error", message))
            bus.publish(ErrorEvent("hotkeys", message, True))
            failed.append(action)
    return tuple(failed)


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _NativeMessage(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint),
        ("pt", _Point),
    ]


def _key_code(token: str) -> int:
    if len(token) == 1 and token.isascii() and token.isalnum():
        return ord(token.upper())
    if token.startswith("f") and token[1:].isdigit():
        return 0x70 + int(token[1:]) - 1
    if token == "space":
        return 0x20
    raise ValueError(f"Unsupported global hotkey key: {token}")


class GlobalHotkeys(QAbstractNativeEventFilter):
    """Register the configured key combinations and dispatch their commands."""

    def __init__(
        self,
        app,
        bus,
        hotkeys,
        actions,
        manual_hotkeys=None,
    ) -> None:
        super().__init__()
        self.app = app
        self.bus = bus
        self.actions = actions
        self._ids: dict[int, str] = {}
        self._closed = False
        legacy_names = (
            "toggle_overlay",
            "force_answer",
            "cancel_answer",
            "copy_answer",
            "pause",
        )
        manual_names = (
            "ask_last_one",
            "ask_last",
            "ask_selected",
            "open_input",
            "cancel",
            "regenerate",
        )
        if os.name != "nt":
            message = "Global hotkeys are available only on Windows."
            self.bus.publish(StatusChanged("hotkeys", "error", message))
            self.bus.publish(ErrorEvent("hotkeys", message, True))
            return
        bindings = []
        for settings, names in (
            (hotkeys, legacy_names),
            (manual_hotkeys, manual_names),
        ):
            if settings is None:
                continue
            for hotkey_name in names:
                combination = getattr(settings, hotkey_name, "")
                callback = self.actions.get(hotkey_name)
                if not combination or callback is None:
                    continue
                bindings.append((hotkey_name, combination, callback))
        register_actions(self, self.bus, bindings)
        if self._ids:
            self.app.installNativeEventFilter(self)
        if self._ids:
            self.bus.publish(StatusChanged("hotkeys", "ready", ""))

    @staticmethod
    def _register(hotkey_id: int, combination: str) -> None:
        parts = combination.split("+")
        modifiers = 0x4000
        key = None
        for part in parts:
            if part in _MODIFIERS:
                modifiers |= _MODIFIERS[part]
            else:
                key = _key_code(part)
        if key is None:
            raise ValueError("Global hotkey has no key.")
        if not ctypes.windll.user32.RegisterHotKey(None, hotkey_id, modifiers, key):
            raise OSError("RegisterHotKey failed")

    @staticmethod
    def _unregister(hotkey_id: int) -> None:
        ctypes.windll.user32.UnregisterHotKey(None, hotkey_id)

    def register(self, combo: str, callback) -> None:
        if os.name != "nt":
            raise OSError("Global hotkeys are available only on Windows.")
        hotkey_id = max(self._ids, default=0) + 1
        self._register(hotkey_id, combo)
        action_name = f"registered_{hotkey_id}"
        self._ids[hotkey_id] = action_name
        self.actions[action_name] = callback

    def unregister_all(self) -> None:
        if os.name == "nt":
            for hotkey_id in tuple(self._ids):
                self._unregister(hotkey_id)
        for action_name in self._ids.values():
            self.actions.pop(action_name, None)
        self._ids.clear()

    def nativeEventFilter(self, event_type, message) -> tuple[bool, int]:
        if self._closed or not self._ids:
            return False, 0
        try:
            native = ctypes.cast(
                ctypes.c_void_p(int(message)),
                ctypes.POINTER(_NativeMessage),
            ).contents
        except (TypeError, ValueError, OverflowError):
            return False, 0
        if native.message != _WM_HOTKEY:
            return False, 0
        action_name = self._ids.get(int(native.wParam))
        if action_name is None:
            return False, 0
        self.actions[action_name]()
        return True, 0

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.app.removeNativeEventFilter(self)
        self.unregister_all()
