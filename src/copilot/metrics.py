from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from .event_bus import EventBus
from .events import (
    AnswerPainted,
    AnswerAborted,
    AnswerDone,
    AnswerStarted,
    QuestionDetected,
    StatusChanged,
    TranscriptFinal,
)


class MetricsCollector:
    def __init__(
        self,
        bus: EventBus,
        session_id: str,
        directory: str | Path,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.bus = bus
        self.session_id = session_id
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / f"{session_id}.metrics.jsonl"
        self._clock = clock
        self._lock = threading.RLock()
        self._records: dict[str, dict] = {}

    def start(self) -> None:
        self.bus.subscribe(QuestionDetected, self._question)
        self.bus.subscribe(AnswerStarted, self._started)
        self.bus.subscribe(AnswerDone, self._done)
        self.bus.subscribe(AnswerAborted, self._aborted)
        self.bus.subscribe(AnswerPainted, self._painted)

    def _question(self, event: QuestionDetected) -> None:
        key = str(event.question_id)
        with self._lock:
            record = self._records.setdefault(key, {"question_id": key, "turn_id": event.turn_id})
            record.update(
                {
                    "language": event.lang,
                    "detect_reason": event.reason,
                    "t_speech_end": getattr(event, "t_end_mono", None),
                    "t_question": self._clock(),
                }
            )

    def _started(self, event: AnswerStarted) -> None:
        key = str(event.question_id)
        with self._lock:
            record = self._records.setdefault(key, {"question_id": key})
            record["t_request"] = record.get("t_question", self._clock())
            record["outcome"] = "pending"

    def _done(self, event: AnswerDone) -> None:
        key = str(event.question_id)
        with self._lock:
            record = self._records.setdefault(key, {"question_id": key})
            record.update(event.timings)
            record["outcome"] = "completed"
            self._write(record)

    def _aborted(self, event: AnswerAborted) -> None:
        key = str(event.question_id)
        with self._lock:
            record = self._records.setdefault(key, {"question_id": key})
            record["outcome"] = event.reason
            self._write(record)

    def _painted(self, event: AnswerPainted) -> None:
        with self._lock:
            record = self._records.setdefault(str(event.question_id), {"question_id": str(event.question_id)})
            record["t_ui_first_text"] = event.t

    def _write(self, record: dict) -> None:
        payload = dict(record)
        payload["session_id"] = self.session_id
        payload["timestamp"] = datetime.now().isoformat()
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._records.pop(str(record["question_id"]), None)


def percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    index = (len(ordered) - 1) * percentile / 100.0
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = index - lower
    return ordered[lower] * (1 - fraction) + ordered[upper] * fraction
