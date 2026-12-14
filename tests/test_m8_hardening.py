from __future__ import annotations

import asyncio
import json

from copilot.events import AnswerPainted, TranscriptFinal
from copilot.metrics import MetricsCollector, percentile
from copilot.session_log import SessionLog, export_session_markdown


def test_session_log_text_is_privacy_gated(tmp_path):
    log = SessionLog(directory=tmp_path, allow_text=False)
    log.start()
    log.record("question", text="private spoken question")
    log.record("answer", answer="private answer")
    log.close()
    line = log.path.read_text(encoding="utf-8")
    assert "private" not in line
    assert '"schema_version":1' in line


def test_session_log_export(tmp_path):
    source = tmp_path / "session.jsonl"
    source.write_text(
        json.dumps({"type": "session_start", "detail": "started"}) + "\n",
        encoding="utf-8",
    )
    markdown = export_session_markdown(source)
    assert "Meeting Copilot Session" in markdown


def test_metrics_percentiles_and_answer_painted():
    assert percentile([1.0, 2.0, 3.0], 50) == 2.0
    assert percentile([], 95) is None
    event = AnswerPainted("question-1", 12.5)
    assert event.question_id == "question-1"
    assert event.t == 12.5


def test_transcript_final_has_monotonic_optional_fields():
    event = TranscriptFinal("hello", "en", 1.0, 2.0)
    assert event.speech_end_mono is None
    assert event.final_mono is None
