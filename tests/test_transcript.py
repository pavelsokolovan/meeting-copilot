from datetime import datetime, timezone
from copilot.event_bus import EventBus
from copilot.events import ErrorEvent, TranscriptFinal, TurnCommitted
from copilot.transcript import TranscriptRecorder


STARTED = datetime(2026, 12, 22, 14, 3, 0, tzinfo=timezone.utc)


def _recorder(bus: EventBus) -> TranscriptRecorder:
    return TranscriptRecorder(bus, session_started=STARTED)


def test_writes_both_speakers_as_bom_crlf_and_preserves_unicode(tmp_path):
    bus = EventBus()
    recorder = _recorder(bus)
    recorder.set_enabled(True, tmp_path)

    bus.publish(TranscriptFinal("Cześć, czy to jest plan № 1?", "pl", 12, 15))
    bus.publish(
        TurnCommitted(2, "Привіт, zażółć gęślą jaźń.", "uk", 20, 23, "voice", "ME")
    )
    recorder.close()

    path = recorder.path
    assert path is not None
    data = path.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf")
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert data.decode("utf-8-sig") == (
        "[14:03:12] Them: Cześć, czy to jest plan № 1?\r\n"
        "[14:03:20] Me: Привіт, zażółć gęślą jaźń.\r\n"
    )


def test_enable_mid_session_backfills_and_reuses_file_without_duplicates(tmp_path):
    bus = EventBus()
    recorder = _recorder(bus)
    bus.publish(TranscriptFinal("First", "en", 1, 2))
    bus.publish(
        TurnCommitted(2, "Second", "en", 3, 4, "voice", "ME")
    )

    recorder.set_enabled(True, tmp_path)
    recorder._commands.join()
    recorder.set_enabled(False, tmp_path)
    recorder.set_enabled(True, tmp_path)
    recorder.close()

    path = recorder.path
    assert path is not None
    assert path.read_bytes().decode("utf-8-sig") == (
        "[14:03:01] Them: First\r\n"
        "[14:03:03] Me: Second\r\n"
    )


def test_raw_them_line_is_written_whole_past_question_limit(tmp_path):
    bus = EventBus()
    recorder = _recorder(bus)
    recorder.set_enabled(True, tmp_path)
    text = "x" * 1200

    bus.publish(TranscriptFinal(text, "en", 0, 1))
    recorder.close()

    assert recorder.path is not None
    assert recorder.path.read_bytes().decode("utf-8-sig").endswith(
        f"Them: {text}\r\n"
    )


def test_unwritable_folder_reports_error_then_retry_rewrites_everything(
    tmp_path,
):
    folder = tmp_path / "blocked"
    folder.write_text("not a directory", encoding="utf-8")
    bus = EventBus()
    errors = []
    bus.subscribe(ErrorEvent, errors.append)
    recorder = _recorder(bus)
    recorder.set_enabled(True, folder)
    bus.publish(TranscriptFinal("Kept one", "en", 1, 2))
    recorder._commands.join()

    assert not recorder.path
    assert errors
    assert errors[-1].component == "transcript"
    assert errors[-1].recoverable

    folder.unlink()
    folder.mkdir()
    bus.publish(
        TurnCommitted(2, "Kept two", "en", 3, 4, "voice", "ME")
    )
    recorder.retry()
    recorder.close()

    assert recorder.path is not None
    assert recorder.path.read_bytes().decode("utf-8-sig") == (
        "[14:03:01] Them: Kept one\r\n"
        "[14:03:03] Me: Kept two\r\n"
    )


def test_disabled_recorder_creates_no_folder_or_file(tmp_path):
    bus = EventBus()
    folder = tmp_path / "never-created"
    recorder = _recorder(bus)
    recorder.set_enabled(False, folder)
    bus.publish(TranscriptFinal("Not saved", "en", 0, 1))
    recorder.close()

    assert not folder.exists()
    assert recorder.path is None


def test_second_session_does_not_overwrite_the_first_file(tmp_path):
    bus_one = EventBus()
    first = _recorder(bus_one)
    first.set_enabled(True, tmp_path)
    bus_one.publish(TranscriptFinal("One", "en", 0, 1))
    first.close()

    bus_two = EventBus()
    second = _recorder(bus_two)
    second.set_enabled(True, tmp_path)
    bus_two.publish(TranscriptFinal("Two", "en", 0, 1))
    second.close()

    assert first.path is not None
    assert second.path is not None
    assert first.path != second.path
    assert second.path.stem.endswith("_2")
    assert "One" in first.path.read_text(encoding="utf-8-sig")
    assert "Two" in second.path.read_text(encoding="utf-8-sig")
