"""Non-activating always-on-top overlay window."""

from __future__ import annotations

import logging
import os
from datetime import datetime
from time import perf_counter

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizeGrip,
    QSplitter,
    QTextBrowser,
    QToolTip,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from .context_dialog import ContextDialog
from .answer_card import AnswerCard
from .footer import OverlayFooter
from .notes_card import NotesCard
from .settings_dialog import SettingsDialog
from .styles import APP_STYLE, OK
from .transcript import TranscriptList
from .viewmodel import OverlayViewModel
from ..events import ErrorEvent, SessionCleared, StatusChanged
from ..events import AnswerPainted
from ..llm.session_context import SessionContext
from ..transcript import default_transcript_folder
from ..mic_stream import always_on_mic_available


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
                language=lambda: (
                    None
                    if self.config.stt.auto_detect_language
                    else self.config.stt.language
                ),
                last_turn_count=lambda: self.config.detect.manual_last_turns,
            )
        if selection_state is None:
            from ..manual import SelectionState

            selection_state = SelectionState()
        self.manual_controller = manual_controller
        self.selection_state = selection_state
        if not hasattr(self.runtime, "session_context"):
            self.runtime.session_context = SessionContext()
        self.view_model = OverlayViewModel(
            configured_backend=config.stt.backend,
            retain_turns=config.detect.retain_turns,
            auto_answer=config.detect.auto_answer,
        )
        self._last_bridge_delta: float | None = None
        self._first_delta_pending = False
        self._rendered_turns: tuple[tuple, ...] | None = None
        self._partial_pending: str | None = None
        self._partial_timer = QTimer(self)
        self._partial_timer.setSingleShot(True)
        self._partial_timer.setInterval(100)
        self._partial_timer.timeout.connect(self._render_partial_coalesced)
        self._start_timeout_timer = QTimer(self)
        self._start_timeout_timer.setSingleShot(True)
        self._start_timeout_timer.setInterval(50000)
        self._start_timeout_timer.timeout.connect(self._cancel_stuck_start)
        self._session_clock_start: datetime | None = None
        self._session_transcript_folder = (
            self.config.transcript.folder or str(default_transcript_folder())
        )
        self._session_mic_mode = (
            self.config.voice.mode
            if always_on_mic_available()
            else "hold"
        )
        warning_acknowledged = getattr(
            self.store, "mic_warning_acknowledged", lambda: False
        )
        self._always_on_warning_shown = bool(warning_acknowledged())
        self.view_model.state.mic_mode = self._session_mic_mode
        self.demo_mode = False
        self._notes_card_visible = False
        self._dismissed_banner_text = ""
        self.setWindowTitle("Meeting Copilot")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMinimumSize(360, 520)
        self.setStyleSheet(APP_STYLE)
        self._build_ui_redesign()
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

    def _add_banner(self, root) -> None:
        container = QFrame()
        container.setObjectName("banner")
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.banner = QLabel()
        self.banner.setTextFormat(Qt.TextFormat.PlainText)
        self.banner.setObjectName("bannerText")
        self.banner.setWordWrap(True)
        layout.addWidget(self.banner, 1)
        self.banner_close = QPushButton("×")
        self.banner_close.setObjectName("iconButton")
        self.banner_close.setAccessibleName("Dismiss warning")
        self.banner_close.setFixedSize(32, 32)
        self.banner_close.clicked.connect(self._dismiss_banner)
        layout.addWidget(self.banner_close)
        container.hide()
        self.banner_container = container
        root.addWidget(container)

    def _dismiss_banner(self) -> None:
        text = self.banner.text()
        self._dismissed_banner_text = text
        self.banner_container.hide()
        if self.view_model.state.banner == text:
            self.view_model.state.banner = ""
        if self.view_model.state.error == text:
            self.view_model.state.error = ""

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
        for language in _LANGUAGES:
            self.language.addItem(language.upper(), language)
        self.language.setCurrentIndex(
            self.language.findData(self.config.stt.language)
        )
        self.language.currentIndexChanged.connect(
            lambda index: self._change_language(self.language.itemData(index))
        )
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
        self._add_banner(root)

        self.notes_card = NotesCard(self.runtime.session_context, self.runtime)
        self.notes_card.action.clicked.connect(self._finish_notes_card_from_button)
        self.notes_card.hide()
        root.addWidget(self.notes_card, 1)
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
        self.partial_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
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
        self.type_button.clicked.connect(lambda: self.open_input())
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

    def _build_ui_redesign(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        self.header = DraggableHeader(self)
        header = QVBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(4)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self.dot = QLabel("●")
        self.dot.setObjectName("statusDot")
        self.dot.setFixedWidth(18)
        self.status = QLabel("Ready")
        self.status.setObjectName("status")
        self.level = QProgressLevel()
        top.addWidget(self.dot)
        top.addWidget(self.status)
        top.addWidget(self.level)
        top.addStretch(1)
        self.language = QComboBox()
        self.language.setAccessibleName("Transcript language")
        self.language.setObjectName("languageSelector")
        self.language.setMaximumWidth(56)
        for language in _LANGUAGES:
            self.language.addItem(language.upper(), language)
        self.language.setCurrentIndex(self.language.findData(self.config.stt.language))
        self.language.currentIndexChanged.connect(
            lambda index: self._change_language(self.language.itemData(index))
        )
        top.addWidget(self.language)
        self.menu_button = QPushButton("☰")
        self.menu_button.setObjectName("iconButton")
        self.menu_button.setAccessibleName("Main menu")
        self.menu_button.setToolTip("Main menu")
        self.menu_button.setFixedSize(48, 48)
        self.menu_button.clicked.connect(self._show_main_menu)
        top.addWidget(self.menu_button)
        self.hide_button = QPushButton("×")
        self.hide_button.setObjectName("iconButton")
        self.hide_button.setAccessibleName("Hide overlay")
        self.hide_button.setToolTip("Hide overlay")
        self.hide_button.setFixedSize(40, 48)
        self.hide_button.clicked.connect(self.hide)
        top.addWidget(self.hide_button)
        header.addLayout(top)
        subtitle_row = QHBoxLayout()
        subtitle_row.setContentsMargins(0, 0, 0, 0)
        self.subtitle = QLabel("Meeting copilot · Deepgram")
        self.subtitle.setObjectName("muted")
        self.ask_hint = QLabel("Hover a line, then click Ask")
        self.ask_hint.setObjectName("muted")
        subtitle_row.addWidget(self.subtitle)
        subtitle_row.addStretch(1)
        subtitle_row.addWidget(self.ask_hint)
        header.addLayout(subtitle_row)
        root.addWidget(self.header)

        self._add_banner(root)

        self.notes_card = NotesCard(self.runtime.session_context, self.runtime)
        self.notes_card.action.clicked.connect(self._finish_notes_card_from_button)
        self.notes_card.hide()
        root.addWidget(self.notes_card, 1)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        heard_panel = QFrame()
        heard_panel.setObjectName("heardPanel")
        heard_panel.setMinimumHeight(160)
        heard_layout = QVBoxLayout(heard_panel)
        heard_layout.setContentsMargins(0, 0, 0, 0)
        heard_layout.setSpacing(4)
        self.heard_panel = heard_panel
        self.heard = TranscriptList(heard_panel)
        self.heard.selection_released.connect(self._selection_released)
        self.heard.contextMenuRequested.connect(self._show_transcript_menu)
        self.heard.hover_changed.connect(self.view_model.turn_list.set_hovered)
        self.heard.verticalScrollBar().valueChanged.connect(self._on_transcript_scroll)
        heard_header = QHBoxLayout()
        heard_header.setContentsMargins(8, 6, 8, 0)
        self.heard_title = QLabel("Heard")
        self.heard_title.setObjectName("muted")
        self.transcript_save_button = QPushButton("Save")
        self.transcript_save_button.setAccessibleName("Transcript file saving")
        self.transcript_save_button.clicked.connect(
            self._transcript_save_button_clicked
        )
        heard_header.addWidget(self.heard_title)
        heard_header.addStretch(1)
        heard_header.addWidget(self.transcript_save_button)
        heard_layout.addLayout(heard_header)
        self.start_transcript_panel = QFrame()
        self.start_transcript_panel.setObjectName("startTranscriptPanel")
        start_transcript_layout = QVBoxLayout(self.start_transcript_panel)
        start_transcript_layout.setContentsMargins(8, 2, 8, 6)
        mic_mode_row = QHBoxLayout()
        mic_mode_label = QLabel("My microphone")
        self.mic_mode_selector = QComboBox()
        self.mic_mode_selector.addItem("Hold to talk", "hold")
        self.mic_mode_selector.addItem("Always on", "always")
        self.mic_mode_selector.setCurrentIndex(
            self.mic_mode_selector.findData(self._session_mic_mode)
        )
        if not always_on_mic_available():
            self.mic_mode_selector.model().item(1).setEnabled(False)
            self.mic_mode_selector.setCurrentIndex(
                self.mic_mode_selector.findData("hold")
            )
            self.mic_mode_selector.setToolTip(
                "Always on is unavailable because WebRTC VAD is not installed."
            )
        self.mic_mode_selector.activated.connect(
            self._start_mic_mode_changed
        )
        mic_mode_row.addWidget(mic_mode_label)
        mic_mode_row.addWidget(self.mic_mode_selector, 1)
        start_transcript_layout.addLayout(mic_mode_row)
        self.save_transcript_checkbox = QCheckBox(
            "Save transcript to file"
        )
        self.save_transcript_checkbox.setChecked(
            self.config.transcript.save_by_default
        )
        self.start_transcript_folder = QLabel(
            self._session_transcript_folder
        )
        self.start_transcript_folder.setObjectName("muted")
        self.start_transcript_folder.setToolTip(
            self._session_transcript_folder
        )
        self.change_transcript_folder_button = QPushButton("Change…")
        self.change_transcript_folder_button.clicked.connect(
            self._choose_start_transcript_folder
        )
        transcript_folder_row = QHBoxLayout()
        transcript_folder_row.addWidget(self.start_transcript_folder, 1)
        transcript_folder_row.addWidget(
            self.change_transcript_folder_button
        )
        start_transcript_layout.addWidget(self.save_transcript_checkbox)
        start_transcript_layout.addLayout(transcript_folder_row)
        heard_layout.addWidget(self.start_transcript_panel)
        heard_layout.addWidget(self.heard, 1)
        self.partial_label = QLabel()
        self.partial_label.setObjectName("liveTranscript")
        self.partial_label.setWordWrap(True)
        self.partial_label.hide()
        heard_layout.addWidget(self.partial_label)
        self.new_turns_button = QPushButton("↓ 0 new")
        self.new_turns_button.clicked.connect(self._scroll_to_latest)
        self.new_turns_button.hide()
        heard_layout.addWidget(self.new_turns_button)
        self.ask_selection_button = QPushButton("Ask selection")
        self.ask_selection_button.setObjectName("primaryButton")
        self.ask_selection_button.setToolTip("Ask only the selected text.")
        self.ask_selection_button.clicked.connect(self._ask_selection)
        self.ask_selection_button.hide()
        heard_layout.addWidget(self.ask_selection_button)
        self.splitter.addWidget(heard_panel)

        self.answer_card = AnswerCard()
        self.answer_card.setMinimumHeight(120)
        self.asked_question = self.answer_card.asked_question
        self.answer = self.answer_card.answer
        self.shorter_button = self.answer_card.shorter_button
        self.longer_button = self.answer_card.longer_button
        self.regenerate_button = self.answer_card.retry_button
        self.cancel_button = self.answer_card.stop_answer_button
        self.copy_button = self.answer_card.copy_button
        self.stop_answer_button = self.answer_card.stop_answer_button
        self.splitter.addWidget(self.answer_card)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)
        saved_answer_height = getattr(self.store, "layout", {}).get("answer_height", 280)
        self.splitter.setSizes([440, saved_answer_height])
        self.splitter.splitterMoved.connect(self._answer_height_changed)
        root.addWidget(self.splitter, 1)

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
        paste_button = QPushButton("Paste")
        clear_input_button = QPushButton("Clear")
        cancel_input_button = QPushButton("Cancel")
        send_button.clicked.connect(self._send_input)
        paste_button.clicked.connect(self._paste_input)
        clear_input_button.clicked.connect(self.input_text.clear)
        cancel_input_button.clicked.connect(self.close_input)
        input_buttons.addWidget(self.input_language)
        input_buttons.addStretch(1)
        input_buttons.addWidget(send_button)
        input_buttons.addWidget(paste_button)
        input_buttons.addWidget(clear_input_button)
        input_buttons.addWidget(cancel_input_button)
        input_layout.addLayout(input_buttons)
        self.input_panel.hide()
        root.addWidget(self.input_panel)

        self.footer = OverlayFooter()
        self.ask_last_button = self.footer.ask_last_button
        self.last_two_button = self.footer.last_two_button
        self.last_three_button = self.footer.last_three_button
        self.type_button = self.footer.type_button
        self.start_button = self.footer.start_button
        self.pause_button = self.footer.pause_button
        self.mic_button = self.footer.mic_button
        self.mic_mode_button = self.footer.mic_mode_button
        self.stop_listening_button = self.footer.stop_listening_button
        self.ask_last_button.setToolTip(self._hotkey_tooltip(
            "Ask the last line.", self.config.hotkeys.ask_last_one
        ))
        self.last_two_button.setToolTip(
            self._hotkey_tooltip("Ask the last two lines.", self.config.hotkeys.ask_last)
            if self.config.detect.manual_last_turns == 2
            else "Ask the last two lines."
        )
        self.last_three_button.setToolTip(
            self._hotkey_tooltip("Ask the last three lines.", self.config.hotkeys.ask_last)
            if self.config.detect.manual_last_turns == 3
            else "Ask the last three lines."
        )
        self.type_button.setToolTip(self._hotkey_tooltip(
            "Type or paste a question.", self.config.hotkeys.open_input
        ))
        self.start_button.setToolTip(
            "Start system-audio capture. Use only with required participant consent; "
            "the overlay is visible in screen sharing."
        )
        self.stop_answer_button.setToolTip(self._hotkey_tooltip(
            "Stop the current answer.", self.config.hotkeys.cancel
        ))
        self.regenerate_button.setToolTip(self._hotkey_tooltip(
            "Retry the answer.", self.config.hotkeys.regenerate
        ))
        self.ask_last_button.clicked.connect(lambda: self.manual_controller.ask_last(1))
        self.last_two_button.clicked.connect(lambda: self.manual_controller.ask_last(2))
        self.last_three_button.clicked.connect(lambda: self.manual_controller.ask_last(3))
        self.type_button.clicked.connect(lambda: self.open_input())
        self.start_button.clicked.connect(self.request_start)
        self.pause_button.clicked.connect(self._toggle_pause)
        self.mic_button.hold_started.connect(self._start_voice)
        self.mic_button.hold_ended.connect(self._stop_voice)
        self.mic_button.toggle_requested.connect(self._toggle_mic_muted)
        self.mic_button.mode_menu_requested.connect(self._show_mic_mode_menu)
        self.stop_listening_button.clicked.connect(self._toggle_listening)
        self.shorter_button.clicked.connect(lambda: self.manual_controller.regenerate("shorter", self.view_model.state.selected_question_id))
        self.longer_button.clicked.connect(lambda: self.manual_controller.regenerate("longer", self.view_model.state.selected_question_id))
        self.regenerate_button.clicked.connect(lambda: self.manual_controller.regenerate("same", self.view_model.state.selected_question_id))
        self.stop_answer_button.clicked.connect(self.manual_controller.cancel)
        self.copy_button.clicked.connect(self._copy_answer)
        root.addWidget(self.footer)

        self.notes_summary = QPushButton("No session notes · Add")
        self.notes_summary.clicked.connect(self._show_notes)
        root.insertWidget(root.count() - 1, self.notes_summary)
        self.notes_summary.hide()

        grip_layout = QHBoxLayout()
        grip_layout.setContentsMargins(0, 0, 0, 0)
        grip_layout.addStretch(1)
        grip_layout.addWidget(QSizeGrip(central))
        root.addLayout(grip_layout)
        self.setCentralWidget(central)

        self._connect_row_signals()

    def _connect_row_signals(self) -> None:
        self.heard.ask_requested.connect(
            lambda turn_id: self.manual_controller.ask_turns((turn_id,))
        )

    def _show_main_menu(self) -> None:
        menu = self._create_main_menu()
        menu.exec(self.menu_button.mapToGlobal(self.menu_button.rect().bottomLeft()))

    def _create_main_menu(self) -> QMenu:
        menu = QMenu(self)

        mode_menu = menu.addMenu("Mode")
        readable_modes = {
            "meeting_copilot": "Meeting copilot",
            "sales": "Sales",
            "language_helper": "Language helper",
            "interview_practice": "Interview practice",
            "notes": "Notes",
        }
        for mode in _MODES:
            action = mode_menu.addAction(readable_modes[mode])
            action.setCheckable(True)
            action.setChecked(self.config.llm.mode == mode)
            action.triggered.connect(lambda checked=False, value=mode: self._change_mode(value))
        mode_menu.menuAction().setText(
            f"Mode\t{readable_modes[self.config.llm.mode]}"
        )

        stt_menu = menu.addMenu("Speech engine")
        stt_menu.setEnabled(
            self.view_model.state.session_state in {"listening", "paused"}
        )
        active_backend = self.view_model.state.backend or (
            "local" if self.config.stt.backend == "local" else "deepgram"
        )
        for name, label in (("deepgram", "Deepgram"), ("local", "Local")):
            action = stt_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(active_backend == name)
            action.triggered.connect(lambda checked=False, value=name: self._switch_to_backend(value))
        stt_menu.setToolTipsVisible(True)
        for action in stt_menu.actions():
            action.setToolTip("Deepgram sends audio to the cloud")
        stt_menu.menuAction().setText(
            f"Speech engine\t{active_backend.title() if active_backend else 'Unavailable'}"
        )

        menu.addSeparator()
        menu.addAction("Session notes…", self._show_notes)
        menu.addAction("Settings…", self._show_settings)
        menu.addAction("Restart listening", self._restart_listening)
        menu.addAction("Open logs folder", self._open_logs_folder)
        menu.addAction("Keyboard shortcuts", self._show_hotkey_help)
        menu.addSeparator()
        clear_action = QWidgetAction(menu)
        clear_action.setText("Clear session…")
        clear_button = QPushButton("Clear session…")
        clear_button.setObjectName("dangerMenuItem")
        clear_button.setMinimumWidth(248)
        clear_button.clicked.connect(self._confirm_clear_session)
        clear_button.clicked.connect(menu.close)
        clear_action.setDefaultWidget(clear_button)
        menu.addAction(clear_action)
        menu.addAction("Quit", self.on_quit)
        menu.setMinimumWidth(280)
        return menu

    def _switch_to_backend(self, target: str) -> None:
        active = self.runtime.active_backend()
        if active not in {"deepgram", "local"}:
            self.runtime.event_bus.publish(
                ErrorEvent(
                    "ui-command",
                    "Start listening before switching the STT backend.",
                    True,
                )
            )
            return
        if target != active:
            self._run_future(self.runtime.switch_backend(target))

    def _toggle_auto_answer(self, enabled: bool) -> None:
        self.config = self.config.model_copy(
            update={
                "detect": self.config.detect.model_copy(update={"auto_answer": enabled})
            }
        )
        self.runtime.config = self.config
        session = getattr(self.runtime, "_session", None)
        if session is not None and session.service is not None:
            session.service._auto_answer = enabled
        self.view_model.auto_answer = enabled
        try:
            self.store.save_overrides({"detect": {"auto_answer": enabled}})
        except Exception:
            pass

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
        if not self.finish_notes_card():
            return
        self._session_transcript_folder = self.start_transcript_folder.text()
        self.runtime.start_listening(
            transcript_enabled=self.save_transcript_checkbox.isChecked(),
            transcript_folder=self._session_transcript_folder,
            mic_mode=self._session_mic_mode,
        )
        self._start_timeout_timer.start()

    def _start_mic_mode_changed(self, index: int) -> None:
        mode = self.mic_mode_selector.itemData(index)
        if mode == "always" and not self._confirm_always_on():
            self.mic_mode_selector.setCurrentIndex(
                self.mic_mode_selector.findData("hold")
            )
            mode = "hold"
        self._session_mic_mode = mode

    def _confirm_always_on(self) -> bool:
        if self._always_on_warning_shown:
            return True
        choice = QMessageBox.information(
            self,
            "Use a headset",
            "Use a headset, or other people's voices may be recorded as yours.",
            QMessageBox.StandardButton.Ok
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Ok,
        )
        if choice != QMessageBox.StandardButton.Ok:
            return False
        self._always_on_warning_shown = True
        acknowledge = getattr(
            self.store, "acknowledge_mic_warning", None
        )
        if acknowledge is not None:
            try:
                acknowledge()
            except OSError:
                self.runtime.event_bus.publish(
                    ErrorEvent(
                        "ui-settings",
                        "The headset warning could not be remembered.",
                        True,
                    )
                )
        return True

    def _toggle_mic_muted(self) -> None:
        self._run_future(
            self.runtime.toggle_mic_muted(),
            no_result="The microphone state could not be changed.",
        )

    def _show_mic_mode_menu(self) -> None:
        menu = QMenu(self)
        hold = menu.addAction("○ Hold to talk")
        always = menu.addAction("○ Always on")
        hold.setCheckable(True)
        always.setCheckable(True)
        hold.setChecked(self.view_model.state.mic_mode == "hold")
        always.setChecked(self.view_model.state.mic_mode == "always")
        always.setEnabled(always_on_mic_available())
        hold.triggered.connect(
            lambda _checked=False: self._set_active_mic_mode("hold")
        )
        always.triggered.connect(
            lambda _checked=False: self._set_active_mic_mode("always")
        )
        menu.exec(
            self.mic_mode_button.mapToGlobal(
                self.mic_mode_button.rect().bottomLeft()
            )
        )

    def _set_active_mic_mode(self, mode: str) -> None:
        if mode == "always" and not self._confirm_always_on():
            return
        self._session_mic_mode = mode
        self._run_future(
            self.runtime.set_mic_mode(mode),
            no_result="The microphone mode could not be changed.",
        )

    def _transcript_save_button_clicked(self) -> None:
        state = self.view_model.state
        if state.transcript_state == "off":
            self._run_future(
                self.runtime.set_transcript_enabled(
                    True,
                    self._session_transcript_folder,
                ),
                no_result="The transcript could not be saved.",
            )
            return
        menu = QMenu(self)
        if state.transcript_state == "error":
            menu.addAction("Retry", self._retry_transcript)
            menu.addAction(
                "Choose folder…",
                self._choose_active_transcript_folder,
            )
        else:
            open_file = menu.addAction("Open file", self._open_transcript_file)
            open_folder = menu.addAction(
                "Open folder",
                self._open_transcript_folder,
            )
            open_file.setEnabled(bool(state.transcript_path))
            open_folder.setEnabled(bool(state.transcript_path))
            menu.addAction("Stop saving", self._stop_transcript)
        menu.exec(
            self.transcript_save_button.mapToGlobal(
                self.transcript_save_button.rect().bottomLeft()
            )
        )

    def _retry_transcript(self) -> None:
        self._run_future(
            self.runtime.retry_transcript(),
            no_result="The transcript could not be retried.",
        )

    def _stop_transcript(self) -> None:
        self._run_future(
            self.runtime.set_transcript_enabled(False),
            no_result="Transcript saving could not be stopped.",
        )

    def _choose_start_transcript_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Choose transcript folder",
            self._session_transcript_folder,
        )
        if selected:
            self._set_session_transcript_folder(selected)

    def _choose_active_transcript_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Choose transcript folder",
            self._session_transcript_folder,
        )
        if selected:
            self._set_session_transcript_folder(selected)
            self._run_future(
                self.runtime.set_transcript_enabled(True, selected),
                no_result="The transcript folder could not be changed.",
            )

    def _set_session_transcript_folder(self, folder: str) -> None:
        self._session_transcript_folder = folder
        self.start_transcript_folder.setText(folder)
        self.start_transcript_folder.setToolTip(folder)

    def _open_transcript_file(self) -> None:
        path = self.view_model.state.transcript_path
        if path and os.path.isfile(path):
            self._startfile(path)

    def _open_transcript_folder(self) -> None:
        path = self.view_model.state.transcript_path
        if path and os.path.isdir(os.path.dirname(path)):
            self._startfile(os.path.dirname(path))

    def _startfile(self, path: str) -> None:
        try:
            os.startfile(path)
        except OSError as error:
            self.runtime.event_bus.publish(
                ErrorEvent(
                    "ui-command",
                    f"Could not open {path} ({type(error).__name__}).",
                    True,
                )
            )

    def _start_voice(self) -> None:
        start_voice = getattr(self.runtime, "start_voice", None)
        if start_voice is not None:
            start_voice()

    def _stop_voice(self) -> None:
        stop_voice = getattr(self.runtime, "stop_voice", None)
        if stop_voice is not None:
            stop_voice()

    def _cancel_stuck_start(self) -> None:
        self.runtime.event_bus.publish(
            ErrorEvent(
                "session",
                "Listening startup is taking too long; cancelling.",
                True,
            )
        )
        self._run_future(
            self.runtime.cancel_start_listening(),
            no_result="Listening startup could not be cancelled.",
        )

    def _toggle_listening(self) -> None:
        if self.view_model.state.session_state == "starting":
            self._start_timeout_timer.stop()
            self._run_future(
                self.runtime.cancel_start_listening(),
                no_result="Listening startup could not be cancelled.",
            )
            return
        if self.view_model.state.session_state in {"listening", "paused"}:
            self.mic_button.end_hold()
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
            self.mic_button.end_hold()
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
        self.refresh_notes_summary()

    def show_notes_card(self) -> None:
        if self.demo_mode:
            return
        self._notes_card_visible = True
        self.notes_card.editor.refresh()
        self.notes_card.refresh_action()
        self.notes_card.show()
        self.splitter.hide()
        self.input_panel.hide()
        self.footer.hide()
        self.notes_summary.hide()
        self.ask_hint.hide()
        self._update_focus_policy()

    def _finish_notes_card_from_button(self) -> None:
        self.finish_notes_card()

    def finish_notes_card(self) -> bool:
        if not self._notes_card_visible:
            return True
        if not self.notes_card.editor.commit_pending():
            return False
        self._notes_card_visible = False
        self.notes_card.hide()
        self.splitter.show()
        self.footer.show()
        self.ask_hint.show()
        self._update_focus_policy()
        self.refresh_notes_summary()
        self._render()
        return True

    def refresh_notes_summary(self) -> None:
        count = len(self.runtime.session_context.documents())
        if count == 0:
            text = "No session notes · Add"
        elif count == 1:
            text = "Session notes: 1 · Edit"
        else:
            text = f"Session notes: {count} · Edit"
        self.notes_summary.setText(text)
        state = self.view_model.state.session_state
        visible = (
            not self._notes_card_visible
            and state in {"idle", "error"}
        )
        self.notes_summary.setVisible(visible)

    def _update_focus_policy(self) -> None:
        accepts_focus = self._notes_card_visible or self.input_panel.isVisible()
        was_visible = self.isVisible()
        self.setWindowFlag(
            Qt.WindowType.WindowDoesNotAcceptFocus,
            not accepts_focus,
        )
        if was_visible:
            self.show()

    def _show_settings(self) -> None:
        SettingsDialog(
            self.config,
            self.config_path,
            self.runtime,
            self.store,
            self._settings_saved,
            self,
        ).exec()
        self.refresh_notes_summary()

    def _open_logs_folder(self) -> None:
        from ..session_log import default_sessions_directory

        folder = default_sessions_directory()
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(folder))

    def _restart_listening(self) -> None:
        if self.view_model.state.session_state in {"starting", "stopping"}:
            self.runtime.restart_listening()
        else:
            self.runtime.restart(config=self.config)
        self._start_timeout_timer.start()

    def _settings_saved(self, config) -> None:
        previous = self.config
        self.config = config
        self.view_model.configured_backend = config.stt.backend
        self._apply_font_size(config.ui.font_size)
        self.setWindowOpacity(config.ui.opacity)
        self.language.blockSignals(True)
        self.language.setCurrentIndex(self.language.findData(config.stt.language))
        self.language.blockSignals(False)
        self.input_language.setCurrentText(self._default_typed_language())
        self._apply_language_mode()
        if self.view_model.state.session_state in {"idle", "error"}:
            self.save_transcript_checkbox.setChecked(
                config.transcript.save_by_default
            )
            self._set_session_transcript_folder(
                config.transcript.folder or str(default_transcript_folder())
            )
            self._session_mic_mode = (
                config.voice.mode if always_on_mic_available() else "hold"
            )
            self.mic_mode_selector.blockSignals(True)
            self.mic_mode_selector.setCurrentIndex(
                self.mic_mode_selector.findData(
                    config.voice.mode
                    if always_on_mic_available()
                    else "hold"
                )
            )
            self.mic_mode_selector.blockSignals(False)
        self.on_settings_saved(config, previous)
        self._render()

    def _apply_font_size(self, size: int) -> None:
        font = self.font()
        font.setPointSize(size)
        self.setFont(font)
        self.heard.setFont(font)
        self.answer.setFont(font)
        for _, widget in getattr(self.heard, "_widgets", {}).values():
            widget.text_label.setFont(font)
        QTimer.singleShot(0, self._sync_manual_action_heights)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_manual_action_heights()

    def _sync_manual_action_heights(self) -> None:
        action_height = 36
        central = self.centralWidget()
        if central is None:
            return
        for button in central.findChildren(QPushButton):
            if hasattr(self, "notes_card") and button is self.notes_card.action:
                button.setFixedHeight(52)
                continue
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
        # AudioLevel only needs to update the level indicator.
        if hasattr(self, "level"):
            self.level.setValue(int(getattr(event, "rms", 0.0) * 100))

    def _on_partial(self, event) -> None:
        self.view_model.apply(event)
        self._partial_pending = event.text
        self._render_live_transcript()
        if not self._partial_timer.isActive():
            self._partial_timer.start()

    def _render_partial_coalesced(self) -> None:
        if self._partial_pending is not None:
            self._partial_pending = None
            self._render_live_transcript()

    def _render_live_transcript(self) -> None:
        state = self.view_model.state
        text = state.partial
        if state.voice_state == "recording":
            text = "● Recording your voice, release to finish"
        elif state.voice_state == "transcribing":
            text = "Transcribing your reply…"
        elif state.voice_notice:
            text = state.voice_notice
        elif state.mic_notice:
            text = state.mic_notice
        self.partial_label.setText(text)
        self.partial_label.setVisible(bool(text))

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
        if hasattr(self, "notes_card"):
            self.notes_card.editor.discard_pending()
            self.notes_card.editor.refresh()
            self.notes_card.refresh_action()
        if self.input_panel.isVisible():
            self.close_input()
        else:
            self.input_text.clear()
            self._input_source_turn_ids = ()
        self.ask_selection_button.hide()
        self._first_delta_pending = False
        self._last_bridge_delta = None
        self._rendered_turns = None
        self._render()
        self.refresh_notes_summary()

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
            self.runtime.event_bus.publish(
                AnswerPainted(str(event.question_id), perf_counter())
            )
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
        if event.component == "session" and event.state in {
            "stopping",
            "idle",
            "error",
        }:
            self.mic_button.end_hold()
        if event.component == "session" and event.state == "starting":
            self._session_clock_start = datetime.now().astimezone()
            self.heard.set_clock_start(self._session_clock_start)
            self.view_model.state.mic_mode = self._session_mic_mode
            self.view_model.state.mic_state = (
                "muted" if self._session_mic_mode == "always" else "muted"
            )
        if (
            event.component == "session"
            and event.state in {"listening", "idle", "error"}
        ):
            self._start_timeout_timer.stop()
        if event.component == "session" and event.state == "idle":
            self.save_transcript_checkbox.setChecked(
                self.config.transcript.save_by_default
            )
            self._set_session_transcript_folder(
                self.config.transcript.folder
                or str(default_transcript_folder())
            )
            self._session_mic_mode = (
                self.config.voice.mode if always_on_mic_available() else "hold"
            )
            self.mic_mode_selector.blockSignals(True)
            self.mic_mode_selector.setCurrentIndex(
                self.mic_mode_selector.findData(
                    self.config.voice.mode
                    if always_on_mic_available()
                    else "hold"
                )
            )
            self.mic_mode_selector.blockSignals(False)
        self.view_model.apply(event, active_backend=backend)
        self._render()

    def _on_error(self, event) -> None:
        if event.component == "session":
            self.mic_button.end_hold()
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

    def _selection_released(self, text: str = "", source_turn_ids: tuple = ()) -> None:
        text = text.strip()
        if not text or not source_turn_ids:
            self.ask_selection_button.hide()
            return
        lang = (
            self._language_for_turn_ids(source_turn_ids)
            if self.config.stt.auto_detect_language
            else self.language.currentData() or self.config.stt.language
        )
        if lang not in _LANGUAGES:
            lang = self.config.stt.language
        self.selection_state.set(text, tuple(source_turn_ids), lang)
        self.view_model.turn_list.set_selection(text, tuple(source_turn_ids), lang)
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
        item = self.heard.itemAt(point)
        if item is None:
            return
        row_index = self.heard.row(item)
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
        if not self.finish_notes_card():
            return
        if text is None:
            self.input_language.setCurrentText(self._default_typed_language())
            selection = self.selection_state.get()
            if selection.text:
                text = selection.text
                source_turn_ids = selection.source_turn_ids
                self.input_language.setCurrentText(selection.lang)
            elif self.view_model.turn_list.rows:
                latest = next(
                    iter(reversed(self.view_model.turn_list.rows)),
                    None,
                )
                if latest is not None:
                    text = latest.text
                    source_turn_ids = (latest.turn_id,)
                    self.input_language.setCurrentText(latest.lang)
                else:
                    text = ""
            else:
                text = ""
        else:
            self.input_language.setCurrentText(
                self._language_for_turn_ids(source_turn_ids)
                if source_turn_ids and self.config.stt.auto_detect_language
                else self._default_typed_language()
            )
        self._input_source_turn_ids = tuple(source_turn_ids)
        self.input_text.setPlainText(text or "")
        if not source_turn_ids:
            self.input_language.setCurrentText(self._default_typed_language())
        self.input_panel.show()
        self._update_focus_policy()
        self.input_text.setFocus(Qt.FocusReason.OtherFocusReason)

    def close_input(self) -> None:
        self.input_text.clearFocus()
        self.input_panel.hide()
        self.input_text.clear()
        self._update_focus_policy()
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
            self.menu_button,
            self.menu_button.rect(),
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
        dot_status = state.session_state
        if state.no_audio_warning:
            dot_status = "warning"
        elif state.answer_active:
            dot_status = "answering"
        self.dot.setProperty("dot_status", dot_status)
        self.dot.style().unpolish(self.dot)
        self.dot.style().polish(self.dot)
        status_text = state.status_text
        if state.no_audio_warning and state.session_state == "listening":
            status_text = "No sound"
        elif state.answer_active:
            status_text = "Answering…"
        elif state.session_state == "idle":
            status_text = "Ready"
        self.status.setText(status_text)
        self.level.setValue(int(state.level * 100))
        mode_name = {
            "meeting_copilot": "Meeting copilot",
            "language_helper": "Language helper",
            "interview_practice": "Interview practice",
        }.get(self.config.llm.mode, self.config.llm.mode.title())
        backend_name = state.backend.title() if state.backend else (
            "Local" if self.config.stt.backend == "local" else "Deepgram"
        )
        self.subtitle.setText(f"{mode_name} · {backend_name}")
        self.ask_hint.setText(
            "Hover a line, then click Ask"
            if state.llm_enabled
            else "Transcription only"
            if state.session_state != "idle"
            else "Hover a line, then click Ask"
        )
        banner = state.error or (
            "No system audio detected — is the call playing on the selected output device?"
            if state.no_audio_warning
            else state.banner
        )
        self.banner.setText(banner)
        self.banner.setToolTip(state.banner_tooltip)
        visible = bool(banner) and banner != self._dismissed_banner_text
        self.banner_container.setVisible(visible)
        active = state.session_state in {"listening", "paused"}
        busy = state.session_state in {"starting", "stopping"}
        self.start_transcript_panel.setVisible(not active and not busy)
        self.transcript_save_button.setVisible(active)
        self.transcript_save_button.setText(
            "Not saved ▾"
            if state.transcript_state == "error"
            else "Saving ▾"
            if state.transcript_state == "saving"
            else "Save"
        )
        self.transcript_save_button.setProperty(
            "transcript_error",
            state.transcript_state == "error",
        )
        self.transcript_save_button.style().unpolish(
            self.transcript_save_button
        )
        self.transcript_save_button.style().polish(
            self.transcript_save_button
        )
        rows = self.view_model.turn_list.rows
        turns_key = tuple(
            (
                row.turn_id,
                row.text,
                row.lang,
                row.outcome,
                row.status,
                row.reason,
                row.t_start,
                row.t_end,
                row.speaker,
            )
            for row in rows
        )
        if self._rendered_turns != turns_key:
            scrollbar = self.heard.verticalScrollBar()
            old_scroll = scrollbar.value()
            self.heard.update_rows(rows)
            self.heard.set_clock_start(self._session_clock_start)
            if self.view_model.turn_list.hovered or self.view_model.turn_list.scrolled_up:
                scrollbar.setValue(min(old_scroll, scrollbar.maximum()))
            else:
                scrollbar.setValue(scrollbar.maximum())
                self.view_model.turn_list.scroll_to_latest()
            self._rendered_turns = turns_key
        for _, widget in getattr(self.heard, "_widgets", {}).values():
            widget.setFont(self.font())
            widget.text_label.setFont(self.font())
            widget.ask_button.setEnabled(state.llm_enabled)
        self._render_live_transcript()
        self.answer_card.set_state(state)
        self._update_new_turns_button()
        self.ask_selection_button.setVisible(
            self.ask_selection_button.isVisible()
            and bool(self.selection_state.get().text.strip())
        )
        self.ask_selection_button.setEnabled(state.llm_enabled)
        self.language.setEnabled(
            not busy and not self.config.stt.auto_detect_language
        )
        self._apply_language_mode()
        self.footer.set_state(state)
        if self.demo_mode:
            self.start_button.setEnabled(False)
            self.pause_button.setEnabled(False)
            self.stop_listening_button.setEnabled(False)
            self.mic_button.setEnabled(False)
            if not state.error:
                self.banner.setText("Demo preview — no audio or STT session is active.")
                self.banner.setToolTip("")
        self.refresh_notes_summary()
        self.state_changed.emit(state.session_state)
        self.update()

    def set_demo_mode(self) -> None:
        self.demo_mode = True
        self._render()

    def _default_typed_language(self) -> str:
        if self.config.stt.auto_detect_language:
            latest = next(iter(reversed(self.view_model.turn_list.rows)), None)
            if latest is not None:
                return latest.lang
        return self.config.stt.language

    def _language_for_turn_ids(self, turn_ids: tuple[int, ...]) -> str:
        requested = set(int(turn_id) for turn_id in turn_ids)
        for row in reversed(self.view_model.turn_list.rows):
            if row.turn_id in requested:
                return row.lang
        return self._default_typed_language()

    def _apply_language_mode(self) -> None:
        auto_detect = self.config.stt.auto_detect_language
        self.language.setToolTip(
            "Auto-detect is on (see Settings)" if auto_detect else ""
        )

    def _answer_height_changed(self, *_args) -> None:
        sizes = self.splitter.sizes()
        if len(sizes) >= 2:
            answer_height = max(120, min(400, sizes[1]))
            try:
                self.store.save_layout({"answer_height": answer_height})
            except (OSError, ValueError) as error:
                _logger.warning(
                    "Answer height save failed class=%s",
                    type(error).__name__,
                )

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
        width, height = 440, 700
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
        if hasattr(self, "footer"):
            self.footer.set_compact(self.width() < 420)
        if hasattr(self, "_geometry_timer"):
            self._geometry_timer.start()

    def closeEvent(self, event) -> None:
        event.ignore()
        self.hide()

    def hideEvent(self, event) -> None:
        if hasattr(self, "mic_button"):
            self.mic_button.end_hold()
        super().hideEvent(event)

    def changeEvent(self, event) -> None:
        if (
            event.type() == QEvent.Type.ActivationChange
            and not self.isActiveWindow()
            and hasattr(self, "mic_button")
        ):
            self.mic_button.end_hold()
        super().changeEvent(event)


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
        self._value = 0
        self.setFixedSize(QSize(28, 24))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName("Audio level")

    def setValue(self, value: int) -> None:
        self._value = max(0, min(100, value))
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        color = QColor(OK)
        color.setAlpha(100 + round(self._value * 1.55))
        painter.setBrush(color)
        scale = 0.45 + self._value / 100 * 0.55
        heights = (12, 20, 16)
        for index, height in enumerate(heights):
            bar_height = round(height * scale)
            painter.drawRoundedRect(
                2 + index * 8,
                self.height() - bar_height,
                4,
                bar_height,
                1,
                1,
            )
