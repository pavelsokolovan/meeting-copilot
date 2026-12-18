"""Windowed PyInstaller entry point."""

from __future__ import annotations

import multiprocessing

multiprocessing.freeze_support()

import ctypes
import io
import os
from pathlib import Path
import sys
import threading
import traceback


def _attach_parent_console() -> bool:
    if os.name != "nt":
        return False
    try:
        attached = ctypes.windll.kernel32.AttachConsole(-1)
        if not attached:
            return False
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
        sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)
        return True
    except (AttributeError, OSError):
        return False


def _redirect_windowed_streams() -> None:
    if sys.stdout is not None and sys.stderr is not None:
        return
    local_appdata = os.environ.get("LOCALAPPDATA")
    base = Path(local_appdata) if local_appdata else Path.home() / "AppData" / "Local"
    log_directory = base / "MeetingCopilot" / "logs"
    log_directory.mkdir(parents=True, exist_ok=True)
    stream = (log_directory / "launcher.log").open(
        "a", encoding="utf-8", buffering=1, errors="backslashreplace"
    )
    sys.stdout = stream
    sys.stderr = stream


def _show_error(exc_type) -> None:
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(
                None,
                "Meeting Copilot encountered an unexpected error. "
                "See the application logs for details.",
                "Meeting Copilot",
                0x10,
            )
        except (AttributeError, OSError):
            pass


def _exception_hook(exc_type, exc, tb) -> None:
    for frame in traceback.extract_tb(tb):
        sys.stderr.write(
            f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}\n'
        )
    sys.stderr.write(f"{getattr(exc_type, '__name__', 'Exception')}\n")
    _show_error(exc_type)


def _thread_exception_hook(args) -> None:
    _exception_hook(args.exc_type, args.exc_value, args.exc_traceback)


def main() -> int:
    arguments = sys.argv[1:]
    if "--selftest" in arguments or "--version" in arguments:
        _attach_parent_console()
    else:
        _redirect_windowed_streams()
    sys.excepthook = _exception_hook
    threading.excepthook = _thread_exception_hook
    from copilot.__main__ import main as app_main

    if "--version" in arguments:
        capture_path = os.environ.get("MEETING_COPILOT_VERSION_CAPTURE")
        if capture_path:
            original_stdout = sys.stdout
            captured = io.StringIO()
            sys.stdout = captured
            try:
                try:
                    app_main(arguments)
                except SystemExit as exc:
                    Path(capture_path).write_text(
                        captured.getvalue(), encoding="utf-8"
                    )
                    if original_stdout is not None:
                        print(captured.getvalue(), end="", file=original_stdout)
                    return int(exc.code or 0)
            finally:
                sys.stdout = original_stdout
        return app_main(arguments)
    if "--selftest" in arguments:
        return app_main(arguments)
    return app_main(["--overlay", *arguments])


if __name__ == "__main__":
    raise SystemExit(main())
