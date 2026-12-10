"""Local secret lookup without modifying process environment."""

from __future__ import annotations

import os
from pathlib import Path


def get_deepgram_api_key(config_path: str | Path | None = None) -> str | None:
    env_value = os.environ.get("DEEPGRAM_API_KEY")
    if env_value and env_value.strip():
        return env_value.strip()

    path = Path(config_path) if config_path is not None else Path("config.toml")
    env_path = path.resolve().parent / ".env"
    try:
        from dotenv import dotenv_values

        values = dotenv_values(env_path)
        value = values.get("DEEPGRAM_API_KEY")
        if isinstance(value, str) and value.strip():
            return value.strip()
    except ImportError:
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, value = line.split("=", 1)
                if name.strip() == "DEEPGRAM_API_KEY":
                    value = value.strip().strip("\"").strip("'")
                    if value:
                        return value
    return None


lookup_deepgram_api_key = get_deepgram_api_key
