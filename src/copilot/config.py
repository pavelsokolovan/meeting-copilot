"""Typed TOML configuration loading and validation."""

from pathlib import Path
import re
from typing import Literal
import tomllib

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from .paths import config_path as default_config_path


class ConfigError(Exception):
    """An actionable configuration loading or validation error."""


class AudioSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output_device: str = Field(min_length=1)
    input_device: str = Field(default="default", min_length=1)
    sample_rate: int = Field(gt=0, le=192000)


class VoiceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_record_s: float = Field(default=60, gt=0, le=3600)
    min_record_s: float = Field(default=0.3, gt=0, le=3600)
    tail_ms: int = Field(default=300, ge=0, le=10000)
    mode: Literal["hold", "always"] = "hold"
    vad_silence_ms: int = Field(default=700, gt=0, le=60000)
    max_phrase_s: float = Field(default=15, gt=0, le=3600)


class LocalSttSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1)
    compute_type: str = Field(min_length=1)
    cpu_threads: int = Field(gt=0, le=256)
    vad_silence_ms: int = Field(gt=0, le=60000)
    max_utterance_s: float = Field(gt=0, le=3600)

    @field_validator("model")
    @classmethod
    def validate_model_reference(cls, value: str) -> str:
        parts = value.split("/")
        if (
            len(parts) > 2
            or any(part in {"", ".", ".."} for part in parts)
            or any(not re.fullmatch(r"[A-Za-z0-9._-]+", part) for part in parts)
        ):
            raise ValueError("model must be a model name or Hugging Face repository ID")
        return value


class SttSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backend: Literal["auto", "deepgram", "local"]
    language: Literal["pl", "en", "ru", "uk"]
    auto_detect_language: bool = True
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
    auto_answer: bool = False
    merge_window_s: float = Field(gt=0, le=60)
    manual_last_turns: int = Field(default=2, ge=1, le=3)
    retain_turns: int = Field(default=20, ge=1, le=200)
    record_misses: bool = False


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


class PrivacySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_transcript_logging: bool = False
    keep_sessions: int = Field(default=30, ge=1, le=3650)


class PerformanceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    process_priority: Literal["below_normal", "normal"] = "below_normal"


class TranscriptSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    save_by_default: bool = False
    folder: str = ""


class UiSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opacity: float = Field(gt=0, le=1)
    font_size: int = Field(gt=0, le=72)
    hotkeys: "LegacyHotkeySettings" = Field(
        default_factory=lambda: LegacyHotkeySettings()
    )


_HOTKEY_NAMES = (
    "toggle_overlay",
    "force_answer",
    "cancel_answer",
    "copy_answer",
    "pause",
)


class LegacyHotkeySettings(BaseModel):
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


_MANUAL_HOTKEY_NAMES = (
    "ask_last_one",
    "ask_last",
    "ask_selected",
    "open_input",
    "cancel",
    "regenerate",
)


class HotkeySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ask_last_one: str = "ctrl+alt+q"
    ask_last: str = "ctrl+alt+a"
    ask_selected: str = "ctrl+alt+s"
    open_input: str = "ctrl+alt+t"
    cancel: str = "ctrl+alt+x"
    regenerate: str = "ctrl+alt+r"

    @field_validator(*_MANUAL_HOTKEY_NAMES)
    @classmethod
    def validate_hotkey(cls, value: str) -> str:
        if not value:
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
        return value

    @model_validator(mode="after")
    def validate_unique_combinations(self) -> "HotkeySettings":
        seen: dict[frozenset[str], str] = {}
        for name in _MANUAL_HOTKEY_NAMES:
            combination = getattr(self, name)
            if not combination:
                continue
            normalized = frozenset(combination.split("+"))
            previous = seen.get(normalized)
            if previous is not None:
                raise ValueError(
                    f"{name} duplicates the hotkey configured for {previous}"
                )
            seen[normalized] = name
        return self



class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    audio: AudioSettings
    voice: VoiceSettings = Field(default_factory=VoiceSettings)
    stt: SttSettings
    detect: DetectSettings
    llm: LlmSettings
    ui: UiSettings
    hotkeys: HotkeySettings = Field(default_factory=HotkeySettings)
    privacy: PrivacySettings = Field(default_factory=PrivacySettings)
    performance: PerformanceSettings = Field(default_factory=PerformanceSettings)
    transcript: TranscriptSettings = Field(default_factory=TranscriptSettings)

    @model_validator(mode="after")
    def validate_all_hotkeys_unique(self) -> "AppConfig":
        seen: dict[frozenset[str], str] = {}
        groups = (
            ("ui.hotkeys", self.ui.hotkeys),
            ("hotkeys", self.hotkeys),
        )
        for prefix, settings in groups:
            for name in type(settings).model_fields:
                combination = getattr(settings, name)
                if not combination:
                    continue
                normalized = frozenset(combination.split("+"))
                previous = seen.get(normalized)
                if previous is not None:
                    raise ValueError(
                        f"{prefix}.{name} duplicates the hotkey configured for "
                        f"{previous}"
                    )
                seen[normalized] = f"{prefix}.{name}"
        return self


DEFAULT_CONFIG_PATH = default_config_path()


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load and validate an application TOML configuration file."""
    config_path = Path(path) if path is not None else default_config_path()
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
        llm = data.get("llm")
        if isinstance(llm, dict):
            llm.pop("user_language", None)
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise ConfigError(
            f"Invalid configuration in {config_path}: {details}"
        ) from exc
