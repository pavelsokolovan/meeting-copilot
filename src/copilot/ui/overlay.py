"""Non-activating always-on-top overlay window."""

from __future__ import annotations

import html
import logging
from time import perf_counter

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizeGrip,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .context_dialog import ContextDialog
from .settings_dialog import SettingsDialog
from .styles import APP_STYLE
from .viewmodel import OverlayViewModel
from ..events import ErrorEvent


_MODES = ("meeting_copilot", "sales", "language_helper", "interview_practice", "notes")
_LANGUAGES = ("pl", "en", "ru", "uk")
_logger = logging.getLogger("copilot.ui")


class OverlayWindow(QMainWindow):
    state_changed = Signal(str)

    def __init__(
        self,
        config,
        runtime,
        bridge,
        store,
        config_path,
        on_quit,
        on_settings_saved,
        on_mode_changed,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.runtime = runtime
        self.bridge = bridge
        self.store = store
        self.config_path = str(config_path)
        self.on_quit = on_quit
        self.on_settings_saved = on_settings_saved
        self.on_mode_changed = on_mode_changed
        self.view_model = OverlayViewModel(configured_backend=config.stt.backend)
        self._last_bridge_delta: float | None = None
        self._first_delta_pending = False
        self._rendered_heard: tuple[tuple[str, ...], str] | None = None
        self._rendered_answer: str | None = None
        self._rendered_question_ids: tuple[str, ...] | None = None
        self._question_strips: dict[str, QuestionStrip] = {}
        self.demo_mode = False
        self.setWindowTitle("Meeting Copilot")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMinimumSize(340, 470)
        self.setStyleSheet(APP_STYLE)
        self._build_ui()
        self._restore_geometry()
        self._connect_bridge()
        self._geometry_timer = QTimer(self)
        self._geometry_timer.setSingleShot(True)
        self._geometry_timer.setInterval(350)
        self._geometry_timer.timeout.connect(self._save_geometry)
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(500)
        self._tick_timer.timeout.connect(self._tick)
        self._tick_timer.start()
        self.setWindowOpacity(config.ui.opacity)
        self._apply_font_size(config.ui.font_size)
        self._render()

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 8, 8, 8)
        root.setSpacing(6)
        self.header = DraggableHeader(self)
        self.header.setCursor(Qt.CursorShape.SizeAllCursor)
        header = QVBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(3)
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        self.dot = QLabel("●")
        self.dot.setFixedWidth(18)
        self.status = QLabel("Idle")
        self.level = QProgressLevel()
        self.backend = QPushButton("STT")
        self.backend.setMaximumWidth(76)
        self.backend.setToolTip(
            "Cloud audio is sent to Deepgram when Deepgram is active."
        )
        self.backend.clicked.connect(self._toggle_backend)
        self.mode = QComboBox()
        self.mode.setMaximumWidth(112)
        self.mode.addItems(_MODES)
        self.mode.setCurrentText(self.config.llm.mode)
        self.mode.currentTextChanged.connect(self._change_mode)
        self.language = QComboBox()
        self.language.setMaximumWidth(58)
        self.language.addItems(_LANGUAGES)
        self.language.setCurrentText(self.config.stt.language)
        self.language.currentTextChanged.connect(self._change_language)
        self.start_button = QPushButton("Start")
        self.start_button.setMaximumWidth(58)
        self.start_button.setToolTip(
            "Start system-audio capture. Use only with required participant consent; "
            "the overlay is visible in screen sharing."
        )
        self.start_button.clicked.connect(self._toggle_listening)
        self.notes_button = QPushButton("Notes")
        self.notes_button.setMaximumWidth(68)
        self.notes_button.setToolTip(
            "Add session-only notes. Notes and questions are sent to Anthropic "
            "when Claude answers."
        )
        self.notes_button.clicked.connect(self._show_notes)
        self.settings_button = QPushButton("Settings")
        self.settings_button.setMaximumWidth(78)
        self.settings_button.clicked.connect(self._show_settings)
        self.hide_button = QPushButton("×")
        self.hide_button.setFixedWidth(26)
        self.hide_button.clicked.connect(self.hide)
        for widget in (
            self.dot,
            self.status,
            self.level,
            self.backend,
            self.mode,
            self.language,
            self.start_button,
            self.hide_button,
        ):
            controls.addWidget(widget)
        actions.addStretch(1)
        actions.addWidget(self.notes_button)
        actions.addWidget(self.settings_button)
        header.addLayout(controls)
        header.addLayout(actions)
        root.addWidget(self.header)
        self.banner = QLabel()
        self.banner.setTextFormat(Qt.TextFormat.PlainText)
        self.banner.setObjectName("banner")
        self.banner.setWordWrap(True)
        self.banner.hide()
        root.addWidget(self.banner)
        self.heard_title = QLabel("HEARD")
        self.heard_title.setObjectName("muted")
        root.addWidget(self.heard_title)
        self.heard = QTextBrowser()
        self.heard.setOpenExternalLinks(False)
        self.heard.setMinimumHeight(55)
        root.addWidget(self.heard, 2)
        self.questions_title = QLabel("QUESTIONS · latest 3")
        self.questions_title.setObjectName("muted")
        root.addWidget(self.questions_title)
        self.questions_container = QWidget()
        self.questions_layout = QVBoxLayout(self.questions_container)
        self.questions_layout.setContentsMargins(0, 0, 0, 0)
        self.questions_layout.setSpacing(3)
        root.addWidget(self.questions_container)
        self.answer_title = QLabel("ANSWER")
        self.answer_title.setObjectName("muted")
        root.addWidget(self.answer_title)
        self.answer = QTextBrowser()
        self.answer.setOpenExternalLinks(False)
        root.addWidget(self.answer, 3)
        footer = QVBoxLayout()
        footer_buttons = QHBoxLayout()
        self.pause_button = QPushButton("Pause")
        self.pause_button.clicked.connect(self._toggle_pause)
        self.cancel_button = QPushButton("Cancel answer")
        self.cancel_button.clicked.connect(
            lambda: self._run_future(
                self.runtime.cancel_answer(
                    self.view_model.state.selected_question_id
                ),
                no_result="The selected question has no answer in progress.",
            )
        )
        self.regenerate_button = QPushButton("Regenerate")
        self.regenerate_button.clicked.connect(
            lambda: self._regenerate_selected("same")
        )
        self.shorter_button = QPushButton("Shorter")
        self.shorter_button.clicked.connect(
            lambda: self._regenerate_selected("shorter")
        )
        self.longer_button = QPushButton("Longer")
        self.longer_button.clicked.connect(
            lambda: self._regenerate_selected("longer")
        )
        self.copy_button = QPushButton("Copy")
        self.copy_button.clicked.connect(self._copy_answer)
        self.timing = QLabel()
        self.timing.setObjectName("muted")
        for widget in (
            self.pause_button,
            self.cancel_button,
            self.regenerate_button,
            self.shorter_button,
            self.longer_button,
            self.copy_button,
        ):
            footer_buttons.addWidget(widget)
        footer.addLayout(footer_buttons)
        footer.addWidget(self.timing)
        root.addLayout(footer)
        grip_layout = QHBoxLayout()
        grip_layout.addStretch(1)
        grip_layout.addWidget(QSizeGrip(central))
        root.addLayout(grip_layout)
        self.setCentralWidget(central)

    def _connect_bridge(self) -> None:
        self.bridge.audio_level.connect(self._on_audio_level)
        self.bridge.transcript_partial.connect(self._on_partial)
        self.bridge.transcript_final.connect(self._on_final)
        self.bridge.question_detected.connect(self._on_question)
        self.bridge.answer_started.connect(self._on_answer_started)
        self.bridge.answer_delta.connect(self._on_answer_delta)
        self.bridge.answer_done.connect(self._on_answer_done)
        self.bridge.answer_aborted.connect(self._on_answer_aborted)
        self.bridge.status_changed.connect(self._on_status)
        self.bridge.error_event.connect(self._on_error)

    def request_start(self) -> None:
        self._run_future(
            self.runtime.start_listening(),
            no_result="Listening could not be started.",
        )

    def _toggle_listening(self) -> None:
        if self.view_model.state.session_state in {"listening", "paused"}:
            self._run_future(
                self.runtime.stop_listening(),
                no_result="No listening session is active.",
            )
        elif self.view_model.state.session_state in {"idle", "error"}:
            self.request_start()

    def _toggle_pause(self) -> None:
        if self.view_model.state.session_state == "paused":
            self._run_future(
                self.runtime.resume(),
                no_result="No listening session is active.",
            )
        else:
            self._run_future(
                self.runtime.pause(),
                no_result="No listening session is active.",
            )

    def _toggle_backend(self) -> None:
        active = self.runtime.active_backend()
        if active not in {"local", "deepgram"}:
            self.runtime.event_bus.publish(
                ErrorEvent(
                    "ui-command",
                    "Start listening before switching the STT backend.",
                    True,
                )
            )
            return
        target = "local" if active == "deepgram" else "deepgram"
        self._run_future(self.runtime.switch_backend(target))

    def _change_mode(self, mode: str) -> None:
        self.config = self.config.model_copy(
            update={"llm": self.config.llm.model_copy(update={"mode": mode})}
        )
        self.runtime.config = self.config
        self.runtime.set_mode(mode)
        self.on_mode_changed(mode)

    def _change_language(self, language: str) -> None:
        if language != self.config.stt.language:
            self.config = self.config.model_copy(
                update={
                    "stt": self.config.stt.model_copy(update={"language": language})
                }
            )
            self.runtime.config = self.config
            if self.view_model.state.session_state in {"listening", "paused"}:
                self._run_future(self.runtime.restart(config=self.config))
            self.on_mode_changed(None)

    def _show_notes(self) -> None:
        ContextDialog(self.runtime.session_context, self.runtime, self).exec()

    def _show_settings(self) -> None:
        SettingsDialog(
            self.config,
            self.config_path,
            self.runtime,
            self.store,
            self._settings_saved,
            self,
        ).exec()

    def _settings_saved(self, config) -> None:
        previous = self.config
        self.config = config
        self.view_model.configured_backend = config.stt.backend
        self._apply_font_size(config.ui.font_size)
        self.setWindowOpacity(config.ui.opacity)
        self.mode.blockSignals(True)
        self.mode.setCurrentText(config.llm.mode)
        self.mode.blockSignals(False)
        self.language.blockSignals(True)
        self.language.setCurrentText(config.stt.language)
        self.language.blockSignals(False)
        self.on_settings_saved(config, previous)
        self._render()

    def _apply_font_size(self, size: int) -> None:
        font = self.font()
        font.setPointSize(size)
        self.setFont(font)

    def _run_future(self, future, *, no_result: str | None = None) -> None:
        def completed(result) -> None:
            try:
                value = result.result()
                if value is False and no_result:
                    self.runtime.event_bus.publish(
                        ErrorEvent("ui-command", no_result, True)
                    )
            except Exception as error:
                self.runtime.event_bus.publish(
                    ErrorEvent(
                        "ui-command",
                        f"Command failed ({type(error).__name__}).",
                        True,
                    )
                )

        future.add_done_callback(completed)

    def _regenerate_selected(self, style: str) -> None:
        question_id = self.view_model.state.selected_question_id
        if question_id is None:
            return
        self._run_future(
            self.runtime.regenerate(style, question_id),
            no_result="That question is no longer available for regeneration.",
        )

    def _on_audio_level(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_partial(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_final(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_question(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_answer_started(self, event) -> None:
        self.view_model.apply(event)
        self._first_delta_pending = True
        self._render()

    def _on_answer_delta(self, event, bridge_time: float) -> None:
        before = self.view_model.state.answer
        self.view_model.apply(event)
        if self._first_delta_pending and not before and self.view_model.state.answer:
            self._last_bridge_delta = bridge_time
            self._first_delta_pending = False
        self._render()
        if self._last_bridge_delta == bridge_time:
            _logger.info(
                "Answer first-text bridge latency_ms=%.3f",
                max(0.0, perf_counter() - bridge_time) * 1000,
            )

    def _on_answer_done(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_answer_aborted(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_status(self, event, backend) -> None:
        self.view_model.apply(event, active_backend=backend)
        self._render()

    def _on_error(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _tick(self) -> None:
        self.view_model.tick()
        self._render()

    def _render(self) -> None:
        state = self.view_model.state
        dot_colors = {
            "idle": "#7b8794",
            "starting": "#edc45c",
            "listening": "#55d69a",
            "paused": "#edc45c",
            "stopping": "#edc45c",
            "error": "#f05d5e",
        }
        self.dot.setStyleSheet(f"color: {dot_colors.get(state.session_state, '#7b8794')};")
        self.status.setText(state.status_text)
        self.level.setValue(int(state.level * 100))
        self.backend.setText(state.backend.title() if state.backend else "STT")
        backend_tooltips = {
            "deepgram": (
                "Active: Deepgram cloud. Click to switch to local Whisper; "
                "audio is sent to Deepgram while cloud STT is active."
            ),
            "local": (
                "Active: local Whisper. Click to switch to Deepgram cloud; "
                "captured audio will be sent to Deepgram."
            ),
        }
        self.backend.setToolTip(
            backend_tooltips.get(
                state.backend,
                "Start listening to activate STT. Use Settings to choose the "
                "default backend.",
            )
        )
        banner = state.error or (
            "No system audio detected — is the call playing on the selected output device?"
            if state.no_audio_warning
            else state.banner
        )
        self.banner.setText(banner)
        self.banner.setToolTip(state.banner_tooltip)
        self.banner.setVisible(bool(banner))
        heard_key = (tuple(state.heard), state.partial)
        if self._rendered_heard != heard_key:
            heard_text = "\n".join(state.heard)
            if state.partial:
                heard_lines = "<br>".join(html.escape(line) for line in state.heard)
                heard_text = (
                    f"{heard_lines}<br><i>{html.escape(state.partial)}</i>"
                    if heard_lines
                    else f"<i>{html.escape(state.partial)}</i>"
                )
                self.heard.setHtml(heard_text)
            else:
                self.heard.setPlainText(heard_text)
            self.heard.moveCursor(QTextCursor.MoveOperation.End)
            self.heard.ensureCursorVisible()
            self._rendered_heard = heard_key
        question = (
            tuple(item.question_id for item in state.questions)
        )
        if question != self._rendered_question_ids:
            while self.questions_layout.count():
                item = self.questions_layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            self._question_strips.clear()
            for card in state.questions:
                strip = QuestionStrip(
                    card,
                    lambda question_id: self._select_question(question_id),
                    self.questions_container,
                )
                self._question_strips[card.question_id] = strip
                self.questions_layout.addWidget(strip)
            self._rendered_question_ids = question
        for card in state.questions:
            strip = self._question_strips.get(card.question_id)
            if strip is not None:
                strip.update_card(card, card.question_id == state.selected_question_id)
        answer = state.answer.replace(" -  ", " •  ")
        if answer != self._rendered_answer:
            self.answer.setPlainText(answer)
            self.answer.moveCursor(QTextCursor.MoveOperation.End)
            self.answer.ensureCursorVisible()
            self._rendered_answer = answer
        self.timing.setText(state.timing_text)
        self.start_button.setText(
            "Stop"
            if state.session_state in {"listening", "paused"}
            else "Start"
        )
        busy = state.session_state in {"starting", "stopping"}
        self.start_button.setEnabled(not busy)
        for control in (self.mode, self.language, self.notes_button, self.settings_button):
            control.setEnabled(not busy)
        self.backend.setEnabled(
            not busy and state.session_state in {"listening", "paused"}
        )
        self.pause_button.setText("Resume" if state.session_state == "paused" else "Pause")
        self.pause_button.setEnabled(state.session_state in {"listening", "paused"})
        self.cancel_button.setEnabled(state.answer_active)
        can_regenerate = state.llm_enabled and state.selected_question_id is not None
        self.regenerate_button.setEnabled(can_regenerate)
        self.shorter_button.setEnabled(can_regenerate)
        self.longer_button.setEnabled(can_regenerate)
        self.copy_button.setEnabled(bool(state.answer))
        if self.demo_mode:
            self.start_button.setEnabled(False)
            self.pause_button.setEnabled(False)
            self.backend.setEnabled(False)
            if not state.error:
                self.banner.setText("Demo preview — no audio or STT session is active.")
                self.banner.setToolTip("")
                self.banner.show()
        self.state_changed.emit(state.session_state)
        self.update()

    def _select_question(self, question_id: str) -> None:
        if self.view_model.select_question(question_id):
            self._render()

    def set_demo_mode(self) -> None:
        self.demo_mode = True
        self._render()

    def _copy_answer(self) -> None:
        QApplication.clipboard().setText(self.view_model.state.answer)

    def _restore_geometry(self) -> None:
        saved = self.store.window
        primary = QApplication.primaryScreen()
        if saved:
            rect = QRect(
                saved["x"],
                saved["y"],
                saved["width"],
                saved["height"],
            )
            screens = primary.virtualSiblings() if primary else []
            if any(rect.intersects(screen.availableGeometry()) for screen in screens):
                self.setGeometry(rect)
                return
        bounds = primary.availableGeometry() if primary else QRect(0, 0, 1280, 800)
        width, height = 440, 580
        self.resize(width, height)
        self.move(bounds.right() - width - 18, bounds.top() + 50)

    def _save_geometry(self) -> None:
        rect = self.geometry()
        try:
            self.store.save_window(
                {
                    "x": rect.x(),
                    "y": rect.y(),
                    "width": rect.width(),
                    "height": rect.height(),
                }
            )
        except OSError as error:
            _logger.warning("Window geometry save failed class=%s", type(error).__name__)

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        if hasattr(self, "_geometry_timer"):
            self._geometry_timer.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_geometry_timer"):
            self._geometry_timer.start()

    def closeEvent(self, event) -> None:
        event.ignore()
        self.hide()


class DraggableHeader(QWidget):
    def __init__(self, window: OverlayWindow) -> None:
        super().__init__(window)
        self.window = window
        self._drag_offset: QPoint | None = None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = (
                event.globalPosition().toPoint()
                - self.window.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.window.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class QuestionStrip(QFrame):
    def __init__(self, card, on_select, parent=None) -> None:
        super().__init__(parent)
        self.question_id = card.question_id
        self._on_select = on_select
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self.question_label = QLabel()
        self.question_label.setWordWrap(True)
        self.reason_label = QLabel()
        self.reason_label.setObjectName("muted")
        self.status_label = QLabel()
        self.status_label.setObjectName("muted")
        for label in (self.question_label, self.reason_label, self.status_label):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        content = QVBoxLayout(self)
        content.setContentsMargins(8, 4, 8, 4)
        content.setSpacing(1)
        row = QHBoxLayout()
        row.addWidget(self.question_label, 1)
        row.addWidget(self.reason_label)
        content.addLayout(row)
        content.addWidget(self.status_label)
        self.update_card(card, False)

    def update_card(self, card, selected: bool) -> None:
        self.question_label.setText(card.text or "(question)")
        self.reason_label.setText(f"[{card.reason}]" if card.reason else "")
        status_text = {
            "waiting": "Waiting for answer",
            "answering": "Answering…",
            "answered": "Answered",
            "cancelled": "Cancelled",
            "failed": "Answer failed",
            "refused": "Claude declined",
            "superseded": "Replaced by a newer answer",
        }.get(card.status, card.status)
        self.status_label.setText(status_text)
        background = "#45402b" if selected else "#252c35"
        border = "#edc45c" if selected else "#465262"
        self.setStyleSheet(
            f"QuestionStrip {{ background: {background}; border: 1px solid {border}; "
            "border-radius: 5px; }"
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_select(self.question_id)
            event.accept()
            return
        super().mousePressEvent(event)


class QProgressLevel(QWidget):
    """Tiny no-focus audio level indicator."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QProgressBar

        self.bar = QProgressBar(self)
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)
        self.bar.setFixedSize(QSize(46, 9))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.bar)

    def setValue(self, value: int) -> None:
        self.bar.setValue(value)
