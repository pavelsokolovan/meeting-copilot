"""Local secret lookup without modifying process environment."""

from __future__ import annotations

import os
from pathlib import Path


def _get_api_key(name: str, config_path: str | Path | None) -> str | None:
    env_value = os.environ.get(name)
    if env_value and env_value.strip():
        return env_value.strip()

    path = Path(config_path) if config_path is not None else Path("config.toml")
    env_path = path.resolve().parent / ".env"
    try:
        from dotenv import dotenv_values

        values = dotenv_values(env_path)
        value = values.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    except ImportError:
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                env_name, value = line.split("=", 1)
                if env_name.strip() == name:
                    value = value.strip().strip("\"").strip("'")
                    if value:
                        return value
    return None


def get_deepgram_api_key(config_path: str | Path | None = None) -> str | None:
    return _get_api_key("DEEPGRAM_API_KEY", config_path)


def get_anthropic_api_key(config_path: str | Path | None = None) -> str | None:
    return _get_api_key("ANTHROPIC_API_KEY", config_path)


lookup_deepgram_api_key = get_deepgram_api_key
