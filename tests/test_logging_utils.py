import io
import logging
import sys

from copilot.logging_utils import setup_logging


def test_console_handler_tracks_the_current_stderr(monkeypatch, tmp_path):
    first = io.StringIO()
    second = io.StringIO()
    monkeypatch.setattr(sys, "stderr", first)
    setup_logging(tmp_path)
    logger = logging.getLogger("copilot")

    logger.info("first stream")
    monkeypatch.setattr(sys, "stderr", second)
    logger.info("second stream")

    assert "first stream" in first.getvalue()
    assert "second stream" in second.getvalue()


def test_repeated_setup_does_not_duplicate_handlers(tmp_path):
    first = setup_logging(tmp_path)
    second = setup_logging(tmp_path)

    import logging

    logger = logging.getLogger("copilot")
    own_handlers = [
        handler
        for handler in logger.handlers
        if getattr(handler, "_meeting_copilot_handler", False)
    ]

    assert first == second
    assert len(own_handlers) == 2
    assert first.is_file()
