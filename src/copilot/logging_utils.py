"""Standard-library application logging configuration."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys

from .paths import log_dir


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


class _CurrentStderrHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        stream = sys.stderr
        if stream is None:
            return
        self.stream = stream
        super().emit(record)


def default_log_directory() -> Path:
    return log_dir()


def setup_logging(log_directory: str | Path | None = None) -> Path:
    """Configure one console and one rotating file handler for copilot."""
    directory = (
        Path(log_directory)
        if log_directory is not None
        else default_log_directory()
    )
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "meeting-copilot.log"

    logger = logging.getLogger("copilot")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    for handler in list(logger.handlers):
        if getattr(handler, "_meeting_copilot_handler", False):
            logger.removeHandler(handler)
            handler.close()

    formatter = logging.Formatter(LOG_FORMAT)

    console = _CurrentStderrHandler()
    console.setFormatter(formatter)
    console._meeting_copilot_handler = True
    logger.addHandler(console)

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    file_handler._meeting_copilot_handler = True
    logger.addHandler(file_handler)

    return log_path
