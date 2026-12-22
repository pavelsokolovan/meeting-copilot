import json

import pytest

from copilot.config import load_config
from copilot.user_settings import UserSettingsStore


def test_settings_store_persists_only_geometry_and_whitelisted_overrides(
    tmp_path,
):
    path = tmp_path / "ui-settings.json"
    store = UserSettingsStore(path)
    store.save_window({"x": 40, "y": 50, "width": 440, "height": 420})
    store.save_overrides(
        {
            "llm": {"mode": "sales"},
            "ui": {"font_size": 18},
            "stt": {
                "auto_detect_language": True,
                "local": {"model": "base"},
            },
        }
    )

    loaded = UserSettingsStore(path)
    loaded.load()
    config = loaded.merged_config(load_config())

    assert loaded.window["x"] == 40
    assert config.llm.mode == "sales"
    assert config.ui.font_size == 18
    assert config.stt.local.model == "base"
    assert config.stt.auto_detect_language is True
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert set(payload) == {"schema_version", "window", "layout", "overrides"}
    assert "key" not in path.read_text(encoding="utf-8").lower()


def test_settings_dialog_sections_can_be_persisted(tmp_path):
    path = tmp_path / "ui-settings.json"
    store = UserSettingsStore(path)

    store.save_overrides(
        {
            "ui": {"font_size": 12, "opacity": 0.9},
            "voice": {"mode": "always"},
            "privacy": {"allow_transcript_logging": False},
            "performance": {"process_priority": "below_normal"},
            "transcript": {
                "save_by_default": True,
                "folder": r"C:\Users\Test\Documents\Transcripts",
            },
        }
    )

    loaded = UserSettingsStore(path)
    loaded.load()
    config = loaded.merged_config(load_config())

    assert config.ui.font_size == 12
    assert config.ui.opacity == 0.9
    assert config.voice.mode == "always"
    assert config.privacy.allow_transcript_logging is False
    assert config.performance.process_priority == "below_normal"
    assert config.transcript.save_by_default is True
    assert config.transcript.folder == r"C:\Users\Test\Documents\Transcripts"


def test_corrupt_settings_are_renamed_and_defaults_are_used(tmp_path):
    path = tmp_path / "ui-settings.json"
    path.write_text("{", encoding="utf-8")
    store = UserSettingsStore(path)

    store.load()

    assert store.window == {}
    assert store.overrides == {}
    assert not path.exists()
    assert (tmp_path / "ui-settings.json.corrupt").exists()


@pytest.mark.parametrize(
    "overrides",
    [
        {"answer": "private text"},
        {"stt": {"local": {"model": "base", "path": "private"}}},
    ],
)
def test_store_rejects_non_setting_data(overrides, tmp_path):
    store = UserSettingsStore(tmp_path / "settings.json")

    with pytest.raises(ValueError):
        store.save_overrides(overrides)


def test_answer_height_is_saved_and_invalid_value_is_rejected(tmp_path):
    path = tmp_path / "settings.json"
    store = UserSettingsStore(path)
    store.save_layout({"answer_height": 240})

    loaded = UserSettingsStore(path)
    loaded.load()
    assert loaded.layout["answer_height"] == 240

    for invalid in (119, 401, "200", 200.5):
        with pytest.raises(ValueError):
            store.save_layout({"answer_height": invalid})


def test_always_on_microphone_warning_is_remembered(tmp_path):
    store = UserSettingsStore(tmp_path / "ui-settings.json")

    assert not store.mic_warning_acknowledged()
    store.acknowledge_mic_warning()
    assert UserSettingsStore(tmp_path / "ui-settings.json").mic_warning_acknowledged()


def test_invalid_config_override_is_reported_and_ignored(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "overrides": {"ui": {"font_size": 999}},
            }
        ),
        encoding="utf-8",
    )
    store = UserSettingsStore(path)
    events = []
    from copilot.event_bus import EventBus
    from copilot.events import ErrorEvent

    bus = EventBus()
    bus.subscribe(ErrorEvent, events.append)

    config = store.merged_config(load_config(), bus)

    assert config.ui.font_size == 16
    assert events and events[-1].recoverable
