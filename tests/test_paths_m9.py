from pathlib import Path

from copilot import paths


def test_frozen_paths_are_per_user_and_defaults_copy_only_when_missing(
    monkeypatch, tmp_path
):
    resources = tmp_path / "release with spaces"
    (resources / "prompts").mkdir(parents=True)
    (resources / "config.toml").write_text("default config", encoding="utf-8")
    (resources / "prompts" / "meeting_copilot.md").write_text(
        "default prompt", encoding="utf-8"
    )
    roaming = tmp_path / "Polski użytkownik" / "Roaming"
    local = tmp_path / "Polski użytkownik" / "Local"
    monkeypatch.setattr(paths, "FROZEN", True)
    monkeypatch.setattr(paths.sys, "_MEIPASS", str(resources), raising=False)
    monkeypatch.setenv("APPDATA", str(roaming))
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    assert paths.resource_dir() == resources
    assert paths.config_path() == roaming / "MeetingCopilot" / "config.toml"
    assert paths.log_dir() == local / "MeetingCopilot" / "logs"
    assert paths.model_dir() == local / "MeetingCopilot" / "models"
    assert (paths.user_dir() / "config.toml").read_text(encoding="utf-8") == "default config"

    config = paths.user_dir() / "config.toml"
    config.write_text("user config", encoding="utf-8")
    new_prompt = resources / "prompts" / "sales.md"
    new_prompt.write_text("new default", encoding="utf-8")
    (resources / "prompts" / "meeting_copilot.md").write_text(
        "updated default", encoding="utf-8"
    )
    paths.ensure_user_data()

    assert config.read_text(encoding="utf-8") == "user config"
    assert (
        (paths.user_dir() / "prompts" / "meeting_copilot.md").read_text(
            encoding="utf-8"
        )
        == "default prompt"
    )
    assert (
        (paths.user_dir() / "prompts" / "sales.md").read_text(encoding="utf-8")
        == "new default"
    )


def test_source_paths_resolve_from_the_repository(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "FROZEN", False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "huggingface"))

    assert paths.resource_dir() == Path(__file__).resolve().parents[1]
    assert paths.user_dir() == paths.resource_dir()
    assert paths.log_dir() == paths.resource_dir() / "logs"
    assert paths.model_dir() == tmp_path / "huggingface" / "hub"
