"""Typed TOML configuration loading and validation."""

from pathlib import Path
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
