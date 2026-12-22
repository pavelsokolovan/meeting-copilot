"""Persisted settings and key-management dialog."""

from __future__ import annotations

from concurrent.futures import Future
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..config import AppConfig
from ..events import ErrorEvent
from ..secrets import api_key_source, delete_api_key, set_api_key
from ..stt.usage import DeepgramUsageStore, UsageLedgerError
from ..transcript import default_transcript_folder
from ..mic_stream import always_on_mic_available


_LANGUAGES = ("pl", "en", "ru", "uk")
_MODES = ("meeting_copilot", "sales", "language_helper", "interview_practice", "notes")
_BACKENDS = ("auto", "deepgram", "local")


class SettingsDialog(QDialog):
    def __init__(
        self,
        config: AppConfig,
        config_path: str,
        runtime,
        store,
        on_save,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Meeting Copilot settings")
        self.setMinimumWidth(440)
        self.config = config
        self.config_path = config_path
        self.runtime = runtime
        self.store = store
        self.on_save = on_save
        self.output = QComboBox()
        self.output.addItem(config.audio.output_device)
        self.backend = self._combo(_BACKENDS, config.stt.backend)
        self.local_model = QLineEdit(config.stt.local.model)
        self.language = self._combo(_LANGUAGES, config.stt.language)
        self.language_label = QLabel()
        self.auto_detect_language = QCheckBox("Auto-detect spoken language")
        self.auto_detect_language.setChecked(
            config.stt.auto_detect_language
        )
        self.auto_detect_language.toggled.connect(
            self._update_language_label
        )
        self._update_language_label()
        self.llm_model = QLineEdit(config.llm.model)
        self.mode = self._combo(_MODES, config.llm.mode)
        self.auto_answer = QComboBox()
        self.auto_answer.addItems(["No", "Yes"])
        self.auto_answer.setCurrentText("Yes" if config.detect.auto_answer else "No")
        self.font_size = QSpinBox()
        self.font_size.setRange(8, 72)
        self.font_size.setValue(config.ui.font_size)
        self.opacity = QDoubleSpinBox()
        self.opacity.setRange(0.1, 1.0)
        self.opacity.setSingleStep(0.05)
        self.opacity.setValue(config.ui.opacity)
        self.transcript_logging = QCheckBox(
            "Save transcript text in the diagnostic session log"
        )
        self.transcript_logging.setChecked(config.privacy.allow_transcript_logging)
        self.save_transcripts_by_default = QCheckBox(
            "Save transcripts by default"
        )
        self.save_transcripts_by_default.setChecked(
            config.transcript.save_by_default
        )
        default_folder = (
            config.transcript.folder or str(default_transcript_folder())
        )
        self.transcript_folder = QLineEdit(default_folder)
        browse_transcript_folder = QPushButton("Browse…")
        browse_transcript_folder.clicked.connect(
            self._browse_transcript_folder
        )
        transcript_folder_row = QHBoxLayout()
        transcript_folder_row.addWidget(self.transcript_folder, 1)
        transcript_folder_row.addWidget(browse_transcript_folder)
        self.process_priority = self._combo(
            ("below_normal", "normal"),
            config.performance.process_priority,
        )
        self.voice_mode = QComboBox()
        self.voice_mode.addItem("Hold to talk", "hold")
        self.voice_mode.addItem("Always on", "always")
        self.voice_mode.setCurrentIndex(
            self.voice_mode.findData(config.voice.mode)
        )
        if not always_on_mic_available():
            self.voice_mode.model().item(1).setEnabled(False)
            self.voice_mode.setCurrentIndex(
                self.voice_mode.findData("hold")
            )
            self.voice_mode.setToolTip(
                "Always on requires WebRTC VAD. Install the stt-local extra."
            )
        form = QFormLayout()
        form.addRow("Version", QLabel(__version__))
        form.addRow("Audio output device", self.output)
        form.addRow("My microphone", self.voice_mode)
        form.addRow("STT backend", self.backend)
        form.addRow("Whisper model (already downloaded)", self.local_model)
        form.addRow(self.auto_detect_language)
        form.addRow(self.language_label, self.language)
        form.addRow("Claude model", self.llm_model)
        form.addRow("Answer mode", self.mode)
        form.addRow("Auto-detect & send questions", self.auto_answer)
        form.addRow("Overlay font size", self.font_size)
        form.addRow("Overlay opacity", self.opacity)
        form.addRow("Diagnostic log", self.transcript_logging)
        form.addRow(
            "Transcript",
            self.save_transcripts_by_default,
        )
        form.addRow("Transcript folder", transcript_folder_row)
        form.addRow("Process priority", self.process_priority)
        self.key_status = QLabel()
        self.key_status.setWordWrap(True)
        form.addRow("API key status", self.key_status)
        self._key_controls = {}
        key_box = QVBoxLayout()
        for name, label in (
            ("DEEPGRAM_API_KEY", "Deepgram"),
            ("ANTHROPIC_API_KEY", "Anthropic"),
        ):
            line = QLineEdit()
            line.setEchoMode(QLineEdit.EchoMode.Password)
            line.setPlaceholderText(f"Enter {label} API key")
            save = QPushButton(f"Save {label} key")
            remove = QPushButton("Remove")
            row = QHBoxLayout()
            row.addWidget(line, 1)
            row.addWidget(save)
            row.addWidget(remove)
            key_box.addLayout(row)
            save.clicked.connect(lambda _checked=False, key=name: self._save_key(key))
            remove.clicked.connect(lambda _checked=False, key=name: self._delete_key(key))
            self._key_controls[name] = line
        usage = QLabel(self._usage_text())
        usage.setWordWrap(True)
        self.apply_notice = QLabel(
            "Mode, font size and opacity apply immediately. Language and "
            "auto-detection restart listening. "
            "Device, backend, Whisper model and Claude model apply on the next Start."
        )
        self.apply_notice.setWordWrap(True)
        self.apply_notice.setObjectName("muted")
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        body = QWidget()
        body.setObjectName("settingsBody")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.addLayout(form)
        body_layout.addLayout(key_box)
        body_layout.addWidget(usage)
        body_layout.addWidget(self.apply_notice)

        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(body)
        layout = QVBoxLayout(self)
        layout.addWidget(scroll, 1)
        layout.addWidget(buttons)
        if self.screen().availableGeometry().height():
            self.setMaximumHeight(self.screen().availableGeometry().height() - 20)
        self._devices_future: Future | None = None
        self._device_timer = QTimer(self)
        self._device_timer.timeout.connect(self._check_devices)
        self._refresh_key_status()
        self._begin_device_load()

    @staticmethod
    def _combo(values, current) -> QComboBox:
        control = QComboBox()
        control.addItems(values)
        control.setCurrentText(current)
        return control

    def _update_language_label(self, _checked: bool = False) -> None:
        self.language_label.setText(
            "Fallback language"
            if self.auto_detect_language.isChecked()
            else "Language"
        )

    def _usage_text(self) -> str:
        try:
            seconds = DeepgramUsageStore().load()
            return (
                f"Cloud usage: {seconds / 60:.2f} of "
                f"{self.config.stt.deepgram_budget_minutes} minutes (approximate)."
            )
        except UsageLedgerError as error:
            return f"Cloud usage ledger error: {error}"

    def _browse_transcript_folder(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "Choose transcript folder",
            self.transcript_folder.text(),
        )
        if selected:
            self.transcript_folder.setText(selected)

    def _begin_device_load(self) -> None:
        try:
            self._devices_future = self.runtime.list_devices()
            self._device_timer.start(100)
        except RuntimeError as error:
            self.apply_notice.setText(str(error))

    def _check_devices(self) -> None:
        future = self._devices_future
        if future is None or not future.done():
            return
        self._device_timer.stop()
        try:
            devices = future.result()
        except Exception as error:
            self.apply_notice.setText(
                f"Could not list loopback devices ({type(error).__name__})."
            )
            return
        selected = self.output.currentText()
        self.output.clear()
        self.output.addItem("default")
        self.output.addItems(device.name for device in devices)
        if self.output.findText(selected) < 0:
            self.output.addItem(selected)
        self.output.setCurrentText(selected)

    def _refresh_key_status(self) -> None:
        statuses = []
        for name, label in (
            ("DEEPGRAM_API_KEY", "Deepgram"),
            ("ANTHROPIC_API_KEY", "Anthropic"),
        ):
            try:
                source = api_key_source(name, self.config_path)
            except Exception:
                source = "Credential Manager unavailable"
            statuses.append(f"{label}: {source}")
        self.key_status.setText(" · ".join(statuses))

    def _save_key(self, name: str) -> None:
        value = self._key_controls[name].text()
        try:
            set_api_key(name, value)
        except (RuntimeError, ValueError) as error:
            QMessageBox.warning(self, "Could not save API key", str(error))
            return
        self._key_controls[name].clear()
        source = api_key_source(name, self.config_path)
        if source != "credential manager":
            QMessageBox.information(
                self,
                "Key saved",
                f"The key was saved, but {source} has higher precedence and will be used.",
            )
        self._refresh_key_status()
        if name == "ANTHROPIC_API_KEY":
            self._refresh_llm()

    def _delete_key(self, name: str) -> None:
        try:
            delete_api_key(name)
        except RuntimeError as error:
            QMessageBox.warning(self, "Could not remove API key", str(error))
            return
        self._refresh_key_status()
        if name == "ANTHROPIC_API_KEY":
            self._refresh_llm()

    def _refresh_llm(self) -> None:
        try:
            future = self.runtime.refresh_llm()
        except Exception:
            self.runtime.event_bus.publish(
                ErrorEvent(
                    "llm",
                    "The Anthropic key could not be applied.",
                    True,
                )
            )
            return

        def completed(result) -> None:
            try:
                result.result()
            except Exception:
                self.runtime.event_bus.publish(
                    ErrorEvent(
                        "llm",
                        "The Anthropic key could not be applied.",
                        True,
                    )
                )

        future.add_done_callback(completed)

    def _save(self) -> None:
        if self.voice_mode.currentData() == "always":
            acknowledged = getattr(
                self.store, "mic_warning_acknowledged", lambda: False
            )
            if not acknowledged():
                choice = QMessageBox.information(
                    self,
                    "Use a headset",
                    "Use a headset, or other people's voices may be recorded "
                    "as yours.",
                    QMessageBox.StandardButton.Ok
                    | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Ok,
                )
                if choice != QMessageBox.StandardButton.Ok:
                    return
                acknowledge = getattr(
                    self.store, "acknowledge_mic_warning", None
                )
                if acknowledge is not None:
                    try:
                        acknowledge()
                    except OSError as error:
                        QMessageBox.warning(
                            self,
                            "Could not remember warning",
                            str(error),
                        )
        overrides = {
            "audio": {"output_device": self.output.currentText()},
            "stt": {
                "backend": self.backend.currentText(),
                "language": self.language.currentText(),
                "auto_detect_language": self.auto_detect_language.isChecked(),
                "local": {"model": self.local_model.text().strip()},
            },
            "voice": {"mode": self.voice_mode.currentData()},
            "detect": {"auto_answer": self.auto_answer.currentText() == "Yes"},
            "llm": {
                "model": self.llm_model.text().strip(),
                "mode": self.mode.currentText(),
            },
            "ui": {
                "font_size": self.font_size.value(),
                "opacity": self.opacity.value(),
            },
            "privacy": {
                "allow_transcript_logging": self.transcript_logging.isChecked(),
            },
            "performance": {
                "process_priority": self.process_priority.currentText(),
            },
            "transcript": {
                "save_by_default": (
                    self.save_transcripts_by_default.isChecked()
                ),
                "folder": self.transcript_folder.text().strip(),
            },
        }
        try:
            merged = self.config.model_dump()
            for section, values in overrides.items():
                for name, value in values.items():
                    if isinstance(value, dict) and isinstance(
                        merged[section].get(name), dict
                    ):
                        merged[section][name].update(value)
                    else:
                        merged[section][name] = value
            validated_config = AppConfig.model_validate(merged)
            self.store.save_overrides(overrides)
            config = validated_config
        except Exception as error:
            QMessageBox.warning(self, "Invalid settings", str(error))
            return
        self.on_save(config)
        self.accept()
