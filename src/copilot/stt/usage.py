"""Persistent, local-only accounting for audio streamed to Deepgram."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import errno
import json
import math
import os
from pathlib import Path
import tempfile
import time

from .base import STTBackendError


class UsageLedgerError(STTBackendError):
    """The persisted Deepgram usage ledger cannot be trusted or updated."""


def default_usage_path() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "MeetingCopilot" / "deepgram-usage.json"
    return Path.home() / ".local" / "share" / "MeetingCopilot" / "deepgram-usage.json"


class DeepgramUsageStore:
    """Read and atomically persist cumulative Deepgram audio seconds."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else default_usage_path()
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def load(self) -> float:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return 0.0
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raise UsageLedgerError(
                "Deepgram usage ledger could not be read; repair or move the file "
                "before enabling cloud STT."
            ) from None

        version = data.get("schema_version") if isinstance(data, dict) else None
        if type(version) is not int or version != 1:
            raise UsageLedgerError(
                "Deepgram usage ledger has an unsupported schema; repair or move "
                "the file before enabling cloud STT."
            )
        total = data.get("total_streamed_seconds")
        if (
            isinstance(total, bool)
            or not isinstance(total, (int, float))
            or not _is_finite_number(total)
            or total < 0
        ):
            raise UsageLedgerError(
                "Deepgram usage ledger contains an invalid usage value; repair or "
                "move the file before enabling cloud STT."
            )
        return float(total)

    def save(self, total_streamed_seconds: float) -> None:
        if (
            isinstance(total_streamed_seconds, bool)
            or not isinstance(total_streamed_seconds, (int, float))
            or not _is_finite_number(total_streamed_seconds)
            or total_streamed_seconds < 0
        ):
            raise UsageLedgerError("Deepgram usage must be a finite non-negative number.")

        updated_at = self._clock().astimezone(timezone.utc).isoformat().replace(
            "+00:00", "Z"
        )
        payload = {
            "schema_version": 1,
            "total_streamed_seconds": float(total_streamed_seconds),
            "updated_at": updated_at,
        }
        temporary_path: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
                json.dump(payload, temporary, separators=(",", ":"), allow_nan=False)
                temporary.flush()
                os.fsync(temporary.fileno())
            _replace_with_retry(temporary_path, self.path)
        except OSError as error:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise UsageLedgerError(
                "Deepgram usage ledger could not be saved "
                f"({_save_error_detail(error)}); cloud STT was stopped to avoid "
                "losing usage accounting."
            ) from None


def _replace_with_retry(source: Path, target: Path) -> None:
    delays = (0.03, 0.08, 0.18)
    for attempt in range(len(delays) + 1):
        try:
            source.replace(target)
            return
        except OSError as error:
            if (
                not _is_retryable_windows_replace_error(error)
                or attempt == len(delays)
            ):
                raise
            time.sleep(delays[attempt])


def _is_retryable_windows_replace_error(error: OSError) -> bool:
    windows_error = getattr(error, "winerror", None)
    if windows_error is not None:
        return windows_error in {5, 32, 33}
    return os.name == "nt" and error.errno in {errno.EACCES, errno.EPERM}


def _save_error_detail(error: OSError) -> str:
    windows_error = getattr(error, "winerror", None)
    if windows_error == 32:
        return "file is in use by another process (Windows error 32)"
    if windows_error == 33:
        return "file is locked by another process (Windows error 33)"
    if windows_error == 5:
        return "access denied (Windows error 5)"
    if error.errno in {errno.EACCES, errno.EPERM}:
        return "access denied"
    if error.errno == errno.ENOSPC:
        return "disk is full"
    if windows_error is not None:
        return f"Windows error {windows_error}"
    if error.errno is not None:
        return f"operating-system error {error.errno}"
    return "I/O error"


def _is_finite_number(value: int | float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:
        return False
