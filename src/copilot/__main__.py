"""Command-line entry point for Meeting Copilot."""

import argparse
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Meeting Copilot desktop application.")
    parser.add_argument("--overlay", action="store_true", help="Open the PySide6 overlay.")
    parser.add_argument("--config", help="Path to config.toml.")
    args = parser.parse_args(argv)
    if not args.overlay:
        return run_application(args.config)
    try:
        initialized = initialize_application(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    try:
        from .ui.app import run_overlay
    except ModuleNotFoundError as exc:
        if exc.name == "PySide6" or (exc.name and exc.name.startswith("PySide6.")):
            print(
                'PySide6 is required for the overlay; install with: '
                'python -m pip install -e ".[ui]"',
                file=sys.stderr,
            )
            return 2
        raise
    return run_overlay(initialized)


if __name__ == "__main__":
    raise SystemExit(main())
