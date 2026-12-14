"""Show the real overlay with scripted events and no audio or network access."""

from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from copilot.core import initialize_application  # noqa: E402
from copilot.events import (  # noqa: E402
    AudioLevel,
    AnswerDelta,
    AnswerDone,
    AnswerStarted,
    ErrorEvent,
    QuestionDetected,
    StatusChanged,
    TranscriptFinal,
    TranscriptPartial,
    TurnCommitted,
)
from copilot.runtime import CoreRuntime  # noqa: E402
from copilot.ui.bridge import QtEventBridge  # noqa: E402
from copilot.ui.context_dialog import ContextDialog  # noqa: E402
from copilot.ui.overlay import OverlayWindow  # noqa: E402
from copilot.ui.settings_dialog import SettingsDialog  # noqa: E402
from copilot.ui.tray import TrayController  # noqa: E402
from copilot.user_settings import UserSettingsStore  # noqa: E402


def main() -> int:
    foundation = initialize_application()
    app = QApplication(sys.argv[:1])
    app.setApplicationName(foundation.application_name)
    app.setQuitOnLastWindowClosed(False)
    store = UserSettingsStore()
    store.load()
    config = store.merged_config(foundation.config, foundation.event_bus)
    runtime = CoreRuntime(config, foundation.config_path, foundation.event_bus)
    bridge = QtEventBridge(foundation.event_bus, runtime)
    if not runtime.start_thread():
        bridge.close()
        return 2
    window_holder = {}
    tray_holder = {}

    def save_settings(updated, previous) -> None:
        runtime.config = updated
        if updated.llm.mode != previous.llm.mode:
            runtime.set_mode(updated.llm.mode)

    def open_notes() -> None:
        ContextDialog(runtime.session_context, runtime, window_holder["window"]).exec()

    def open_settings() -> None:
        window = window_holder["window"]
        SettingsDialog(
            window.config,
            str(foundation.config_path),
            runtime,
            store,
            window._settings_saved,
            window,
        ).exec()

    def quit_app() -> None:
        runtime.shutdown(5)
        tray_holder["tray"].close()
        bridge.close()
        app.quit()

    window = OverlayWindow(
        config,
        runtime,
        bridge,
        store,
        foundation.config_path,
        lambda: None,
        save_settings,
        lambda _mode: None,
    )
    window.set_demo_mode()
    window_holder["window"] = window
    tray = TrayController(app, window, runtime, open_notes, open_settings, quit_app)
    tray_holder["tray"] = tray
    window.state_changed.connect(tray.update_status)
    window.show()

    def publish_demo_events() -> None:
        bus = foundation.event_bus
        bus.publish(StatusChanged("stt", "selected", "demo"))
        bus.publish(StatusChanged("stt", "ready", "demo"))
        bus.publish(StatusChanged("session", "listening", ""))
        for turn_id, text in enumerate(
            (
                "Today we review the launch timeline.",
                "Who owns the final migration checklist?",
                "The client is waiting for an update.",
                "Can engineering confirm the API version?",
                "We can ship after the security review.",
                "What is blocked before Friday?",
                "Please share the release notes.",
                "The next meeting starts at three.",
            ),
            start=1,
        ):
            bus.publish(
                TurnCommitted(
                    turn_id=turn_id,
                    text=text,
                    lang="en",
                    t_start=float(turn_id * 12),
                    t_end=float(turn_id * 12 + 8),
                    outcome="question" if turn_id in (2, 4, 6) else "dropped",
                )
            )
        bus.publish(TranscriptPartial("So the rollout could start next month", "en", 1.0))
        bus.publish(
            TranscriptFinal(
                "So the rollout could start next month?",
                "en",
                0.0,
                2.0,
            )
        )
        bus.publish(
            TurnCommitted(
                turn_id=1,
                text="So the rollout could start next month?",
                lang="en",
                t_start=0.0,
                t_end=2.0,
                outcome="question",
            )
        )
        bus.publish(
            QuestionDetected(
                "So the rollout could start next month?",
                "punctuation",
                question_id=1,
                turn_id=1,
                lang="en",
            )
        )
        bus.publish(AnswerStarted("1"))
        fragments = (
            "Yes — ",
            "we can target ",
            "next month, ",
            "subject to readiness.",
        )
        for index, text in enumerate(fragments):
            QTimer.singleShot(
                1100 + index * 450,
                lambda item=text: bus.publish(AnswerDelta("1", item)),
            )
        QTimer.singleShot(
            3100,
            lambda: bus.publish(
                AnswerDone(
                    "1",
                    {"first_token_s": 0.42, "total_s": 1.83, "truncated": 0.0},
                )
            ),
        )
        QTimer.singleShot(3800, lambda: bus.publish(StatusChanged("session", "paused", "")))
        QTimer.singleShot(4300, lambda: bus.publish(StatusChanged("session", "listening", "")))
        QTimer.singleShot(4800, lambda: bus.publish(AudioLevel(0.0)))
        QTimer.singleShot(5400, lambda: bus.publish(StatusChanged("stt", "ready", "local")))
        QTimer.singleShot(6500, lambda: bus.publish(StatusChanged("llm", "disabled", "Claude is disabled")))
        QTimer.singleShot(7500, lambda: bus.publish(ErrorEvent("demo", "Demo error state", False)))

    QTimer.singleShot(500, publish_demo_events)
    app.aboutToQuit.connect(quit_app)
    try:
        return app.exec()
    finally:
        if runtime._thread is not None:
            runtime.shutdown(5)
        tray.close()
        bridge.close()


if __name__ == "__main__":
    raise SystemExit(main())
