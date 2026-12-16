"""Local secret lookup without modifying process environment."""

from __future__ import annotations

import os
from pathlib import Path

from .paths import config_path as default_config_path


_KEYRING_SERVICE = "MeetingCopilot"
_SUPPORTED_KEYS = {"DEEPGRAM_API_KEY", "ANTHROPIC_API_KEY"}


def _env_file_value(name: str, config_path: str | Path | None) -> str | None:
    path = Path(config_path) if config_path is not None else default_config_path()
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


def _credential_value(name: str) -> str | None:
    try:
        import keyring
    except ImportError:
        return None
    value = keyring.get_password(_KEYRING_SERVICE, name)
    return value.strip() if value and value.strip() else None


def _get_api_key(name: str, config_path: str | Path | None) -> str | None:
    env_value = os.environ.get(name)
    if env_value and env_value.strip():
        return env_value.strip()

    env_file_value = _env_file_value(name, config_path)
    if env_file_value:
        return env_file_value
    try:
        return _credential_value(name)
    except Exception as exc:
        try:
            import keyring
        except ImportError:
            return None
        if isinstance(exc, keyring.errors.KeyringError):
            return None
        raise


def _validate_key_name(name: str) -> None:
    if name not in _SUPPORTED_KEYS:
        raise ValueError(f"Unsupported API key name: {name}")


def api_key_source(name: str, config_path: str | Path | None = None) -> str:
    _validate_key_name(name)
    value = os.environ.get(name)
    if value and value.strip():
        return "environment"
    if _env_file_value(name, config_path):
        return ".env"
    if _credential_value(name):
        return "credential manager"
    return "not set"


def set_api_key(name: str, value: str) -> None:
    _validate_key_name(name)
    if not value.strip():
        raise ValueError("API key cannot be empty")
    try:
        import keyring
    except ImportError as exc:
        raise RuntimeError(
            'Credential Manager support is unavailable; install with '
            'python -m pip install -e ".[ui]".'
        ) from exc
    try:
        keyring.set_password(_KEYRING_SERVICE, name, value.strip())
    except Exception as exc:
        raise RuntimeError(
            f"Could not save {name} to Windows Credential Manager."
        ) from exc


def delete_api_key(name: str) -> None:
    _validate_key_name(name)
    try:
        import keyring
    except ImportError as exc:
        raise RuntimeError(
            'Credential Manager support is unavailable; install with '
            'python -m pip install -e ".[ui]".'
        ) from exc
    try:
        keyring.delete_password(_KEYRING_SERVICE, name)
    except keyring.errors.PasswordDeleteError:
        return
    except Exception as exc:
        raise RuntimeError(
            f"Could not remove {name} from Windows Credential Manager."
        ) from exc


def get_deepgram_api_key(config_path: str | Path | None = None) -> str | None:
    return _get_api_key("DEEPGRAM_API_KEY", config_path)


def get_anthropic_api_key(config_path: str | Path | None = None) -> str | None:
    return _get_api_key("ANTHROPIC_API_KEY", config_path)


lookup_deepgram_api_key = get_deepgram_api_key
