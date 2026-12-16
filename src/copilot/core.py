"""Application startup foundation."""

from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .config import AppConfig, load_config
from .event_bus import EventBus
from .logging_utils import setup_logging
from .paths import config_path as default_config_path


@dataclass(frozen=True, slots=True)
class ApplicationFoundation:
    """Information produced by M0 startup initialization."""

    application_name: str
    version: str
    config: AppConfig
    event_bus: EventBus
    log_path: Path
    config_path: Path


def initialize_application(
    config_path: str | Path | None = None,
    log_directory: str | Path | None = None,
) -> ApplicationFoundation:
    """Load configuration, configure logging, and create the core foundation."""
    selected_config_path = (
        Path(config_path) if config_path is not None else default_config_path()
    )
    config = load_config(selected_config_path)
    log_path = setup_logging(log_directory)
    event_bus = EventBus()
    from .diagnostics import initialize_diagnostics

    initialize_diagnostics(log_directory or log_path.parent, event_bus)
    from .performance import set_below_normal_priority

    set_below_normal_priority(
        getattr(getattr(config, "performance", None), "process_priority", "below_normal")
        == "below_normal"
    )
    foundation = ApplicationFoundation(
        application_name="Meeting Copilot",
        version=__version__,
        config=config,
        event_bus=event_bus,
        log_path=log_path,
        config_path=selected_config_path,
    )

    import logging

    logger = logging.getLogger("copilot")
    logger.info("Meeting Copilot %s startup initialized", __version__)
    logger.info("Configuration loaded and validated from %s", selected_config_path)
    logger.info("Core foundation initialized with EventBus")
    return foundation
