import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog

from copilot.ui import first_run


def test_first_run_saves_required_key_and_records_completion(
    monkeypatch, tmp_path
):
    app = QApplication.instance() or QApplication([])
    values = {}
    monkeypatch.setattr(first_run, "user_dir", lambda: tmp_path)
    monkeypatch.setattr(first_run, "get_anthropic_api_key", lambda _path: None)
    monkeypatch.setattr(first_run, "get_deepgram_api_key", lambda _path: None)

    def save_key(name, value):
        values[name] = value

    monkeypatch.setattr(first_run, "set_api_key", save_key)
    dialog = first_run.FirstRunSetupDialog(str(tmp_path / "config.toml"))
    dialog.anthropic.setText("anthropic-test-key")
    dialog._save()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert values == {"ANTHROPIC_API_KEY": "anthropic-test-key"}
    assert (tmp_path / "first-run-complete").read_text(encoding="ascii") == "1\n"
    app.processEvents()
