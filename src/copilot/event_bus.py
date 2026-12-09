"""A synchronous, thread-safe in-process event bus."""

from collections import defaultdict
from collections.abc import Callable
from threading import RLock
from typing import Any, TypeVar


EventType = TypeVar("EventType")
EventHandler = Callable[[Any], None]


class EventBus:
    """Own and dispatch subscriptions for a single application process."""

    def __init__(self) -> None:
        self._handlers: dict[type[Any], list[EventHandler]] = defaultdict(list)
        self._lock = RLock()

    def subscribe(self, event_type: type[EventType], handler: EventHandler) -> None:
        with self._lock:
            if handler not in self._handlers[event_type]:
                self._handlers[event_type].append(handler)

    def unsubscribe(self, event_type: type[EventType], handler: EventHandler) -> None:
        with self._lock:
            handlers = self._handlers.get(event_type)
            if handlers is None:
                return
            try:
                handlers.remove(handler)
            except ValueError:
                return
            if not handlers:
                del self._handlers[event_type]

    def publish(self, event: Any) -> None:
        event_type = type(event)
        with self._lock:
            handlers = tuple(self._handlers.get(event_type, ()))

        import logging

        logger = logging.getLogger("copilot.event_bus")
        for handler in handlers:
            try:
                handler(event)
            except Exception:
                logger.exception(
                    "Event subscriber failed for %s",
                    event_type.__name__,
                )
