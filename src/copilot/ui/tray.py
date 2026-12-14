"""System tray menu and lightweight, code-painted status icon."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon
from .styles import DANGER, MUTED, OK, WARNING


class TrayController:
    def __init__(self, app, window, runtime, on_notes, on_settings, on_quit) -> None:
        self.window = window
        self.runtime = runtime
        self.tray = QSystemTrayIcon(self._icon(MUTED), app)
        self.menu = QMenu()
        self.toggle_action = self.menu.addAction("Show overlay")
        self.listen_action = self.menu.addAction("Start listening")
        self.pause_action = self.menu.addAction("Pause")
        self.menu.addSeparator()
        self.notes_action = self.menu.addAction("Session notes…")
        self.settings_action = self.menu.addAction("Settings…")
        self.menu.addSeparator()
        self.quit_action = self.menu.addAction("Quit")
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._activated)
        self.toggle_action.triggered.connect(self.toggle_overlay)
        self.listen_action.triggered.connect(self._toggle_listening)
        self.pause_action.triggered.connect(self._toggle_pause)
        self.notes_action.triggered.connect(on_notes)
        self.settings_action.triggered.connect(on_settings)
        self.quit_action.triggered.connect(on_quit)
        self.tray.show()
        self.update_status(window.view_model.state.session_state)

    @staticmethod
    def _icon(color: str) -> QIcon:
        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(color))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(5, 5, 22, 22)
        painter.end()
        return QIcon(pixmap)

    def _activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.toggle_overlay()

    def toggle_overlay(self) -> None:
        self.window.setVisible(not self.window.isVisible())
        self.toggle_action.setText(
            "Hide overlay" if self.window.isVisible() else "Show overlay"
        )

    def _toggle_listening(self) -> None:
        if self.window.view_model.state.session_state in {"idle", "error"}:
            self.window.request_start()
        else:
            self.window._run_future(
                self.runtime.stop_listening(),
                no_result="No listening session is active.",
            )

    def _toggle_pause(self) -> None:
        if self.window.view_model.state.session_state == "paused":
            self.window._run_future(
                self.runtime.resume(),
                no_result="No listening session is active.",
            )
        else:
            self.window._run_future(
                self.runtime.pause(),
                no_result="No listening session is active.",
            )

    def update_status(self, state: str) -> None:
        colors = {
            "listening": OK,
            "paused": WARNING,
            "error": DANGER,
            "starting": WARNING,
            "stopping": WARNING,
            "idle": MUTED,
        }
        self.tray.setIcon(self._icon(colors.get(state, MUTED)))
        active = state in {"listening", "paused", "starting", "stopping"}
        self.listen_action.setText(
            "Stop listening" if active else "Start listening"
        )
        self.pause_action.setText("Resume" if state == "paused" else "Pause")
        self.pause_action.setEnabled(state in {"listening", "paused"})
        if self.window.demo_mode:
            self.listen_action.setEnabled(False)
            self.pause_action.setEnabled(False)
        self.toggle_action.setText(
            "Hide overlay" if self.window.isVisible() else "Show overlay"
        )

    def close(self) -> None:
        self.tray.hide()
