import os
from pathlib import Path
import subprocess
import sys


def test_stt_and_application_import_without_optional_stt_packages():
    source_root = Path(__file__).resolve().parents[1] / "src"
    code = """
import builtins
real_import = builtins.__import__
def guarded_import(name, *args, **kwargs):
    if name.split(".", 1)[0] in {
        "faster_whisper", "ctranslate2", "webrtcvad",
        "websockets", "dotenv", "keyring", "PySide6",
    }:
        raise AssertionError(f"optional import attempted: {name}")
    return real_import(name, *args, **kwargs)
builtins.__import__ = guarded_import
import copilot
import copilot.stt
import copilot.session
import copilot.runtime
import copilot.ui.viewmodel
"""
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(source_root)
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )

    assert result.returncode == 0, result.stderr
