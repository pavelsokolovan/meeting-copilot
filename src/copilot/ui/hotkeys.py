"""Windows-only registered global hotkeys without a keyboard logging hook."""

from __future__ import annotations

import ctypes
import os

from PySide6.QtCore import QAbstractNativeEventFilter

from ..events import ErrorEvent


_WM_HOTKEY = 0x0312
_MODIFIERS = {"alt": 0x0001, "ctrl": 0x0002, "shift": 0x0004, "win": 0x0008}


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

    def __init__(self, app, bus, hotkeys, actions) -> None:
        super().__init__()
        self.app = app
        self.bus = bus
        self.actions = actions
        self._ids: dict[int, str] = {}
        self._closed = False
        if os.name != "nt":
            self.bus.publish(
                ErrorEvent("hotkeys", "Global hotkeys are available only on Windows.", True)
            )
            return
        for hotkey_name in (
            "toggle_overlay",
            "force_answer",
            "cancel_answer",
            "copy_answer",
            "pause",
        ):
            combination = getattr(hotkeys, hotkey_name)
            if not combination:
                continue
            try:
                self._register(len(self._ids) + 1, combination)
                self._ids[len(self._ids) + 1] = hotkey_name
            except OSError:
                self.bus.publish(
                    ErrorEvent(
                        "hotkeys",
                        f"Global hotkey for {hotkey_name.replace('_', ' ')} is unavailable (already registered by another app).",
                        True,
                    )
                )
        self.app.installNativeEventFilter(self)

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
        if os.name == "nt":
            for hotkey_id in self._ids:
                self._unregister(hotkey_id)
        self._ids.clear()
