import json
from datetime import datetime, timezone

import pytest

from copilot.stt.usage import DeepgramUsageStore, UsageLedgerError


def fixed_clock():
    return datetime(2026, 12, 10, 12, 34, 56, tzinfo=timezone.utc)


def test_missing_usage_file_starts_at_zero(tmp_path):
    store = DeepgramUsageStore(tmp_path / "usage.json", clock=fixed_clock)

    assert store.load() == 0


def test_usage_is_validated_persisted_and_cumulative_across_instances(tmp_path):
    path = tmp_path / "nested" / "usage.json"
    first = DeepgramUsageStore(path, clock=fixed_clock)
    first.save(12.5)

    document = json.loads(path.read_text(encoding="utf-8"))
    assert document == {
        "schema_version": 1,
        "total_streamed_seconds": 12.5,
        "updated_at": "2026-12-10T12:34:56Z",
    }
    assert DeepgramUsageStore(path).load() == 12.5


def test_save_replaces_target_with_sibling_temporary_file(tmp_path, monkeypatch):
    path = tmp_path / "usage.json"
    path.write_text('{"schema_version": 1}', encoding="utf-8")
    replaced = []
    original_replace = type(path).replace

    def observe_replace(source, target):
        assert source.parent == target.parent
        assert source != target
        assert json.loads(target.read_text(encoding="utf-8")) == {
            "schema_version": 1
        }
        replaced.append(source)
        return original_replace(source, target)

    monkeypatch.setattr(type(path), "replace", observe_replace)
    DeepgramUsageStore(path, clock=fixed_clock).save(4.0)

    assert len(replaced) == 1
    assert not replaced[0].exists()
    assert DeepgramUsageStore(path).load() == 4.0


@pytest.mark.parametrize(
    "contents",
    [
        "{not json",
        '{"schema_version": 2, "total_streamed_seconds": 1}',
        '{"schema_version": true, "total_streamed_seconds": 1}',
        '{"schema_version": 1, "total_streamed_seconds": -1}',
        '{"schema_version": 1, "total_streamed_seconds": NaN}',
        '{"schema_version": 1, "total_streamed_seconds": Infinity}',
        '{"schema_version": 1, "total_streamed_seconds": true}',
    ],
)
def test_invalid_ledger_fails_closed(tmp_path, contents):
    path = tmp_path / "usage.json"
    path.write_text(contents, encoding="utf-8")

    with pytest.raises(UsageLedgerError):
        DeepgramUsageStore(path).load()


def test_write_error_is_reported_and_does_not_replace_existing_file(
    tmp_path,
    monkeypatch,
):
    path = tmp_path / "usage.json"
    path.write_text("original", encoding="utf-8")

    def fail_replace(source, target):
        raise OSError("disk unavailable")

    monkeypatch.setattr(type(path), "replace", fail_replace)
    with pytest.raises(UsageLedgerError, match="could not be saved"):
        DeepgramUsageStore(path, clock=fixed_clock).save(5.0)

    assert path.read_text(encoding="utf-8") == "original"
    assert list(tmp_path.iterdir()) == [path]


def test_transient_windows_file_lock_retries_atomic_replace(tmp_path, monkeypatch):
    path = tmp_path / "usage.json"
    original_replace = type(path).replace
    attempts = []

    def fail_twice(source, target):
        attempts.append(target)
        if len(attempts) < 3:
            error = OSError("sharing violation")
            error.winerror = 32
            raise error
        return original_replace(source, target)

    monkeypatch.setattr(type(path), "replace", fail_twice)
    store = DeepgramUsageStore(path, clock=fixed_clock)

    store.save(8.0)

    assert len(attempts) == 3
    assert store.load() == 8.0


def test_persistent_windows_file_lock_reports_actionable_reason(
    tmp_path,
    monkeypatch,
):
    path = tmp_path / "usage.json"

    def fail_replace(source, target):
        error = OSError("sharing violation")
        error.winerror = 32
        raise error

    monkeypatch.setattr(type(path), "replace", fail_replace)
    with pytest.raises(UsageLedgerError, match="file is in use"):
        DeepgramUsageStore(path, clock=fixed_clock).save(5.0)

    assert list(tmp_path.iterdir()) == []
