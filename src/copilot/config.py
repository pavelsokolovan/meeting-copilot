"""Typed TOML configuration loading and validation."""

from pathlib import Path
import re
from typing import Literal
import tomllib

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class ConfigError(Exception):
    """An actionable configuration loading or validation error."""


class AudioSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output_device: str = Field(min_length=1)
    sample_rate: int = Field(gt=0, le=192000)


class LocalSttSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1)
    compute_type: str = Field(min_length=1)
    cpu_threads: int = Field(gt=0, le=256)
    vad_silence_ms: int = Field(gt=0, le=60000)
    max_utterance_s: float = Field(gt=0, le=3600)


class SttSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["auto", "deepgram", "local"]
    language: Literal["pl", "en", "ru", "uk"]
    deepgram_model: str = Field(min_length=1)
    deepgram_url: str = "wss://api.eu.deepgram.com/v1/listen"
    deepgram_budget_minutes: int = Field(gt=0)
    local: LocalSttSettings

    @field_validator("deepgram_url")
    @classmethod
    def validate_deepgram_url(cls, value: str) -> str:
        if not value.startswith("wss://"):
            raise ValueError("deepgram_url must start with wss://")
        return value


class DetectSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["questions", "answer_all"]
    merge_window_s: float = Field(gt=0, le=60)


class LlmSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1)
    max_tokens: int = Field(gt=0, le=100000)
    context_turns: int = Field(gt=0, le=100)
    mode: Literal[
        "meeting_copilot",
        "sales",
        "language_helper",
        "interview_practice",
        "notes",
    ] = "meeting_copilot"
    user_language: Literal["pl", "en", "ru", "uk"] = "en"


class UiSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opacity: float = Field(gt=0, le=1)
    font_size: int = Field(gt=0, le=72)
    hotkeys: "HotkeySettings" = Field(default_factory=lambda: HotkeySettings())


_HOTKEY_NAMES = (
    "toggle_overlay",
    "force_answer",
    "cancel_answer",
    "copy_answer",
    "pause",
)


class HotkeySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    toggle_overlay: str = "ctrl+shift+f8"
    force_answer: str = "ctrl+shift+f9"
    cancel_answer: str = "ctrl+shift+f10"
    copy_answer: str = "ctrl+shift+f11"
    pause: str = "ctrl+shift+f12"

    @field_validator(*_HOTKEY_NAMES)
    @classmethod
    def validate_hotkey(cls, value: str) -> str:
        if value == "":
            return value
        parts = value.split("+")
        modifiers = {"ctrl", "alt", "shift", "win"}
        if (
            value != value.lower()
            or len(parts) != len(set(parts))
            or any(not part for part in parts)
        ):
            raise ValueError("hotkeys must be lowercase and contain no duplicates")
        keys = [part for part in parts if part not in modifiers]
        if len(keys) != 1 or not modifiers.intersection(parts):
            raise ValueError("hotkey requires a modifier and exactly one key")
        key = keys[0]
        if not (
            re.fullmatch(r"[a-z0-9]", key)
            or re.fullmatch(r"f(?:[1-9]|1[0-9]|2[0-4])", key)
            or key == "space"
        ):
            raise ValueError("hotkey key must be a-z, 0-9, f1-f24, or space")
        if "ctrl" in parts and "alt" in parts and re.fullmatch(r"[a-z0-9]", key):
            raise ValueError("ctrl+alt+letter/digit hotkeys conflict with AltGr")
        return value



class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    audio: AudioSettings
    stt: SttSettings
    detect: DetectSettings
    llm: LlmSettings
    ui: UiSettings


DEFAULT_CONFIG_PATH = Path("config.toml")


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load and validate an application TOML configuration file."""
    config_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    if not config_path.is_file():
        raise ConfigError(f"Configuration file not found: {config_path}")

    try:
        with config_path.open("rb") as file:
            data = tomllib.load(file)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {config_path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Could not read configuration file {config_path}: {exc}") from exc

    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise ConfigError(
            f"Invalid configuration in {config_path}: {details}"
        ) from exc
