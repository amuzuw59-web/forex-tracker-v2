from unittest.mock import patch

from backend import monitor
from backend.intelligence.event_bus import Event


def make_event(event_type="indicator.updated"):
    from datetime import datetime, timezone

    return Event(
        event_id="test-event-001",
        event_type=event_type,
        timestamp=datetime.now(timezone.utc),
        payload={"symbol": "EURUSD"},
    )


def test_persistence_handler_saves_supported_event():
    event = make_event()

    with patch.object(
        monitor,
        "append_intelligence_event",
        return_value=True,
    ) as save:
        monitor._persist_intelligence_event(event)

    save.assert_called_once_with(event)


def test_persistence_handler_handles_duplicate_event():
    event = make_event()

    with patch.object(
        monitor,
        "append_intelligence_event",
        return_value=False,
    ) as save:
        monitor._persist_intelligence_event(event)

    save.assert_called_once_with(event)


def test_persistence_handler_ignores_unsupported_event():
    event = make_event("unsupported.event")

    with patch.object(
        monitor,
        "append_intelligence_event",
    ) as save:
        monitor._persist_intelligence_event(event)

    save.assert_not_called()


def test_persistence_failure_does_not_escape_handler():
    event = make_event()

    with patch.object(
        monitor,
        "append_intelligence_event",
        side_effect=RuntimeError("Simulated database failure"),
    ):
        monitor._persist_intelligence_event(event)


def test_restore_intelligence_history_orders_and_filters_events():
    from datetime import datetime, timedelta, timezone

    from backend.intelligence.event_bus import event_bus

    now = datetime.now(timezone.utc)
    rows = [
        {
            "event_id": "newer",
            "event_type": "indicator.updated",
            "created_at": now,
            "payload": {"value": 60},
            "research_only": True,
        },
        {
            "event_id": "older",
            "event_type": "indicator.updated",
            "created_at": now - timedelta(minutes=1),
            "payload": {"value": 50},
            "research_only": True,
        },
        {
            "event_id": "not-research",
            "event_type": "indicator.updated",
            "created_at": now - timedelta(minutes=2),
            "payload": {"value": 40},
            "research_only": False,
        },
    ]

    event_bus.clear()
    try:
        restored = monitor._restore_intelligence_history(rows)

        assert restored == 2
        history = event_bus.history(limit=10)
        assert [event.event_id for event in history] == [
            "older",
            "newer",
        ]
    finally:
        event_bus.clear()


def test_restore_intelligence_history_does_not_notify_subscribers():
    from datetime import datetime, timezone

    from backend.intelligence.event_bus import event_bus

    received = []
    subscription_id = event_bus.subscribe("*", received.append)

    row = {
        "event_id": "saved-event",
        "event_type": "indicator.updated",
        "created_at": datetime.now(timezone.utc),
        "payload": {"value": 55},
        "research_only": True,
    }

    event_bus.clear()
    try:
        assert monitor._restore_intelligence_history([row]) == 1
        assert received == []
    finally:
        event_bus.unsubscribe(subscription_id)
        event_bus.clear()
