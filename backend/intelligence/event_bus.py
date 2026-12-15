"""In-process event bus for collaborative trading intelligence research.

This module does not connect to a broker, submit orders, or modify
trading configuration. It is an initial single-process implementation.
"""

from collections import defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import threading
import uuid


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Event:
    """Immutable event envelope."""

    event_id: str
    event_type: str
    timestamp: datetime
    payload: dict


class EventBus:
    """Thread-safe synchronous event publisher and subscriber."""

    def __init__(self, history_limit=500):
        if isinstance(history_limit, bool) or not isinstance(history_limit, int):
            raise TypeError("history_limit must be an integer")

        if history_limit < 1:
            raise ValueError("history_limit must be positive")

        self._lock = threading.RLock()
        self._subscribers = defaultdict(dict)
        self._history = deque(maxlen=history_limit)

    def subscribe(self, event_type, handler):
        """Subscribe a callable to an event type or '*' for all events."""

        if not isinstance(event_type, str) or not event_type.strip():
            raise ValueError("event_type must be a non-empty string")

        if not callable(handler):
            raise TypeError("handler must be callable")

        event_type = event_type.strip()
        subscription_id = str(uuid.uuid4())

        with self._lock:
            self._subscribers[event_type][subscription_id] = handler

        return subscription_id

    def unsubscribe(self, subscription_id):
        """Remove a subscription. Return True when one was found."""

        with self._lock:
            for event_type, handlers in list(self._subscribers.items()):
                if subscription_id in handlers:
                    del handlers[subscription_id]

                    if not handlers:
                        del self._subscribers[event_type]

                    return True

        return False

    def publish(self, event_type, payload):
        """Publish an event and notify matching subscribers."""

        if not isinstance(event_type, str) or not event_type.strip():
            raise ValueError("event_type must be a non-empty string")

        if not isinstance(payload, dict):
            raise TypeError("payload must be a dictionary")

        event_type = event_type.strip()

        event = Event(
            event_id=str(uuid.uuid4()),
            event_type=event_type,
            timestamp=datetime.now(timezone.utc),
            payload=deepcopy(payload),
        )

        with self._lock:
            self._history.append(event)

            handlers = list(
                self._subscribers.get(event_type, {}).values()
            ) + list(
                self._subscribers.get("*", {}).values()
            )

        for handler in handlers:
            try:
                handler(deepcopy(event))
            except Exception:
                logger.exception(
                    "Event subscriber failed: event_type=%s",
                    event_type,
                )

        return deepcopy(event)

    def restore_history(self, events):
        """Restore persisted events without notifying subscribers."""

        if not isinstance(events, (list, tuple)):
            raise TypeError("events must be a list or tuple")

        valid_events = []
        seen_ids = set()

        for event in events:
            if not isinstance(event, Event):
                raise TypeError("each restored item must be an Event")

            if not isinstance(event.event_id, str) or not event.event_id.strip():
                raise ValueError("event_id must be a non-empty string")

            if not isinstance(event.event_type, str) or not event.event_type.strip():
                raise ValueError("event_type must be a non-empty string")

            if (
                not isinstance(event.timestamp, datetime)
                or event.timestamp.tzinfo is None
                or event.timestamp.utcoffset() is None
            ):
                raise ValueError("event timestamp must be timezone-aware")

            if not isinstance(event.payload, dict):
                raise TypeError("event payload must be a dictionary")

            if event.event_id not in seen_ids:
                valid_events.append(deepcopy(event))
                seen_ids.add(event.event_id)

        with self._lock:
            existing_ids = {
                event.event_id for event in self._history
            }

            restored = 0
            for event in valid_events:
                if event.event_id in existing_ids:
                    continue

                self._history.append(event)
                existing_ids.add(event.event_id)
                restored += 1

        return restored

    def history(self, limit=50, event_type=None):
        """Return recent events, optionally filtered by event type."""

        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError("limit must be an integer")

        if limit < 1:
            raise ValueError("limit must be positive")

        with self._lock:
            events = list(self._history)

        if event_type is not None:
            events = [
                event for event in events
                if event.event_type == event_type
            ]

        return deepcopy(events[-limit:])

    def clear(self):
        """Clear event history. Existing subscriptions remain active."""

        with self._lock:
            self._history.clear()


# Shared bus for components running inside the same Python process.
event_bus = EventBus()
