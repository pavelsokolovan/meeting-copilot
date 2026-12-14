from __future__ import annotations

import json
import queue
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
import os
import time


SCHEMA_VERSION = 1


def default_sessions_directory() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / ".local" / "share"
    return base / "MeetingCopilot" / "sessions"


class SessionLog:
    """Bounded asynchronous JSONL session logger that never blocks the session."""

    def __init__(
        self,
        *,
        directory: str | Path | None = None,
        allow_text: bool = False,
        keep_sessions: int = 30,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.directory = Path(directory) if directory is not None else default_sessions_directory()
        self.allow_text = allow_text
        self.keep_sessions = max(1, keep_sessions)
        self._clock = clock
        self._queue: queue.Queue[dict | None] = queue.Queue(maxsize=1000)
        self._dropped_warned = False
        self._closed = False
        self.path: Path | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.path = self.directory / f"{stamp}.jsonl"
        self._thread = threading.Thread(
            target=self._writer,
            name="meeting-copilot-session-log",
            daemon=True,
        )
        self._thread.start()

    def record(self, record_type: str, **fields) -> None:
        if self._closed:
            return
        safe = dict(fields)
        if not self.allow_text:
            for key in (
                "text",
                "transcript",
                "answer",
                "question",
                "prompt",
                "notes",
                "document",
            ):
                safe.pop(key, None)
        record = {
            "type": record_type,
            "wall_clock": datetime.fromtimestamp(self._clock(), timezone.utc).isoformat(),
            "schema_version": SCHEMA_VERSION,
            **safe,
        }
        try:
            self._queue.put_nowait(record)
        except queue.Full:
            self._warn_drop()

    def _warn_drop(self) -> None:
        if not self._dropped_warned:
            self._dropped_warned = True
            print("Meeting Copilot: session log queue is full; some records will be dropped.", flush=True)

    def _writer(self) -> None:
        assert self.path is not None
        while True:
            item = self._queue.get()
            if item is None:
                break
            try:
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")
                    handle.flush()
            except OSError:
                self._warn_drop()
        self._retain()

    def _retain(self) -> None:
        try:
            files = sorted(self.directory.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in files[self.keep_sessions :]:
                old.unlink(missing_ok=True)
        except OSError:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._thread is not None:
            self._queue.put_nowait(None)
            self._thread.join(timeout=2)


def export_session_markdown(path: str | Path) -> str:
    source = Path(path)
    lines = ["# Meeting Copilot Session", ""]
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        record = json.loads(line)
        kind = record.get("type", "record")
        if kind in {"session_start", "session_end", "status", "error"}:
            lines.append(f"- **{kind}**: {record.get('detail', '')}")
        elif kind == "turn" and "text" in record:
            lines.append(f"- Transcript: {record['text']}")
        elif kind == "question" and "text" in record:
            lines.append(f"- Question: {record['text']}")
        elif kind == "answer" and "text" in record:
            lines.append(f"- Answer: {record['text']}")
    return "\n".join(lines) + "\n"
