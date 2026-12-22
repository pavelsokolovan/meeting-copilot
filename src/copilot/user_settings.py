"""Persist window geometry and validated user-facing configuration overrides."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any

from pydantic import ValidationError

from .config import AppConfig
from .event_bus import EventBus
from .events import ErrorEvent
from .paths import user_dir


_OVERRIDE_FIELDS = {
    "audio": {"output_device"},
    "voice": {"mode"},
    "stt": {"backend", "language", "auto_detect_language", "local"},
    "detect": {"auto_answer"},
    "llm": {"model", "mode"},
    "ui": {"font_size", "opacity"},
    "privacy": {"allow_transcript_logging"},
    "performance": {"process_priority"},
    "transcript": {"save_by_default", "folder"},
}
_GEOMETRY_FIELDS = {"x", "y", "width", "height"}
_LAYOUT_FIELDS = {"answer_height"}


def default_user_settings_path() -> Path:
    return user_dir() / "ui-settings.json"


class UserSettingsStore:
    """Keep persistence intentionally limited to geometry and config overrides."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_user_settings_path()
        self.window: dict[str, int] = {}
        self.layout: dict[str, int] = {}
        self.overrides: dict[str, dict[str, Any]] = {}
        self._loaded = False

    def load(self, bus: EventBus | None = None) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.window, self.layout, self.overrides = self._validate_data(data)
        except FileNotFoundError:
            return
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
            self._report(bus, f"UI settings could not be read ({type(exc).__name__}); defaults are in use.")
            corrupt_path = self.path.with_name(f"{self.path.name}.corrupt")
            try:
                if not corrupt_path.exists():
                    self.path.replace(corrupt_path)
                else:
                    self._report(bus, "Corrupt UI settings were left in place because the .corrupt file already exists.")
            except OSError:
                self._report(bus, "Corrupt UI settings could not be renamed.")
            self.window, self.layout, self.overrides = {}, {}, {}

    @staticmethod
    def _validate_data(
        data: Any,
    ) -> tuple[dict[str, int], dict[str, int], dict[str, dict[str, Any]]]:
        if (
            not isinstance(data, dict)
            or set(data) - {"schema_version", "window", "layout", "overrides"}
            or type(data.get("schema_version")) is not int
            or data.get("schema_version") != 1
        ):
            raise ValueError("unsupported schema")
        window = data.get("window", {})
        layout = data.get("layout", {})
        overrides = data.get("overrides", {})
        if not isinstance(window, dict) or set(window) - _GEOMETRY_FIELDS:
            raise ValueError("invalid window geometry")
        if window and set(window) != _GEOMETRY_FIELDS:
            raise ValueError("window geometry must be complete")
        if any(type(value) is not int for value in window.values()):
            raise ValueError("geometry values must be integers")
        if window and (window["width"] < 1 or window["height"] < 1):
            raise ValueError("window dimensions must be positive")
        if not isinstance(layout, dict) or set(layout) - _LAYOUT_FIELDS:
            raise ValueError("invalid layout section")
        if layout and set(layout) != _LAYOUT_FIELDS:
            raise ValueError("layout must contain answer_height")
        if layout and type(layout["answer_height"]) is not int:
            raise ValueError("answer_height must be an integer")
        if layout and not 120 <= layout["answer_height"] <= 400:
            raise ValueError("answer_height must be between 120 and 400")
        if not isinstance(overrides, dict) or set(overrides) - set(_OVERRIDE_FIELDS):
            raise ValueError("invalid override section")
        cleaned: dict[str, dict[str, Any]] = {}
        for section, values in overrides.items():
            if section == "llm" and isinstance(values, dict):
                values = dict(values)
                values.pop("user_language", None)
            if not isinstance(values, dict) or set(values) - _OVERRIDE_FIELDS[section]:
                raise ValueError(f"invalid {section} overrides")
            if section == "stt" and "local" in values:
                local = values["local"]
                if not isinstance(local, dict) or set(local) != {"model"}:
                    raise ValueError("invalid stt.local overrides")
            cleaned[section] = dict(values)
        return dict(window), dict(layout), cleaned

    def merged_config(self, config: AppConfig, bus: EventBus | None = None) -> AppConfig:
        self.load(bus)
        if not self.overrides:
            return config
        data = config.model_dump()
        for section, values in self.overrides.items():
            for name, value in values.items():
                if isinstance(value, dict) and isinstance(data[section].get(name), dict):
                    data[section][name].update(value)
                else:
                    data[section][name] = value
        try:
            return AppConfig.model_validate(data)
        except ValidationError as exc:
            self._report(
                bus,
                "Invalid UI settings override was ignored; configuration defaults are in use.",
            )
            return config

    def save_window(self, geometry: dict[str, int]) -> None:
        if set(geometry) != _GEOMETRY_FIELDS or any(
            type(value) is not int for value in geometry.values()
        ):
            raise ValueError("window geometry must contain integer x, y, width, and height")
        if geometry["width"] < 1 or geometry["height"] < 1:
            raise ValueError("window dimensions must be positive")
        self.load()
        self.window = dict(geometry)
        self._save()

    def save_overrides(self, overrides: dict[str, dict[str, Any]]) -> None:
        _, _, cleaned = self._validate_data(
            {"schema_version": 1, "overrides": overrides}
        )
        self.load()
        self.overrides = cleaned
        self._save()

    def save_layout(self, layout: dict[str, int]) -> None:
        if set(layout) != _LAYOUT_FIELDS:
            raise ValueError("layout must contain answer_height")
        _, cleaned_layout, _ = self._validate_data(
            {"schema_version": 1, "layout": layout}
        )
        self.load()
        self.layout = cleaned_layout
        self._save()

    def mic_warning_acknowledged(self) -> bool:
        return self._mic_warning_path().is_file()

    def acknowledge_mic_warning(self) -> None:
        path = self._mic_warning_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("acknowledged\n", encoding="utf-8")

    def _mic_warning_path(self) -> Path:
        return self.path.with_name("always-on-mic-warning-seen")

    def _save(self) -> None:
        payload = {
            "schema_version": 1,
            "window": self.window,
            "layout": self.layout,
            "overrides": self.overrides,
        }
        temporary_path: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                json.dump(payload, temporary, separators=(",", ":"), allow_nan=False)
                temporary.flush()
                os.fsync(temporary.fileno())
            temporary_path.replace(self.path)
        except (OSError, TypeError, ValueError):
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    @staticmethod
    def _report(bus: EventBus | None, message: str) -> None:
        if bus is not None:
            bus.publish(ErrorEvent("ui-settings", message, True))
