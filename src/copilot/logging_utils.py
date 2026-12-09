"""Standard-library application logging configuration."""

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def default_log_directory() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "MeetingCopilot" / "logs"
    return Path.home() / ".meeting-copilot" / "logs"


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

    console = logging.StreamHandler()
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
