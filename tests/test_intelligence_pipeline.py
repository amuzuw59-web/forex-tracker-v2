
from backend.intelligence.event_bus import EventBus
from backend.intelligence.indicator_consensus import (
    register_indicator_consensus,
)
from backend.intelligence.strategy_evaluator import (
    register_strategy_evaluator,
)


def test_full_intelligence_pipeline():
    """Verify indicator updates reach the final research assessment."""

    bus = EventBus()
    consensus_events = []
    strategy_events = []

    bus.subscribe(
        "indicator.consensus",
        lambda event: consensus_events.append(event),
    )

    bus.subscribe(
        "strategy.evaluated",
        lambda event: strategy_events.append(event),
    )

    consensus_subscription = register_indicator_consensus(bus)
    strategy_subscription = register_strategy_evaluator(bus)

    try:
        original_event = bus.publish(
            "indicator.updated",
            {
                "symbol": "EURUSD",
                "timeframe": "5m",
                "candle_id": "test-candle-001",
                "ema20": 1.1050,
                "ema50": 1.1000,
                "rsi14": 60.0,
                "atr14": 0.0012,
            },
        )

        assert len(consensus_events) == 1
        assert len(strategy_events) == 1

        consensus = consensus_events[0]
        assessment = strategy_events[0]

        assert consensus.event_type == "indicator.consensus"
        assert consensus.payload["status"] == "AGREEMENT"
        assert consensus.payload["source_event_id"] == original_event.event_id

        assert assessment.event_type == "strategy.evaluated"
        assert assessment.payload["assessment"] == "FAVORABLE_ALIGNMENT"
        assert assessment.payload["research_only"] is True
        assert assessment.payload["trading_enabled"] is False
        assert assessment.payload["order_submission_enabled"] is False

        assert (
            assessment.payload["source_event_id"]
            == consensus.event_id
        )

    finally:
        bus.unsubscribe(consensus_subscription)
        bus.unsubscribe(strategy_subscription)


def test_invalid_indicator_event_does_not_produce_assessment():
    """Invalid indicator data must not reach the strategy evaluator."""

    bus = EventBus()
    strategy_events = []

    bus.subscribe(
        "strategy.evaluated",
        lambda event: strategy_events.append(event),
    )

    consensus_subscription = register_indicator_consensus(bus)
    strategy_subscription = register_strategy_evaluator(bus)

    try:
        bus.publish(
            "indicator.updated",
            {
                "symbol": "EURUSD",
                "timeframe": "5m",
                "ema20": float("nan"),
                "ema50": 1.1000,
                "rsi14": 60.0,
            },
        )

        assert strategy_events == []

    finally:
        bus.unsubscribe(consensus_subscription)
        bus.unsubscribe(strategy_subscription)
