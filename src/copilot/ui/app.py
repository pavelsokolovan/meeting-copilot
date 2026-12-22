"""PySide6 application wiring for the optional overlay."""

from __future__ import annotations

import logging
import os
import sys
import time

from PySide6.QtCore import QtMsgType, qInstallMessageHandler
from PySide6.QtWidgets import QApplication, QMessageBox

from ..events import ErrorEvent
from ..manual import ManualAskController, SelectionState
from ..paths import FROZEN, user_dir
from ..runtime import CoreRuntime
from ..secrets import get_anthropic_api_key
from ..single_instance import acquire_single_instance
from ..stt.model_download import is_model_downloaded
from ..user_settings import UserSettingsStore
from .bridge import QtEventBridge
from .hotkeys import GlobalHotkeys
from .first_run import FirstRunSetupDialog, ModelDownloadDialog
from .overlay import OverlayWindow
from .styles import APP_STYLE
from .tray import TrayController


_logger = logging.getLogger("copilot.ui")


def _qt_message_handler(message_type, context, message) -> None:
    if message_type in {
        QtMsgType.QtWarningMsg,
        QtMsgType.QtCriticalMsg,
        QtMsgType.QtFatalMsg,
    }:
        _logger.warning("Qt warning: %s", message)


def run_overlay(foundation) -> int:
    """Run the overlay event loop using an initialized application foundation."""
    _logger.info("UI startup phase=create_application")
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(foundation.application_name)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(APP_STYLE)
    qInstallMessageHandler(_qt_message_handler)
    instance = acquire_single_instance()
    if instance is None:
        QMessageBox.information(
            None,
            "Meeting Copilot",
            "Meeting Copilot is already running.",
        )
        return 0

    store = UserSettingsStore()
    store.load(foundation.event_bus)
    config = store.merged_config(foundation.config, foundation.event_bus)

    setup_complete = user_dir() / "first-run-complete"
    if FROZEN and (
        not setup_complete.is_file()
        or not get_anthropic_api_key(foundation.config_path)
    ):
        setup = FirstRunSetupDialog(str(foundation.config_path))
        if setup.exec() != setup.DialogCode.Accepted:
            instance.close()
            return 0

    if FROZEN and not is_model_downloaded(config.stt.local.model):
        dialog = ModelDownloadDialog(config.stt.local.model)
        dialog.exec()
        if not is_model_downloaded(config.stt.local.model):
            QMessageBox.information(
                None,
                "Local transcription unavailable",
                "The local Whisper model is not installed. Deepgram can still "
                "transcribe audio; local transcription will be retried next time.",
            )

    _logger.info("UI startup phase=create_runtime")
    runtime = CoreRuntime(
        foundation.config,
        foundation.config_path,
        foundation.event_bus,
    )
    bridge = QtEventBridge(foundation.event_bus, runtime)
    _logger.info("UI startup phase=load_settings")
    runtime.config = config
    if not runtime.start_thread():
        QMessageBox.critical(
            None,
            "Meeting Copilot",
            "The core event loop could not be started.",
        )
        bridge.close()
        instance.close()
        return 2
    _logger.info("UI startup phase=create_window")

    closing = {"value": False}
    tray_ref: dict[str, TrayController] = {}
    hotkeys_ref: dict[str, GlobalHotkeys] = {}
    window_ref: dict[str, OverlayWindow] = {}
    selection_state = SelectionState()
    manual = ManualAskController(
        foundation.event_bus,
        runtime.manual_aggregator,
        runtime.answer_service,
        language=lambda: (
            (
                None
                if window_ref["window"].config.stt.auto_detect_language
                else window_ref["window"].config.stt.language
            )
            if "window" in window_ref
            else (None if config.stt.auto_detect_language else config.stt.language)
        ),
        last_turn_count=lambda: (
            window_ref["window"].config.detect.manual_last_turns
            if "window" in window_ref
            else config.detect.manual_last_turns
        ),
    )

    def persist_mode_or_language(mode: str | None) -> None:
        overrides = {
            section: dict(values) for section, values in store.overrides.items()
        }
        if mode is None:
            overrides.setdefault("stt", {})["language"] = (
                window_ref["window"].config.stt.language
            )
        else:
            overrides.setdefault("llm", {})["mode"] = mode
        try:
            store.save_overrides(overrides)
        except Exception as error:
            foundation.event_bus.publish(
                ErrorEvent(
                    "ui-settings",
                    f"Could not save setting ({type(error).__name__}).",
                    True,
                )
            )

    def save_settings(config, previous) -> None:
        runtime.config = config
        session = getattr(runtime, "_session", None)
        if session is not None and session.service is not None:
            session.service._auto_answer = config.detect.auto_answer
            session.service.set_settings(config.llm)
        active = window_ref["window"].view_model.state.session_state in {
            "listening",
            "paused",
        }
        language_changed = (
            config.stt.language != previous.stt.language
            or config.stt.auto_detect_language
            != previous.stt.auto_detect_language
        )
        restart_fields_changed = (
            config.audio.output_device != previous.audio.output_device
            or config.stt.backend != previous.stt.backend
            or config.stt.local.model != previous.stt.local.model
            or config.llm.model != previous.llm.model
        )
        mode_changed = config.llm.mode != previous.llm.mode
        mic_mode_changed = config.voice.mode != previous.voice.mode
        restart_accepted = False
        if active and language_changed:
            _track_future(runtime.restart(config=config), bus=foundation.event_bus)
            restart_accepted = True
        elif active and restart_fields_changed:
            choice = QMessageBox.question(
                window_ref["window"],
                "Restart listening?",
                "Some settings apply only after listening restarts. Restart now?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if choice == QMessageBox.StandardButton.Yes:
                _track_future(
                    runtime.restart(config=config),
                    bus=foundation.event_bus,
                )
                restart_accepted = True
        if mode_changed and not restart_accepted:
            runtime.set_mode(config.llm.mode)
        if mic_mode_changed and active:
            _track_future(runtime.set_mic_mode(config.voice.mode), bus=foundation.event_bus)

    def show_notes() -> None:
        window_ref["window"]._show_notes()

    def show_settings() -> None:
        window_ref["window"]._show_settings()

    def quit_app() -> None:
        if closing["value"]:
            return
        closing["value"] = True
        if "hotkeys" in hotkeys_ref:
            hotkeys_ref["hotkeys"].close()
        window_ref["window"]._save_geometry()
        started = time.monotonic()
        exited = runtime.shutdown(5)
        elapsed = time.monotonic() - started
        _logger.info("Shutdown duration_s=%.3f", elapsed)
        if not exited:
            # A running Whisper executor thread can otherwise keep Python alive.
            logging.shutdown()
            os._exit(0)
        tray_ref["tray"].close()
        bridge.close()
        app.quit()

    window = OverlayWindow(
        config,
        runtime,
        bridge,
        store,
        foundation.config_path,
        quit_app,
        save_settings,
        persist_mode_or_language,
        manual,
        selection_state,
    )
    window_ref["window"] = window
    tray = TrayController(
        app,
        window,
        runtime,
        show_notes,
        show_settings,
        quit_app,
    )
    tray_ref["tray"] = tray
    window.state_changed.connect(tray.update_status)

    def toggle_overlay() -> None:
        tray.toggle_overlay()

    def force_answer() -> None:
        manual.ask_last(1)

    def cancel_answer() -> None:
        manual.cancel()

    def copy_answer() -> None:
        window._copy_answer()

    def pause() -> None:
        if window.view_model.state.session_state == "paused":
            _track_future(
                runtime.resume(),
                bus=foundation.event_bus,
                no_result="No listening session is active.",
            )
        else:
            _track_future(
                runtime.pause(),
                bus=foundation.event_bus,
                no_result="No listening session is active.",
            )

    def ask_selected() -> None:
        selection = selection_state.get()
        manual.ask_selection(
            selection.text,
            selection.source_turn_ids,
            selection.lang,
        )

    hotkeys = GlobalHotkeys(
        app,
        foundation.event_bus,
        config.ui.hotkeys,
        {
            "toggle_overlay": toggle_overlay,
            "force_answer": force_answer,
            "cancel_answer": cancel_answer,
            "copy_answer": copy_answer,
            "pause": pause,
            "ask_last_one": lambda: manual.ask_last(1),
            "ask_last": manual.ask_configured_last,
            "ask_selected": ask_selected,
            "open_input": window.open_input,
            "cancel": manual.cancel,
            "regenerate": manual.regenerate,
        },
        config.hotkeys,
    )
    hotkeys_ref["hotkeys"] = hotkeys
    _logger.info("UI startup phase=ready")
    window.show()
    if not getattr(window, "demo_mode", False):
        window.show_notes_card()
    app.aboutToQuit.connect(quit_app)
    result = app.exec()
    instance.close()
    return result


def _track_future(future, *, bus, no_result: str | None = None) -> None:
    def finished(result) -> None:
        try:
            value = result.result()
            if value is False and no_result:
                bus.publish(ErrorEvent("ui-command", no_result, True))
        except Exception as error:
            bus.publish(
                ErrorEvent(
                    "ui-command",
                    f"UI command failed ({type(error).__name__}).",
                    True,
                )
            )

    future.add_done_callback(finished)
