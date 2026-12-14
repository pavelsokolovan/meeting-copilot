from __future__ import annotations

import faulthandler
import sys
import threading
import traceback
from pathlib import Path

from .event_bus import EventBus
from .events import ErrorEvent


class Diagnostics:
    """Install process-wide exception diagnostics with privacy-safe stack logging."""

    def __init__(self, log_directory: str | Path, event_bus: EventBus | None = None) -> None:
        self.log_directory = Path(log_directory)
        self.event_bus = event_bus
        self.crash_path = self.log_directory / "crash.log"
        self._installed = False
        self._previous_handlers: tuple[object, ...] = ()
        self._fault_file = None

    def install(self) -> None:
        if self._installed:
            return
        self.log_directory.mkdir(parents=True, exist_ok=True)
        self._fault_file = self.crash_path.open("a", encoding="utf-8")
        faulthandler.enable(self._fault_file, all_threads=True)

        self._previous_handlers = (
            sys.excepthook,
            threading.excepthook,
        )
        sys.excepthook = self._sync_exception_hook
        threading.excepthook = self._thread_exception_hook
        try:
            import asyncio

            loop = asyncio.get_event_loop_policy().get_event_loop()
            loop.set_exception_handler(self._async_exception_handler)
        except Exception:
            pass
        self._installed = True

    def close(self) -> None:
        if not self._installed:
            return
        sys.excepthook, threading.excepthook = self._previous_handlers
        faulthandler.disable()
        if self._fault_file is not None:
            self._fault_file.close()
            self._fault_file = None
        self._installed = False

    def _write_exception(self, exc_type, exc, tb) -> None:
        safe_type = getattr(exc_type, "__name__", "Exception")
        lines = [f"{safe_type}\n"]
        if tb is not None:
            for frame in traceback.extract_tb(tb):
                lines.append(
                    f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}\n'
                )
        with self.crash_path.open("a", encoding="utf-8") as handle:
            handle.writelines(lines)

    def _sync_exception_hook(self, exc_type, exc, tb) -> None:
        self._write_exception(exc_type, exc, tb)
        previous = self._previous_handlers[0]
        if callable(previous):
            previous(exc_type, exc, tb)

    def _thread_exception_hook(self, args) -> None:
        self._write_exception(args.exc_type, args.exc_value, args.exc_traceback)
        previous = self._previous_handlers[1]
        if callable(previous):
            previous(args)

    def _async_exception_handler(self, loop, context) -> None:
        exc = context.get("exception")
        if exc is not None:
            self._write_exception(type(exc), exc, exc.__traceback__)
        if self.event_bus is not None:
            self.event_bus.publish(
                ErrorEvent("application", "A background operation failed.", True)
            )


def initialize_diagnostics(log_directory: str | Path, event_bus: EventBus | None = None) -> Diagnostics:
    diagnostics = Diagnostics(log_directory, event_bus)
    diagnostics.install()
    return diagnostics
