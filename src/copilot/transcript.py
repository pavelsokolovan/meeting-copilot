"""Asynchronous, opt-in writing of one listening session's transcript."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from pathlib import Path
import queue
import threading
import time
from typing import Callable

from .event_bus import EventBus
from .events import ErrorEvent, StatusChanged, TranscriptFinal, TurnCommitted


_logger = logging.getLogger("copilot.transcript")


def default_transcript_folder() -> Path:
    """Resolve the user's redirected Documents directory with Qt."""
    from PySide6.QtCore import QStandardPaths

    documents = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.DocumentsLocation
    )
    if not documents:
        raise RuntimeError("Could not resolve the Windows Documents folder.")
    return Path(documents) / "Meeting Copilot" / "Transcripts"


@dataclass(frozen=True, slots=True)
class TranscriptLine:
    occurred_at: datetime
    speaker: str
    text: str

    def render(self) -> str:
        return (
            f"[{self.occurred_at:%H:%M:%S}] {self.speaker}: {self.text}\r\n"
        )


@dataclass(frozen=True, slots=True)
class _WriteAll:
    folder: Path
    lines: tuple[TranscriptLine, ...]


@dataclass(frozen=True, slots=True)
class _Append:
    line: TranscriptLine


@dataclass(frozen=True, slots=True)
class _Disable:
    pass


@dataclass(frozen=True, slots=True)
class _Close:
    pass


class TranscriptRecorder:
    """Collect a complete session and serialize all file I/O on one worker."""

    def __init__(
        self,
        bus: EventBus,
        *,
        session_started: datetime | None = None,
        folder_resolver: Callable[[], Path] = default_transcript_folder,
    ) -> None:
        self.bus = bus
        self.session_started = (
            datetime.now().astimezone()
            if session_started is None
            else session_started
        )
        if self.session_started.tzinfo is None:
            self.session_started = self.session_started.astimezone()
        self._folder_resolver = folder_resolver
        self._lines: list[TranscriptLine] = []
        self._enabled = False
        self._folder: Path | None = None
        self._path: Path | None = None
        self._worker_path: Path | None = None
        self._worker_enabled = False
        self._write_failed = False
        self._closed = False
        self._lock = threading.Lock()
        self._commands: queue.Queue[
            _WriteAll | _Append | _Disable | _Close
        ] = queue.Queue()
        self._worker = threading.Thread(
            target=self._run_writer,
            name="meeting-copilot-transcript",
            daemon=True,
        )
        self.bus.subscribe(TranscriptFinal, self._on_final)
        self.bus.subscribe(TurnCommitted, self._on_turn_committed)
        self._worker.start()

    @property
    def path(self) -> Path | None:
        with self._lock:
            return self._path

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(
        self,
        enabled: bool,
        folder: str | Path = "",
    ) -> None:
        with self._lock:
            if self._closed:
                return
            self._enabled = enabled
            if not enabled:
                self._commands.put_nowait(_Disable())
                self.bus.publish(StatusChanged("transcript", "off", ""))
                return
            resolved = self._resolve_folder(folder)
            self._folder = resolved
            lines = tuple(self._lines)
            self._commands.put_nowait(_WriteAll(resolved, lines))

    def retry(self) -> None:
        with self._lock:
            if self._closed or self._folder is None:
                return
            self._enabled = True
            self._commands.put_nowait(_WriteAll(self._folder, tuple(self._lines)))

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._commands.put_nowait(_Close())
        self.bus.unsubscribe(TranscriptFinal, self._on_final)
        self.bus.unsubscribe(TurnCommitted, self._on_turn_committed)
        self._worker.join()

    def _on_final(self, event: TranscriptFinal) -> None:
        if event.text.strip():
            self._record(
                event.t_start,
                "Them",
                event.text,
                duration=max(0.0, event.t_end - event.t_start),
                phrase_end_mono=event.speech_end_mono,
            )

    def _on_turn_committed(self, event: TurnCommitted) -> None:
        if event.speaker == "ME" and event.text.strip():
            self._record(event.t_start, "Me", event.text)

    def _record(
        self,
        t_start: float,
        speaker: str,
        text: str,
        *,
        duration: float = 0.0,
        phrase_end_mono: float | None = None,
    ) -> None:
        if phrase_end_mono is None:
            occurred_at = datetime.fromtimestamp(
                self.session_started.timestamp() + max(0.0, t_start),
                self.session_started.tzinfo,
            )
        else:
            phrase_end = datetime.now().astimezone() + (
                timedelta(seconds=phrase_end_mono - time.monotonic())
            )
            occurred_at = phrase_end - timedelta(seconds=duration)
        line = TranscriptLine(
            occurred_at,
            speaker,
            " ".join(text.split()),
        )
        with self._lock:
            if self._closed:
                return
            self._lines.append(line)
            if self._enabled:
                self._commands.put_nowait(_Append(line))

    def _resolve_folder(self, folder: str | Path) -> Path:
        value = str(folder).strip()
        return Path(value).expanduser() if value else self._folder_resolver()

    def _run_writer(self) -> None:
        while True:
            command = self._commands.get()
            try:
                if isinstance(command, _Close):
                    return
                if isinstance(command, _Disable):
                    self._worker_enabled = False
                    continue
                if isinstance(command, _WriteAll):
                    self._worker_enabled = True
                    self._write_failed = False
                    self._write_all(command.folder, command.lines)
                elif self._worker_enabled and not self._write_failed:
                    self._append(command.line)
            except Exception:
                self._write_failed = True
                _logger.exception("Transcript file write failed")
                self.bus.publish(
                    StatusChanged("transcript", "error", self._detail_path())
                )
                self.bus.publish(
                    ErrorEvent(
                        "transcript",
                        "Can't write the transcript file. Lines are kept until "
                        "you stop the session.",
                        True,
                    )
                )
            finally:
                self._commands.task_done()

    def _write_all(
        self,
        folder: Path,
        lines: tuple[TranscriptLine, ...],
    ) -> None:
        if not lines:
            with self._lock:
                if self._folder == folder and self._path is not None:
                    detail = str(self._path)
                else:
                    detail = ""
            self.bus.publish(StatusChanged("transcript", "saving", detail))
            return
        if (
            self._worker_path is None
            or self._worker_path.parent != folder
            or not self._worker_path.exists()
        ):
            self._worker_path = self._new_path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        temporary = self._worker_path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
            for line in lines:
                stream.write(line.render())
                stream.flush()
        temporary.replace(self._worker_path)
        with self._lock:
            self._path = self._worker_path
        self.bus.publish(
            StatusChanged("transcript", "saving", str(self._worker_path))
        )

    def _append(self, line: TranscriptLine) -> None:
        path = self._worker_path
        if path is None:
            folder = self._folder
            if folder is None:
                raise RuntimeError("Transcript folder is not configured.")
            self._write_all(folder, (line,))
            return
        with path.open("a", encoding="utf-8-sig", newline="") as stream:
            stream.write(line.render())
            stream.flush()
        self.bus.publish(StatusChanged("transcript", "saving", str(path)))

    def _new_path(self, folder: Path) -> Path:
        stem = f"{self.session_started:%Y-%m-%d_%H-%M-%S}_transcript"
        path = folder / f"{stem}.txt"
        suffix = 2
        while path.exists():
            path = folder / f"{stem}_{suffix}.txt"
            suffix += 1
        return path

    def _detail_path(self) -> str:
        with self._lock:
            return str(self._path) if self._path is not None else ""
