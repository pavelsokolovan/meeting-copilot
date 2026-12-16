"""First-run API key setup and cancellable local model download dialogs."""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from ..paths import model_dir
from ..paths import user_dir
from ..secrets import (
    get_anthropic_api_key,
    get_deepgram_api_key,
    set_api_key,
)
from ..stt.model_download import ModelDownloadCancelled, download_model


class FirstRunSetupDialog(QDialog):
    def __init__(self, config_path: str, parent=None) -> None:
        super().__init__(parent)
        self.config_path = config_path
        self.setWindowTitle("Meeting Copilot first-run setup")
        self.setMinimumWidth(440)

        intro = QLabel(
            "Enter your Anthropic API key to enable answers. A Deepgram key is "
            "optional; without it, transcription uses the local Whisper model."
        )
        intro.setWordWrap(True)
        self.anthropic = QLineEdit()
        self.anthropic.setEchoMode(QLineEdit.EchoMode.Password)
        self.anthropic.setPlaceholderText("Required if no Anthropic key is configured")
        self.deepgram = QLineEdit()
        self.deepgram.setEchoMode(QLineEdit.EchoMode.Password)
        self.deepgram.setPlaceholderText("Optional")
        self.status = QLabel()
        self.status.setWordWrap(True)

        buttons = QDialogButtonBox()
        self.continue_button = buttons.addButton(
            "Save and continue", QDialogButtonBox.ButtonRole.AcceptRole
        )
        buttons.addButton("Quit", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(QLabel("Anthropic API key"))
        layout.addWidget(self.anthropic)
        layout.addWidget(QLabel("Deepgram API key"))
        layout.addWidget(self.deepgram)
        layout.addWidget(self.status)
        layout.addWidget(buttons)
        self._refresh_status()

    def _refresh_status(self) -> None:
        statuses = []
        if get_anthropic_api_key(self.config_path):
            statuses.append("Anthropic key is already configured.")
        if get_deepgram_api_key(self.config_path):
            statuses.append("Deepgram key is already configured.")
        self.status.setText(" ".join(statuses))

    def _save(self) -> None:
        anthropic_key = self.anthropic.text().strip()
        deepgram_key = self.deepgram.text().strip()
        if not anthropic_key and not get_anthropic_api_key(self.config_path):
            QMessageBox.warning(
                self,
                "Anthropic key required",
                "Enter an Anthropic API key before continuing.",
            )
            return
        try:
            if anthropic_key:
                set_api_key("ANTHROPIC_API_KEY", anthropic_key)
            if deepgram_key:
                set_api_key("DEEPGRAM_API_KEY", deepgram_key)
            user_dir().mkdir(parents=True, exist_ok=True)
            (user_dir() / "first-run-complete").write_text(
                "1\n", encoding="ascii"
            )
        except (RuntimeError, ValueError) as error:
            QMessageBox.warning(self, "Could not save API key", str(error))
            return
        except OSError as error:
            QMessageBox.warning(
                self,
                "Could not finish setup",
                f"API keys were saved, but setup status could not be stored: {error}",
            )
            return
        self.accept()


class _DownloadSignals(QObject):
    progress = Signal(int, int, str)
    finished = Signal(bool, str)


class ModelDownloadDialog(QDialog):
    def __init__(self, model_name: str, parent=None) -> None:
        super().__init__(parent)
        self.model_name = model_name
        self.setWindowTitle("Download local transcription model")
        self.setMinimumWidth(440)
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._signals = _DownloadSignals()
        self._signals.progress.connect(self._show_progress)
        self._signals.finished.connect(self._download_finished)

        self.status = QLabel(
            f"Downloading the {model_name} Whisper model. It is saved locally and "
            "is not included in the application ZIP."
        )
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.retry_button = QPushButton("Retry")
        self.continue_button = QPushButton("Continue without local model")
        self.cancel_button = QPushButton("Cancel download")
        self.retry_button.clicked.connect(self._start_download)
        self.continue_button.clicked.connect(self._continue_without_model)
        self.cancel_button.clicked.connect(self._cancel_download)
        self.retry_button.hide()

        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addWidget(self.retry_button)
        layout.addWidget(self.continue_button)
        layout.addWidget(self.cancel_button)
        QTimer.singleShot(0, self._start_download)

    def _start_download(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._cancel_event.clear()
        self.retry_button.hide()
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Cancel download")
        self.continue_button.setEnabled(True)
        self.progress.setRange(0, 0)
        self.status.setText(f"Downloading the {self.model_name} Whisper model…")
        self._thread = threading.Thread(
            target=self._download,
            name="meeting-copilot-model-download",
            daemon=True,
        )
        self._thread.start()

    def _download(self) -> None:
        try:
            download_model(
                self.model_name,
                root=model_dir(),
                progress=lambda current, total, name: self._signals.progress.emit(
                    current, total, name
                ),
                cancel_event=self._cancel_event,
            )
        except ModelDownloadCancelled:
            self._signals.finished.emit(False, "Download cancelled.")
        except Exception as error:
            self._signals.finished.emit(
                False,
                f"Could not download the local model ({type(error).__name__}): {error}",
            )
        else:
            self._signals.finished.emit(True, "")

    def _show_progress(self, current: int, total: int, name: str) -> None:
        if total > 0:
            self.progress.setRange(0, 1000)
            self.progress.setValue(min(1000, int(current * 1000 / total)))
        else:
            self.progress.setRange(0, 0)
        self.status.setText(name)

    def _download_finished(self, succeeded: bool, message: str) -> None:
        self._thread = None
        if succeeded:
            self.accept()
            return
        self.status.setText(
            f"{message} Deepgram can still be used. Local transcription will be "
            "unavailable until the model is downloaded."
        )
        self.retry_button.show()
        self.cancel_button.setEnabled(False)
        self.continue_button.setEnabled(True)

    def _cancel_download(self) -> None:
        self._cancel_event.set()
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("Cancelling…")
        self.status.setText("Cancelling the model download…")

    def _continue_without_model(self) -> None:
        self._cancel_event.set()
        self.accept()

    def reject(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._cancel_event.set()
        super().reject()
