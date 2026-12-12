from pathlib import Path
import sys
from types import SimpleNamespace

from copilot.secrets import (
    api_key_source,
    get_anthropic_api_key,
    get_deepgram_api_key,
)


def test_environment_beats_dotenv(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("DEEPGRAM_API_KEY=from-file\n")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "from-env")

    assert get_deepgram_api_key(tmp_path / "config.toml") == "from-env"


def test_blank_environment_falls_back_to_dotenv(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("DEEPGRAM_API_KEY=from-file\n")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "   ")

    assert get_deepgram_api_key(tmp_path / "config.toml") == "from-file"


def test_blank_key_is_missing(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "keyring",
        SimpleNamespace(
            get_password=lambda _service, _name: None,
            errors=SimpleNamespace(KeyringError=RuntimeError),
        ),
    )
    (tmp_path / ".env").write_text("DEEPGRAM_API_KEY=\n")

    assert get_deepgram_api_key(tmp_path / "config.toml") is None


def test_anthropic_environment_beats_dotenv(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=from-file\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env")

    assert get_anthropic_api_key(tmp_path / "config.toml") == "from-env"


def test_anthropic_key_falls_back_to_config_directory_dotenv(monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=from-file\n")

    assert get_anthropic_api_key(tmp_path / "config.toml") == "from-file"


def test_credential_manager_is_fallback_after_dotenv(monkeypatch, tmp_path):
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "keyring",
        SimpleNamespace(
            get_password=lambda _service, _name: "from-manager",
            errors=SimpleNamespace(KeyringError=RuntimeError),
        ),
    )
    (tmp_path / ".env").write_text("DEEPGRAM_API_KEY=from-file\n")

    assert get_deepgram_api_key(tmp_path / "config.toml") == "from-file"
    assert api_key_source("DEEPGRAM_API_KEY", tmp_path / "config.toml") == ".env"


def test_credential_manager_is_used_when_higher_precedence_sources_are_missing(
    monkeypatch,
    tmp_path,
):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setitem(
        sys.modules,
        "keyring",
        SimpleNamespace(
            get_password=lambda _service, _name: "from-manager",
            errors=SimpleNamespace(KeyringError=RuntimeError),
        ),
    )

    assert get_anthropic_api_key(tmp_path / "config.toml") == "from-manager"
    assert api_key_source("ANTHROPIC_API_KEY", tmp_path / "config.toml") == "credential manager"
