import logging

from copilot.event_bus import EventBus
from copilot.events import StatusChanged


def test_subscribe_publish_and_unsubscribe():
    bus = EventBus()
    received = []
    handler = received.append

    bus.subscribe(StatusChanged, handler)
    bus.publish(StatusChanged("core", "ready", ""))
    assert len(received) == 1

    bus.unsubscribe(StatusChanged, handler)
    bus.publish(StatusChanged("core", "ready", ""))
    assert len(received) == 1


def test_handler_failure_does_not_block_other_subscribers(caplog):
    bus = EventBus()
    received = []

    def failing(_: StatusChanged) -> None:
        raise RuntimeError("subscriber failure")

    bus.subscribe(StatusChanged, failing)
    bus.subscribe(StatusChanged, received.append)

    with caplog.at_level(logging.ERROR, logger="copilot.event_bus"):
        bus.publish(StatusChanged("core", "ready", ""))

    assert len(received) == 1
    assert "subscriber failed" in caplog.text.lower()
