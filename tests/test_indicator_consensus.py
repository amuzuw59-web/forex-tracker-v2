import pytest

from backend.intelligence.indicator_consensus import (
    evaluate_consensus,
    register_indicator_consensus,
)
from backend.intelligence.event_bus import EventBus


def sample_payload(**overrides):
    payload = {
        "symbol": "EURUSD",
        "timeframe": "5m",
        "ema20": 1.1050,
        "ema50": 1.1000,
        "rsi14": 60,
    }
    payload.update(overrides)
    return payload


def test_bullish_consensus():
    result = evaluate_consensus(sample_payload())

    assert result["trend"] == "BULLISH"
    assert result["momentum"] == "BULLISH"
    assert result["direction"] == "BULLISH"
    assert result["agreement"] is True
    assert result["status"] == "AGREEMENT"
    assert result["trading_enabled"] is False


def test_bearish_consensus():
    result = evaluate_consensus(
        sample_payload(ema20=1.0950, ema50=1.1000, rsi14=40)
    )

    assert result["direction"] == "BEARISH"
    assert result["agreement"] is True


def test_conflicting_indicators():
    result = evaluate_consensus(
        sample_payload(ema20=1.1050, ema50=1.1000, rsi14=40)
    )

    assert result["direction"] == "MIXED"
    assert result["status"] == "DISAGREEMENT"
    assert result["agreement"] is False


def test_neutral_indicators():
    result = evaluate_consensus(
        sample_payload(ema20=1.1000, ema50=1.1000, rsi14=75)
    )

    assert result["direction"] == "NEUTRAL"
    assert result["status"] == "NEUTRAL"


@pytest.mark.parametrize("rsi", [-1, 101, float("nan"), float("inf")])
def test_invalid_rsi_is_rejected(rsi):
    with pytest.raises(ValueError):
        evaluate_consensus(sample_payload(rsi14=rsi))


def test_missing_indicator_is_rejected():
    payload = sample_payload()
    del payload["ema20"]

    with pytest.raises(ValueError):
        evaluate_consensus(payload)


def test_event_bus_integration():
    bus = EventBus()
    received = []

    bus.subscribe(
        "indicator.consensus",
        lambda event: received.append(event.payload),
    )

    subscription_id = register_indicator_consensus(bus)

    bus.publish("indicator.updated", sample_payload())

    assert len(received) == 1
    assert received[0]["direction"] == "BULLISH"
    assert received[0]["research_only"] is True

    assert bus.unsubscribe(subscription_id) is True
