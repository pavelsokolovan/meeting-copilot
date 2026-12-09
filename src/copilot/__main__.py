"""Command-line entry point for Meeting Copilot."""

import sys

from .config import ConfigError
from .core import initialize_application


def run_application(
    config_path: str | None = None,
    log_directory: str | None = None,
) -> int:
    """Initialize M0 and return a process status."""
    try:
        initialized = initialize_application(config_path, log_directory)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    print(
        f"Meeting Copilot {initialized.version} started "
        f"(config: {initialized.config_path})"
    )
    print("Core foundation initialized; application startup is complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_application())
