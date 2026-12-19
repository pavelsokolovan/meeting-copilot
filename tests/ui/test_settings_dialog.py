import os
from concurrent.futures import Future

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QScrollArea

from copilot.config import load_config
from copilot.event_bus import EventBus
from copilot.ui.settings_dialog import SettingsDialog
from copilot.ui.styles import APP_STYLE, WINDOW


class FakeRuntime:
    def __init__(self):
        self.event_bus = EventBus()
        self.refreshes = 0

    def list_devices(self):
        future = Future()
        future.set_result([])
        return future

    def refresh_llm(self):
        self.refreshes += 1
        future = Future()
        future.set_result(True)
        return future


class Store:
    def save_overrides(self, _overrides):
        return None


@pytest.fixture
def app():
    application = QApplication.instance() or QApplication([])
    application.setStyleSheet(APP_STYLE)
    yield application


def test_settings_scroll_viewport_uses_dark_background(app):
    dialog = SettingsDialog(
        load_config(),
        "config.toml",
        FakeRuntime(),
        Store(),
        lambda _config: None,
    )
    app.processEvents()
    scroll = dialog.findChild(QScrollArea, "settingsScroll")

    assert scroll is not None
    assert scroll.viewport().palette().window().color() == QColor(WINDOW)
    dialog.close()


def test_saving_anthropic_key_refreshes_active_llm(app, monkeypatch):
    runtime = FakeRuntime()
    dialog = SettingsDialog(
        load_config(),
        "config.toml",
        runtime,
        Store(),
        lambda _config: None,
    )
    monkeypatch.setattr(
        "copilot.ui.settings_dialog.set_api_key",
        lambda _name, _value: None,
    )
    monkeypatch.setattr(
        "copilot.ui.settings_dialog.api_key_source",
        lambda _name, _path: "credential manager",
    )
    dialog._key_controls["ANTHROPIC_API_KEY"].setText("new-key")

    dialog._save_key("ANTHROPIC_API_KEY")

    assert runtime.refreshes == 1
    dialog.close()
