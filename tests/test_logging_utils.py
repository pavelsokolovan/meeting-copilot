from copilot.logging_utils import setup_logging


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
