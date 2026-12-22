from __future__ import annotations

from time import monotonic

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from .styles import BUTTON, DANGER, MUTED, PRIMARY_TEXT, SURFACE, TEXT, WINDOW


class PauseButton(QPushButton):
    def __init__(self, parent=None) -> None:
        super().__init__("", parent)
        self.paused = False

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(TEXT))
        center_x = self.width() / 2
        center_y = self.height() / 2
        if self.paused:
            path = QPainterPath()
            path.moveTo(QPointF(center_x - 4, center_y - 6))
            path.lineTo(QPointF(center_x + 5, center_y))
            path.lineTo(QPointF(center_x - 4, center_y + 6))
            path.closeSubpath()
            painter.drawPath(path)
        else:
            painter.drawRoundedRect(
                center_x - 5, center_y - 6, 3, 12, 1, 1
            )
            painter.drawRoundedRect(
                center_x + 2, center_y - 6, 3, 12, 1, 1
            )


class HoldButton(QPushButton):
    hold_started = Signal()
    hold_ended = Signal()
    toggle_requested = Signal()
    mode_menu_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__("", parent)
        self.setObjectName("micButton")
        self._holding = False
        self._voice_state = "idle"
        self._mic_mode = "hold"
        self._mic_state = "muted"
        self._mode_press = False
        self._started_at = 0.0
        self.setFixedHeight(36)
        self.setFlat(True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAccessibleName("Hold to record your reply")
        self.setToolTip("Hold to record your reply")
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self._update_timer)
        self.hold_started.connect(self._on_hold_started)

    def _on_hold_started(self) -> None:
        self._started_at = monotonic()
        self.timer.start()
        self._update_timer()

    def _update_timer(self) -> None:
        if self._holding:
            elapsed = max(0, int(monotonic() - self._started_at))
            self.setText(f"{elapsed // 60}:{elapsed % 60:02d}")

    def set_voice_state(self, state: str) -> None:
        previous = self._voice_state
        self._voice_state = state
        if previous == "recording" and state != "recording":
            self.end_hold()
        if state != "recording":
            if self._mic_mode == "hold":
                self.setText("")
            self.timer.stop()
            self.setProperty("recording", "false")
        else:
            self.setProperty("recording", "true")
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def set_mic_mode(self, mode: str, state: str) -> None:
        self._mic_mode = mode
        self._mic_state = state
        self.setText("")
        if mode == "always":
            if state == "on":
                self.setAccessibleName("Microphone on — click to mute")
                self.setToolTip("Microphone on — click to mute")
            elif state == "unavailable":
                self.setAccessibleName("Microphone unavailable")
                self.setToolTip("Microphone unavailable")
            else:
                self.setAccessibleName("Microphone muted — click to unmute")
                self.setToolTip("Microphone muted — click to unmute")
        else:
            self.setAccessibleName("Hold to record your reply")
            self.setToolTip("Hold to record your reply")
        self.setProperty("recording", "true" if mode == "always" and state == "on" else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def mousePressEvent(self, event) -> None:
        self._mode_press = (
            event.button() == Qt.MouseButton.LeftButton
            and self._event_in_mode_area(event)
        )
        if self._mode_press:
            self.setDown(True)
            return
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._mic_mode == "hold"
            and not self._holding
        ):
            self._holding = True
            self.setDown(True)
            self.hold_started.emit()

    def mouseMoveEvent(self, event) -> None:
        pass

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._mode_press or self._event_in_mode_area(event):
            self._mode_press = False
            self.setDown(False)
            if self.isEnabled():
                self.mode_menu_requested.emit()
            return
        if self._mic_mode == "always":
            self.setDown(False)
            if self.isEnabled():
                self.toggle_requested.emit()
        else:
            self.end_hold()

    def end_hold(self) -> None:
        if not getattr(self, "_holding", False):
            return
        self._holding = False
        self.setDown(False)
        self.timer.stop()
        self.setText("")
        self.hold_ended.emit()

    def hideEvent(self, event) -> None:
        self.end_hold()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        recording = (
            self._voice_state == "recording"
            or (self._mic_mode == "always" and self._mic_state == "on")
        )
        if not self.isEnabled():
            background = WINDOW
            foreground = MUTED
        elif recording:
            background = DANGER
            foreground = PRIMARY_TEXT
        elif self.isDown():
            background = WINDOW
            foreground = TEXT
        elif self.underMouse():
            background = SURFACE
            foreground = TEXT
        else:
            background = BUTTON
            foreground = TEXT
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(
            QRectF(0.5, 0.5, self.width() - 1, self.height() - 1),
            10,
            10,
        )
        if self.text():
            painter.setPen(QColor(foreground))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                self.text(),
            )
            return
        painter.setPen(QColor(foreground))
        painter.setBrush(QColor(foreground))
        center_x = self.width() / 2
        center_y = self.height() / 2
        painter.drawRoundedRect(center_x - 4, center_y - 8, 8, 13, 4, 4)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(self._microphone_arc(center_x, center_y))
        arrow_x = self.width() - 14
        path = QPainterPath()
        path.moveTo(arrow_x - 4, center_y - 2)
        path.lineTo(arrow_x, center_y + 2)
        path.lineTo(arrow_x + 4, center_y - 2)
        painter.setPen(QColor(foreground))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    def _event_in_mode_area(self, event) -> bool:
        position = getattr(event, "position", None)
        if position is None:
            return False
        return position().x() >= self.width() - 28

    @staticmethod
    def _microphone_arc(center_x: float, center_y: float) -> QPainterPath:
        path = QPainterPath()
        path.moveTo(QPointF(center_x - 7, center_y))
        path.quadTo(
            QPointF(center_x - 7, center_y + 10),
            QPointF(center_x, center_y + 10),
        )
        path.quadTo(
            QPointF(center_x + 7, center_y + 10),
            QPointF(center_x + 7, center_y),
        )
        path.moveTo(QPointF(center_x, center_y + 10))
        path.lineTo(QPointF(center_x, center_y + 14))
        return path


class OverlayFooter(QFrame):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("footer")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 6)
        root.setSpacing(3)
        self.row = QHBoxLayout()
        self.row.setContentsMargins(0, 4, 0, 0)
        self.row.setSpacing(3)
        self.compact_row_widget = QWidget(self)
        self.compact_row = QHBoxLayout(self.compact_row_widget)
        self.compact_row.setContentsMargins(0, 0, 0, 0)
        self.compact_row.setSpacing(3)
        self.ask_last_button = QPushButton("Ask last line")
        self.ask_last_button.setObjectName("primaryButton")
        self.last_two_button = QPushButton("2")
        self.last_three_button = QPushButton("3")
        self.type_button = QPushButton("Type…")
        self.start_button = QPushButton("Start listening")
        self.start_button.setObjectName("primaryButton")
        self.mic_button = HoldButton()
        self.mic_button.setFixedWidth(96)
        self.mic_mode_button = self.mic_button
        self.pause_button = PauseButton()
        self.pause_button.setAccessibleName("Pause")
        self.pause_button.setToolTip("Pause")
        self.stop_listening_button = QPushButton("■ Stop")
        self.stop_listening_button.setObjectName("dangerButton")
        for button in (
            self.ask_last_button,
            self.last_two_button,
            self.last_three_button,
            self.type_button,
            self.start_button,
            self.mic_button,
            self.pause_button,
            self.stop_listening_button,
        ):
            button.setFixedHeight(36)
        self.row.addWidget(self.ask_last_button, 3)
        self.row.addWidget(self.last_two_button, 1)
        self.row.addWidget(self.last_three_button, 1)
        self.row.addWidget(self.start_button, 3)
        self.row.addWidget(self.type_button, 2)
        self.row.addWidget(self.mic_button, 0)
        self.row.addWidget(self.pause_button, 1)
        self.row.addWidget(self.stop_listening_button, 2)
        root.addLayout(self.row)
        root.addWidget(self.compact_row_widget)
        self.compact_row_widget.hide()
        self.compact_row_visible = False

    def set_compact(self, compact: bool) -> None:
        if compact == self.compact_row_visible:
            return
        movable = (
            self.start_button,
            self.type_button,
            self.pause_button,
            self.stop_listening_button,
        )
        if compact:
            for button in movable:
                self.row.removeWidget(button)
                self.compact_row.addWidget(button, 1 if button is self.start_button else 0)
        else:
            for button in movable:
                self.compact_row.removeWidget(button)
                stretch = 3 if button is self.start_button else (
                    2 if button is self.type_button or button is self.stop_listening_button else 1
                )
                self.row.addWidget(button, stretch)
        self.compact_row_visible = compact
        self.compact_row_widget.setVisible(compact)

    def set_state(self, state) -> None:
        idle = state.session_state == "idle"
        error = state.session_state == "error"
        listening = state.session_state in {"listening", "paused", "answering"}
        busy = state.session_state in {"starting", "stopping"}
        starting = state.session_state == "starting"
        self.start_button.setVisible(idle or error or starting)
        self.start_button.setEnabled(not busy or starting)
        self.start_button.setText(
            "Cancel start" if starting else "Start listening"
        )
        self.pause_button.setVisible(listening)
        self.pause_button.setEnabled(listening and not busy)
        self.pause_button.set_paused(state.session_state == "paused")
        self.pause_button.setAccessibleName(
            "Resume" if state.session_state == "paused" else "Pause"
        )
        self.pause_button.setToolTip(self.pause_button.accessibleName())
        self.stop_listening_button.setVisible(listening)
        self.stop_listening_button.setEnabled(not busy)
        self.ask_last_button.setVisible(listening)
        self.last_two_button.setVisible(listening)
        self.last_three_button.setVisible(listening)
        self.type_button.setVisible(True)
        self.type_button.setEnabled(not busy)
        self.mic_button.setVisible(listening)
        self.mic_button.setEnabled(
            listening
            and (
                getattr(state, "mic_mode", "hold") == "always"
                and getattr(state, "mic_state", "muted") != "unavailable"
                or getattr(state, "mic_mode", "hold") == "hold"
                and getattr(state, "voice_state", "idle") != "transcribing"
            )
            and not busy
        )
        mic_mode = getattr(state, "mic_mode", "hold")
        mic_state = getattr(state, "mic_state", "muted")
        self.mic_button.set_mic_mode(mic_mode, mic_state)
        self.mic_button.set_voice_state(getattr(state, "voice_state", "idle"))
        self.mic_button.setVisible(listening)
        self.mic_button.setEnabled(
            listening and getattr(state, "mic_state", "muted") != "unavailable"
        )
        if idle or error:
            self.ask_last_button.hide()
            self.last_two_button.hide()
            self.last_three_button.hide()
            self.pause_button.hide()
            self.stop_listening_button.hide()
            self.mic_button.hide()
        llm_enabled = state.llm_enabled
        for button in (self.ask_last_button, self.last_two_button, self.last_three_button):
            button.setEnabled(llm_enabled)
        if busy:
            for button in (
                self.ask_last_button,
                self.last_two_button,
                self.last_three_button,
                self.type_button,
                self.pause_button,
                self.stop_listening_button,
            ):
                button.setEnabled(False)
