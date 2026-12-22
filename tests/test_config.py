from pathlib import Path

import pytest

from copilot.config import ConfigError, load_config


VALID_CONFIG = """
[audio]
output_device = "default"
sample_rate = 16000

[stt]
backend = "auto"
language = "pl"
deepgram_model = "nova-3"
deepgram_url = "wss://api.eu.deepgram.com/v1/listen"
deepgram_budget_minutes = 25000

[stt.local]
model = "small"
compute_type = "int8"
cpu_threads = 4
vad_silence_ms = 700
max_utterance_s = 15

[detect]
mode = "questions"
merge_window_s = 1.5

[llm]
model = "claude-haiku-5-5"
max_tokens = 300
context_turns = 6
mode = "sales"

[ui]
opacity = 0.9
font_size = 16
"""


def write_config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_valid_config_loads(tmp_path):
    config = load_config(write_config(tmp_path, VALID_CONFIG))

    assert config.audio.sample_rate == 16000
    assert config.audio.input_device == "default"
    assert config.voice.max_record_s == 60
    assert config.voice.min_record_s == 0.3
    assert config.voice.tail_ms == 300
    assert config.voice.mode == "hold"
    assert config.voice.vad_silence_ms == 700
    assert config.voice.max_phrase_s == 15
    assert config.stt.language == "pl"
    assert config.stt.auto_detect_language is True
    assert config.llm.mode == "sales"


def test_voice_defaults_keep_old_config_valid(tmp_path):
    config = load_config(write_config(tmp_path, VALID_CONFIG))

    assert config.voice.model_dump() == {
        "max_record_s": 60,
        "min_record_s": 0.3,
        "tail_ms": 300,
        "mode": "hold",
        "vad_silence_ms": 700,
        "max_phrase_s": 15,
    }
    assert config.transcript.model_dump() == {
        "save_by_default": False,
        "folder": "",
    }


def test_removed_llm_user_language_is_ignored_for_existing_config(tmp_path):
    text = VALID_CONFIG.replace(
        'mode = "sales"\n',
        'mode = "sales"\nuser_language = "uk"\n',
    )

    config = load_config(write_config(tmp_path, text))

    assert config.llm.mode == "sales"


def test_missing_llm_mode_defaults_to_meeting_copilot(tmp_path):
    text = VALID_CONFIG.replace('mode = "sales"\n', "")

    assert load_config(write_config(tmp_path, text)).llm.mode == "meeting_copilot"


def test_auto_detect_language_can_be_disabled(tmp_path):
    text = VALID_CONFIG.replace(
        'language = "pl"\n',
        'language = "pl"\nauto_detect_language = false\n',
    )

    assert load_config(write_config(tmp_path, text)).stt.auto_detect_language is False


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("language = \"pl\"", "language = \"de\""),
        ("backend = \"auto\"", "backend = \"cloud\""),
        ("mode = \"questions\"", "mode = \"everything\""),
        ("opacity = 0.9", "opacity = 2"),
        ("sample_rate = 16000", "sample_rate = -1"),
    ],
)
def test_invalid_values_are_rejected(tmp_path, field, replacement):
    text = VALID_CONFIG.replace(field, replacement)

    with pytest.raises(ConfigError) as error:
        load_config(write_config(tmp_path, text))

    message = str(error.value)
    assert "Invalid configuration" in message
    assert "config.toml" in message


def test_unknown_key_is_rejected(tmp_path):
    text = VALID_CONFIG + "\n[unexpected]\nvalue = true\n"

    with pytest.raises(ConfigError, match="unexpected"):
        load_config(write_config(tmp_path, text))


def test_missing_file_is_actionable(tmp_path):
    path = tmp_path / "missing.toml"

    with pytest.raises(ConfigError, match="Configuration file not found"):
        load_config(path)


def test_deepgram_url_must_use_wss(tmp_path):
    text = VALID_CONFIG.replace(
        "deepgram_url = \"wss://api.eu.deepgram.com/v1/listen\"",
        "deepgram_url = \"https://api.deepgram.com/v1/listen\"",
    )

    with pytest.raises(ConfigError, match="deepgram_url must start with wss://"):
        load_config(write_config(tmp_path, text))


@pytest.mark.parametrize(
    "hotkey",
    ["ctrl+alt+a", "ctrl+shift+esc", "ctrl+f25", "ctrl++f8", "CTRL+SHIFT+F8"],
)
def test_invalid_global_hotkey_is_rejected(tmp_path, hotkey):
    text = VALID_CONFIG + f'\n[ui.hotkeys]\ntoggle_overlay = "{hotkey}"\n'

    with pytest.raises(ConfigError, match="hotkeys"):
        load_config(write_config(tmp_path, text))


def test_empty_hotkey_disables_binding(tmp_path):
    text = VALID_CONFIG + '\n[ui.hotkeys]\ntoggle_overlay = ""\n'

    assert load_config(write_config(tmp_path, text)).ui.hotkeys.toggle_overlay == ""


def test_manual_hotkeys_accept_ctrl_alt_defaults_and_custom_keys(tmp_path):
    text = VALID_CONFIG + '\n[hotkeys]\nask_last_one = "ctrl+alt+q"\n'

    config = load_config(write_config(tmp_path, text))

    assert config.hotkeys.ask_last_one == "ctrl+alt+q"
    assert config.hotkeys.ask_selected == "ctrl+alt+s"


def test_duplicate_manual_hotkeys_name_the_conflicting_actions(tmp_path):
    text = (
        VALID_CONFIG
        + '\n[hotkeys]\nask_last_one = "ctrl+alt+q"\n'
        'ask_last = "ctrl+alt+q"\n'
    )

    with pytest.raises(ConfigError, match="ask_last"):
        load_config(write_config(tmp_path, text))


def test_duplicate_manual_hotkey_is_detected_even_when_modifier_order_differs(tmp_path):
    text = (
        VALID_CONFIG
        + '\n[hotkeys]\nask_last_one = "ctrl+alt+q"\n'
        'ask_last = "alt+ctrl+q"\n'
    )

    with pytest.raises(ConfigError, match="duplicates"):
        load_config(write_config(tmp_path, text))
