from copilot import __version__
from copilot.__main__ import run_application
from copilot.core import initialize_application


def test_initialize_application_returns_foundation():
    foundation = initialize_application()

    assert foundation.application_name == "Meeting Copilot"
    assert foundation.version == __version__


def test_run_application_prints_startup_message(capsys):
    status = run_application()

    captured = capsys.readouterr()
    assert status == 0
    assert "Meeting Copilot" in captured.out
    assert __version__ in captured.out


def test_run_application_returns_nonzero_for_missing_config(tmp_path, capsys):
    missing = tmp_path / "missing.toml"

    status = run_application(str(missing), str(tmp_path / "logs"))

    captured = capsys.readouterr()
    assert status != 0
    assert "Configuration error" in captured.err
    assert "Configuration file not found" in captured.err
