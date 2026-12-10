import os
from pathlib import Path
import subprocess
import sys


def test_detection_and_context_import_without_optional_packages():
    source_root = Path(__file__).resolve().parents[1] / "src"
    code = """
import builtins
real_import = builtins.__import__
blocked = {"faster_whisper", "ctranslate2", "webrtcvad", "anthropic"}
def guarded_import(name, *args, **kwargs):
    if name.split(".", 1)[0] in blocked:
        raise AssertionError(f"optional import attempted: {name}")
    return real_import(name, *args, **kwargs)
builtins.__import__ = guarded_import
import copilot.detect
import copilot.llm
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
