import pytest

from backend.intelligence.event_bus import EventBus


def test_publish_notifies_matching_subscriber():
    bus = EventBus()
    received = []

    bus.subscribe("indicator.updated", received.append)

    event = bus.publish(
        "indicator.updated",
        {"indicator": "RSI14", "value": 55.0},
    )

    assert len(received) == 1
    assert received[0].event_id == event.event_id
    assert received[0].payload["value"] == 55.0


def test_wildcard_subscriber_receives_all_events():
    bus = EventBus()
    received = []

    bus.subscribe("*", received.append)

    bus.publish("indicator.updated", {})
    bus.publish("strategy.evaluated", {})

    assert len(received) == 2


def test_unsubscribe_stops_notifications():
    bus = EventBus()
    received = []

    subscription_id = bus.subscribe(
        "indicator.updated",
        received.append,
    )

    assert bus.unsubscribe(subscription_id) is True
    assert bus.unsubscribe(subscription_id) is False

    bus.publish("indicator.updated", {})

    assert received == []


def test_event_history_is_bounded():
    bus = EventBus(history_limit=2)

    bus.publish("test.one", {})
    bus.publish("test.two", {})
    bus.publish("test.three", {})

    history = bus.history(limit=10)

    assert len(history) == 2
    assert history[-1].event_type == "test.three"


def test_history_can_filter_event_type():
    bus = EventBus()

    bus.publish("indicator.updated", {})
    bus.publish("strategy.evaluated", {})
    bus.publish("indicator.updated", {})

    history = bus.history(event_type="indicator.updated")

    assert len(history) == 2


def test_invalid_payload_is_rejected():
    bus = EventBus()

    with pytest.raises(TypeError):
        bus.publish("indicator.updated", "invalid")


def test_invalid_event_type_is_rejected():
    bus = EventBus()

    with pytest.raises(ValueError):
        bus.publish("", {})


def test_invalid_subscriber_is_rejected():
    bus = EventBus()

    with pytest.raises(TypeError):
        bus.subscribe("indicator.updated", "not callable")


def test_subscriber_failure_does_not_stop_other_subscribers():
    bus = EventBus()
    received = []

    def failing_subscriber(event):
        raise RuntimeError("Test failure")

    bus.subscribe("indicator.updated", failing_subscriber)
    bus.subscribe("indicator.updated", received.append)

    bus.publish("indicator.updated", {})

    assert len(received) == 1


def test_payload_is_copied():
    bus = EventBus()
    original = {"indicator": {"value": 50}}

    event = bus.publish("indicator.updated", original)

    original["indicator"]["value"] = 90

    assert event.payload["indicator"]["value"] == 50


def test_clear_removes_history_but_preserves_subscribers():
    bus = EventBus()
    received = []

    bus.subscribe("indicator.updated", received.append)
    bus.publish("indicator.updated", {})

    bus.clear()
    bus.publish("indicator.updated", {})

    assert len(bus.history()) == 1
    assert len(received) == 2


def test_subscriber_cannot_mutate_history_or_other_subscribers():
    bus = EventBus()
    received = []

    def mutating_subscriber(event):
        event.payload["value"] = 999

    bus.subscribe("test.isolation", mutating_subscriber)
    bus.subscribe("test.isolation", received.append)

    published = bus.publish("test.isolation", {"value": 10})

    assert received[0].payload["value"] == 10
    assert published.payload["value"] == 10
    assert bus.history()[0].payload["value"] == 10
