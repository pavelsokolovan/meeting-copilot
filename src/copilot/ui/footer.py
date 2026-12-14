from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from .styles import TEXT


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


class OverlayFooter(QFrame):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("footer")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 0)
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
        self.pause_button = PauseButton()
        self.pause_button.setAccessibleName("Pause")
        self.pause_button.setToolTip("Pause")
        self.stop_listening_button = QPushButton("■ Stop")
        self.stop_listening_button.setObjectName("dangerButton")
        self.row.addWidget(self.ask_last_button, 5)
        self.row.addWidget(self.last_two_button, 1)
        self.row.addWidget(self.last_three_button, 1)
        self.row.addWidget(self.start_button, 3)
        self.row.addWidget(self.type_button, 2)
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
        if idle or error:
            self.ask_last_button.hide()
            self.last_two_button.hide()
            self.last_three_button.hide()
            self.pause_button.hide()
            self.stop_listening_button.hide()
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
