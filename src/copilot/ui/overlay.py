"""Non-activating always-on-top overlay window."""

from __future__ import annotations

import html
import logging
from time import perf_counter

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QTextBrowser,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .context_dialog import ContextDialog
from .settings_dialog import SettingsDialog
from .styles import APP_STYLE
from .viewmodel import OverlayViewModel
from ..events import ErrorEvent, SessionCleared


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
        manual_controller=None,
        selection_state=None,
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
        if manual_controller is None:
            from ..manual import ManualAskController

            manual_controller = ManualAskController(
                runtime.event_bus,
                runtime.manual_aggregator,
                runtime.answer_service,
                language=lambda: self.config.stt.language,
                last_turn_count=lambda: self.config.detect.manual_last_turns,
            )
        if selection_state is None:
            from ..manual import SelectionState

            selection_state = SelectionState()
        self.manual_controller = manual_controller
        self.selection_state = selection_state
        self.view_model = OverlayViewModel(
            configured_backend=config.stt.backend,
            retain_turns=config.detect.retain_turns,
        )
        self._last_bridge_delta: float | None = None
        self._first_delta_pending = False
        self._rendered_heard: tuple[tuple[str, ...], str] | None = None
        self._rendered_answer: str | None = None
        self._rendered_turns: tuple[tuple, ...] | None = None
        self._context_turn_id: int | None = None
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
        root.setContentsMargins(10, 8, 8, 2)
        root.setSpacing(4)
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
        self.clear_button = QPushButton("Clear")
        self.clear_button.setMaximumWidth(68)
        self.clear_button.setToolTip(
            "Clear the transcript, current answer, and session notes."
        )
        self.clear_button.clicked.connect(self._confirm_clear_session)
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
        actions.addWidget(self.clear_button)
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
        self.heard_panel = QFrame()
        self.heard_panel.setObjectName("heardPanel")
        self.heard_panel.setMinimumHeight(130)
        heard_layout = QVBoxLayout(self.heard_panel)
        heard_layout.setContentsMargins(0, 0, 0, 0)
        heard_layout.setSpacing(0)
        self.heard = TranscriptBrowser(self.heard_panel)
        self.heard.setOpenExternalLinks(False)
        self.heard.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.heard.setMinimumHeight(75)
        self.heard.setStyleSheet(
            "QTextBrowser { background: transparent; border: 0; padding: 7px; }"
        )
        self.heard.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.heard.anchorClicked.connect(self._on_transcript_link)
        self.heard.selection_released.connect(self._selection_released)
        self.heard.contextMenuRequested.connect(self._show_transcript_menu)
        self.heard.hover_changed.connect(self.view_model.turn_list.set_hovered)
        self.heard.verticalScrollBar().valueChanged.connect(self._on_transcript_scroll)
        heard_layout.addWidget(self.heard, 1)
        self.partial_label = QLabel()
        self.partial_label.setObjectName("liveTranscript")
        self.partial_label.setWordWrap(True)
        self.partial_label.hide()
        heard_layout.addWidget(self.partial_label)
        root.addWidget(self.heard_panel, 3)
        self.new_turns_button = QPushButton("↓ 0 new")
        self.new_turns_button.clicked.connect(self._scroll_to_latest)
        self.new_turns_button.hide()
        root.addWidget(self.new_turns_button)
        self.ask_selection_button = QPushButton("Ask ▶")
        self.ask_selection_button.setToolTip("Ask only the selected transcript text.")
        self.ask_selection_button.clicked.connect(self._ask_selection)
        self.ask_selection_button.hide()
        root.addWidget(self.ask_selection_button)
        answer_header = QHBoxLayout()
        self.answer_title = QLabel("ANSWER")
        self.answer_title.setObjectName("muted")
        self.asked_question = QLabel()
        self.asked_question.setObjectName("muted")
        self.asked_question.setWordWrap(True)
        answer_header.addWidget(self.answer_title)
        answer_header.addWidget(self.asked_question, 1)
        root.addLayout(answer_header)
        self.answer = QTextBrowser()
        self.answer.setOpenExternalLinks(False)
        root.addWidget(self.answer, 3)
        self.input_panel = QFrame()
        input_layout = QVBoxLayout(self.input_panel)
        input_layout.setContentsMargins(0, 0, 0, 0)
        self.input_text = QPlainTextEdit()
        self.input_text.setPlaceholderText("Type or paste what they said…")
        self.input_text.setMinimumHeight(60)
        input_layout.addWidget(self.input_text)
        input_buttons = QHBoxLayout()
        self.input_language = QComboBox()
        self.input_language.addItems(_LANGUAGES)
        self.input_language.setCurrentText(self.config.stt.language)
        send_button = QPushButton("Send")
        send_button.clicked.connect(self._send_input)
        paste_button = QPushButton("Paste")
        paste_button.clicked.connect(self._paste_input)
        clear_button = QPushButton("Clear")
        clear_button.clicked.connect(self.input_text.clear)
        input_cancel = QPushButton("Cancel")
        input_cancel.clicked.connect(self.close_input)
        input_buttons.addWidget(self.input_language)
        input_buttons.addStretch(1)
        for button in (send_button, paste_button, clear_button, input_cancel):
            input_buttons.addWidget(button)
        input_layout.addLayout(input_buttons)
        self.input_panel.hide()
        root.addWidget(self.input_panel)
        footer = QVBoxLayout()
        footer_buttons = QHBoxLayout()
        manual_buttons = QHBoxLayout()
        self.ask_last_button = QPushButton("Ask last")
        self.ask_last_button.clicked.connect(lambda: self.manual_controller.ask_last(1))
        self.ask_last_button.setToolTip(self._hotkey_tooltip(
            "Ask the last line.", self.config.hotkeys.ask_last_one
        ))
        self.last_two_button = QPushButton("Last 2")
        self.last_two_button.clicked.connect(lambda: self.manual_controller.ask_last(2))
        self.last_two_button.setToolTip(
            self._hotkey_tooltip(
                "Ask the last two lines.", self.config.hotkeys.ask_last
            )
            if self.config.detect.manual_last_turns == 2
            else "Ask the last two lines."
        )
        self.last_three_button = QPushButton("Last 3")
        self.last_three_button.clicked.connect(lambda: self.manual_controller.ask_last(3))
        self.last_three_button.setToolTip(
            self._hotkey_tooltip(
                "Ask the last three lines.", self.config.hotkeys.ask_last
            )
            if self.config.detect.manual_last_turns == 3
            else "Ask the last three lines."
        )
        self.type_button = QPushButton("Type…")
        self.type_button.clicked.connect(self.open_input)
        self.type_button.setToolTip(self._hotkey_tooltip(
            "Type or paste a question.", self.config.hotkeys.open_input
        ))
        self.help_button = QPushButton("?")
        self.help_button.setFixedWidth(36)
        self.help_button.setToolTip("Show keyboard shortcuts.")
        self.help_button.clicked.connect(self._show_hotkey_help)
        manual_widgets = (
            self.ask_last_button,
            self.last_two_button,
            self.last_three_button,
            self.type_button,
            self.help_button,
        )
        for widget in manual_widgets:
            widget.setObjectName("manualAction")
            widget.setMinimumWidth(0)
            manual_buttons.addWidget(widget, 0 if widget is self.help_button else 1)
        footer.addLayout(manual_buttons)
        self.pause_button = QPushButton("Pause")
        self.pause_button.clicked.connect(self._toggle_pause)
        self.cancel_button = QPushButton("Stop")
        self.cancel_button.setToolTip(self._hotkey_tooltip(
            "Stop the current answer.", self.config.hotkeys.cancel
        ))
        self.cancel_button.clicked.connect(self.manual_controller.cancel)
        self.regenerate_button = QPushButton("Regenerate")
        self.regenerate_button.setToolTip(self._hotkey_tooltip(
            "Regenerate the answer.", self.config.hotkeys.regenerate
        ))
        self.regenerate_button.clicked.connect(
            lambda: self.manual_controller.regenerate(
                "same",
                self.view_model.state.selected_question_id,
            )
        )
        self.shorter_button = QPushButton("Shorter")
        self.shorter_button.clicked.connect(
            lambda: self.manual_controller.regenerate(
                "shorter",
                self.view_model.state.selected_question_id,
            )
        )
        self.longer_button = QPushButton("Longer")
        self.longer_button.clicked.connect(
            lambda: self.manual_controller.regenerate(
                "longer",
                self.view_model.state.selected_question_id,
            )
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
        grip_layout.setContentsMargins(0, 0, 0, 0)
        grip_layout.setSpacing(0)
        grip_layout.addStretch(1)
        grip_layout.addWidget(QSizeGrip(central))
        root.addLayout(grip_layout)
        self.setCentralWidget(central)

    def _connect_bridge(self) -> None:
        self.bridge.audio_level.connect(self._on_audio_level)
        self.bridge.transcript_partial.connect(self._on_partial)
        self.bridge.transcript_final.connect(self._on_final)
        self.bridge.turn_committed.connect(self._on_turn_committed)
        self.bridge.question_detected.connect(self._on_question)
        self.bridge.answer_skipped.connect(self._on_answer_skipped)
        self.bridge.manual_ask_rejected.connect(self._on_manual_ask_rejected)
        self.bridge.session_cleared.connect(self._on_session_cleared)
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

    def _confirm_clear_session(self) -> None:
        choice = QMessageBox.question(
            self,
            "Clear session?",
            "This clears the transcript, current answer, and session notes, and "
            "cancels any answer in progress. Listening will continue. This "
            "cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if choice == QMessageBox.StandardButton.Yes:
            self._run_future(
                self.runtime.clear_session(),
                no_result="The session could not be cleared.",
            )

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
            self.input_language.setCurrentText(language)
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
        self.input_language.setCurrentText(config.stt.language)
        self.on_settings_saved(config, previous)
        self._render()

    def _apply_font_size(self, size: int) -> None:
        font = self.font()
        font.setPointSize(size)
        self.setFont(font)
        self.heard.setFont(font)
        self.heard.document().setDefaultFont(font)
        self.answer.setFont(font)
        self.answer.document().setDefaultFont(font)
        QTimer.singleShot(0, self._sync_manual_action_heights)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_manual_action_heights()

    def _sync_manual_action_heights(self) -> None:
        action_height = self.language.height() or self.language.sizeHint().height()
        central = self.centralWidget()
        if central is None:
            return
        for button in central.findChildren(QPushButton):
            button.setFixedHeight(action_height)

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

    def _on_audio_level(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_partial(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_final(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_turn_committed(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_question(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_answer_skipped(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_manual_ask_rejected(self, event) -> None:
        self.view_model.apply(event)
        self._render()

    def _on_session_cleared(self) -> None:
        self.view_model.apply(SessionCleared())
        self.selection_state.clear()
        if self.input_panel.isVisible():
            self.close_input()
        else:
            self.input_text.clear()
            self._input_source_turn_ids = ()
        self.ask_selection_button.hide()
        self._first_delta_pending = False
        self._last_bridge_delta = None
        self._rendered_turns = None
        self._rendered_answer = None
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

    def _on_transcript_link(self, url) -> None:
        action, _, raw_turn_id = url.toString().partition(":")
        if not raw_turn_id.isdecimal():
            return
        turn_id = int(raw_turn_id)
        row = next(
            (item for item in self.view_model.turn_list.rows
             if item.turn_id == turn_id),
            None,
        )
        if action == "ask":
            self.manual_controller.ask_turns((turn_id,))
        elif action == "edit" and row is not None:
            self.open_input(row.text, (turn_id,))

    def _selection_released(self) -> None:
        cursor = self.heard.textCursor()
        if not cursor.hasSelection():
            self.ask_selection_button.hide()
            return
        rows = self.view_model.turn_list.rows
        document = self.heard.document()
        selected_text = []
        selected_rows = []
        search_from = QTextCursor(document)
        for row in rows:
            row_cursor = document.find(row.text, search_from)
            if row_cursor.isNull():
                continue
            start = max(cursor.selectionStart(), row_cursor.selectionStart())
            end = min(cursor.selectionEnd(), row_cursor.selectionEnd())
            if end > start:
                fragment = QTextCursor(document)
                fragment.setPosition(start)
                fragment.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
                selected_text.append(fragment.selectedText())
                selected_rows.append(row)
            search_from.setPosition(row_cursor.selectionEnd())
        text = "\n".join(selected_text).strip()
        if not selected_rows:
            self.ask_selection_button.hide()
            return
        source_ids = tuple(row.turn_id for row in selected_rows)
        lang = self.language.currentText()
        self.selection_state.set(text, source_ids, lang)
        self.view_model.turn_list.set_selection(text, source_ids, lang)
        self.ask_selection_button.setVisible(bool(text.strip()))

    def _ask_selection(self) -> None:
        selection = self.selection_state.get()
        self.manual_controller.ask_selection(
            selection.text,
            selection.source_turn_ids,
            selection.lang,
        )
        self.ask_selection_button.hide()

    def _show_transcript_menu(self, point: QPoint) -> None:
        cursor = self.heard.cursorForPosition(point)
        row_index = cursor.blockNumber()
        rows = self.view_model.turn_list.rows
        if row_index < 0 or row_index >= len(rows):
            return
        row = rows[row_index]
        menu = QMenu(self)
        menu.addAction("Ask this line", lambda: self.manual_controller.ask_turns((row.turn_id,)))
        previous_count = min(3, row_index)
        for count in range(1, previous_count + 1):
            label = "Ask with previous line" if count == 1 else f"Ask with previous {count} lines"
            ids = self.view_model.turn_list.ids_with_previous(row.turn_id, count)
            menu.addAction(label, lambda turn_ids=ids: self.manual_controller.ask_turns(turn_ids))
        menu.addAction("Edit and ask…", lambda: self.open_input(row.text, (row.turn_id,)))
        menu.addAction("Copy text", lambda: QApplication.clipboard().setText(row.text))
        menu.exec(self.heard.mapToGlobal(point))

    def _on_transcript_scroll(self, value: int) -> None:
        scrollbar = self.heard.verticalScrollBar()
        is_up = scrollbar.maximum() - value > 6
        self.view_model.turn_list.set_scrolled_up(is_up)
        if not is_up:
            self.view_model.turn_list.scroll_to_latest()
        self._update_new_turns_button()

    def _scroll_to_latest(self) -> None:
        self.heard.verticalScrollBar().setValue(
            self.heard.verticalScrollBar().maximum()
        )
        self.view_model.turn_list.scroll_to_latest()
        self._update_new_turns_button()

    def _update_new_turns_button(self) -> None:
        count = self.view_model.turn_list.new_count
        self.new_turns_button.setText(f"↓ {count} new")
        self.new_turns_button.setVisible(count > 0)

    def open_input(
        self,
        text: str | None = None,
        source_turn_ids: tuple[int, ...] = (),
    ) -> None:
        if text is None:
            self.input_language.setCurrentText(self.config.stt.language)
            selection = self.selection_state.get()
            if selection.text:
                text = selection.text
                source_turn_ids = selection.source_turn_ids
                self.input_language.setCurrentText(selection.lang)
            elif self.view_model.turn_list.rows:
                latest = self.view_model.turn_list.rows[-1]
                text = latest.text
                source_turn_ids = (latest.turn_id,)
            else:
                text = ""
        else:
            self.input_language.setCurrentText(self.config.stt.language)
        self._input_source_turn_ids = tuple(source_turn_ids)
        self.input_text.setPlainText(text or "")
        if not source_turn_ids:
            self.input_language.setCurrentText(self.config.stt.language)
        self.input_panel.show()
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, False)
        self.show()
        self.input_text.setFocus(Qt.FocusReason.OtherFocusReason)

    def close_input(self) -> None:
        self.input_text.clearFocus()
        self.input_panel.hide()
        self.input_text.clear()
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
        self.show()
        self._input_source_turn_ids = ()
        self._rendered_turns = None
        self._render()

    def _send_input(self) -> None:
        text = self.input_text.toPlainText()
        if self._input_source_turn_ids:
            self.manual_controller.ask_selection(
                text,
                self._input_source_turn_ids,
                self.input_language.currentText(),
            )
        else:
            self.manual_controller.ask_text(text, self.input_language.currentText())
        self.close_input()

    def _paste_input(self) -> None:
        self.input_text.insertPlainText(QApplication.clipboard().text())

    def _show_hotkey_help(self) -> None:
        shortcuts = (
            ("Ask last line", self.config.hotkeys.ask_last_one),
            ("Ask configured number of lines", self.config.hotkeys.ask_last),
            ("Ask selected text", self.config.hotkeys.ask_selected),
            ("Open type box", self.config.hotkeys.open_input),
            ("Stop answer", self.config.hotkeys.cancel),
            ("Regenerate answer", self.config.hotkeys.regenerate),
        )
        text = "\n".join(
            f"{label}: {self._format_hotkey(combo) if combo else 'disabled'}"
            for label, combo in shortcuts
        )
        QToolTip.showText(
            QCursor.pos(),
            text,
            self.help_button,
            self.help_button.rect(),
            10000,
        )

    @staticmethod
    def _format_hotkey(combo: str) -> str:
        return " + ".join(part.title() if part != "ctrl" else "Ctrl" for part in combo.split("+"))

    @classmethod
    def _hotkey_tooltip(cls, label: str, combo: str) -> str:
        return f"{label} ({cls._format_hotkey(combo)})" if combo else label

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
        rows = self.view_model.turn_list.rows
        turns_key = tuple(
            (row.turn_id, row.text, row.lang, row.outcome, row.status, row.reason)
            for row in rows
        )
        if self._rendered_turns != turns_key:
            scrollbar = self.heard.verticalScrollBar()
            old_scroll = scrollbar.value()
            fragments = []
            for row in rows:
                status_text = {
                    "question": "Q",
                    "unclear": "Q·AI",
                    "manual": "Q·M",
                    "answering": "answering",
                    "answered": "answered",
                    "not_answered": "not answered",
                    "aborted": "stopped",
                    "superseded": "replaced",
                }.get(row.status, row.status)
                if row.status == "not_answered":
                    background, border, ask_color = "#49371c", "#ef9f32", "#ffb84d"
                elif row.reason == "manual" or row.status == "manual":
                    background, border, ask_color = "#20364a", "#63aee8", "#d7e1eb"
                elif row.status in {"question", "answering", "answered"}:
                    background, border, ask_color = "#20372d", "#55d69a", "#d7e1eb"
                else:
                    background, border, ask_color = "#252c35", "#465262", "#d7e1eb"
                ask_style = (
                    "background:#df8d26;color:#171b22;font-weight:bold;"
                    "padding:3px 8px;border-radius:4px;text-decoration:none"
                    if row.status == "not_answered"
                    else f"color:{ask_color};border:1px solid {border};"
                    "padding:3px 8px;border-radius:4px;text-decoration:none"
                )
                if row.reason == "manual":
                    status_text = (
                        "Q·M"
                        if row.status == "manual"
                        else f"Q·M · {status_text}"
                    )
                elif row.reason == "llm_gate":
                    status_text = (
                        "Q·AI"
                        if row.status in {"question", "unclear"}
                        else f"Q·AI · {status_text}"
                    )
                fragments.append(
                    f'<p style="margin:3px 1px;padding:9px 7px;min-height:36px;'
                    f'background:{background};border-left:3px solid {border};">'
                    f'<span style="color:#a4afbd">{row.turn_id} · '
                    f'{html.escape(status_text)}</span> &nbsp;'
                    f'{html.escape(row.text)}'
                    f' &nbsp; <a href="ask:{row.turn_id}" title="Ask this line" '
                    f'style="{ask_style}">Ask</a>'
                    f' &nbsp; <a href="edit:{row.turn_id}" title="Edit and ask" '
                    'style="display:inline-block;color:#d7e1eb;background:#354354;'
                    'border:1px solid #53667c;padding:1px 5px;border-radius:4px;'
                    'text-decoration:none;font-size:13px">✏</a>'
                    "</p>"
                )
            self.heard.setHtml("".join(fragments))
            if self.view_model.turn_list.hovered or self.view_model.turn_list.scrolled_up:
                scrollbar.setValue(min(old_scroll, scrollbar.maximum()))
            else:
                scrollbar.setValue(scrollbar.maximum())
                self.view_model.turn_list.scroll_to_latest()
            self._rendered_turns = turns_key
        self.partial_label.setText(
            "<b>LIVE · UNFINISHED</b><br>"
            f"<i>{html.escape(state.partial)}</i>"
            if state.partial
            else ""
        )
        self.partial_label.setVisible(bool(state.partial))
        answer = state.answer.replace(" -  ", " •  ")
        if answer != self._rendered_answer:
            self.answer.setPlainText(answer)
            self.answer.moveCursor(QTextCursor.MoveOperation.End)
            self.answer.ensureCursorVisible()
            self._rendered_answer = answer
        asked = (
            f'"{state.question}"  [{state.question_reason}]'
            if state.question
            else ""
        )
        self.asked_question.setText(asked)
        self.asked_question.setToolTip(state.question)
        self._update_new_turns_button()
        self.ask_selection_button.setVisible(
            self.ask_selection_button.isVisible()
            and bool(self.selection_state.get().text.strip())
        )
        self.timing.setText(state.timing_text)
        self.timing.setVisible(bool(state.timing_text))
        self.start_button.setText(
            "Stop"
            if state.session_state in {"listening", "paused"}
            else "Start"
        )
        busy = state.session_state in {"starting", "stopping"}
        self.start_button.setEnabled(not busy)
        for control in (
            self.mode,
            self.language,
            self.clear_button,
            self.notes_button,
            self.settings_button,
        ):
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


class TranscriptBrowser(QTextBrowser):
    selection_released = Signal()
    contextMenuRequested = Signal(object)
    hover_changed = Signal(bool)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.selection_released.emit()

    def contextMenuEvent(self, event) -> None:
        self.contextMenuRequested.emit(event.pos())
        event.accept()

    def enterEvent(self, event) -> None:
        self.hover_changed.emit(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.hover_changed.emit(False)
        super().leaveEvent(event)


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
