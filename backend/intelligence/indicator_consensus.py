"""Research-only indicator consensus engine.

Combines EMA trend and RSI momentum.
Does not execute trades or connect to a broker.
"""

import logging
import math

from backend.intelligence.event_bus import event_bus

logger = logging.getLogger(__name__)


def evaluate_consensus(payload):
    """Evaluate agreement between EMA trend and RSI momentum."""

    if not isinstance(payload, dict):
        raise TypeError("payload must be a dictionary")

    required = ("ema20", "ema50", "rsi14")

    values = {}

    for field in required:
        try:
            value = float(payload[field])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"Invalid indicator: {field}") from None

        if not math.isfinite(value):
            raise ValueError(f"Non-finite indicator: {field}")

        values[field] = value

    ema20 = values["ema20"]
    ema50 = values["ema50"]
    rsi14 = values["rsi14"]

    if not 0 <= rsi14 <= 100:
        raise ValueError("RSI must be between 0 and 100")

    if ema20 > ema50:
        trend = "BULLISH"
    elif ema20 < ema50:
        trend = "BEARISH"
    else:
        trend = "NEUTRAL"

    if 50 <= rsi14 <= 70:
        momentum = "BULLISH"
    elif 30 <= rsi14 < 50:
        momentum = "BEARISH"
    else:
        momentum = "NEUTRAL"

    if trend == momentum and trend != "NEUTRAL":
        direction = trend
        agreement = True
        status = "AGREEMENT"
    elif trend == "NEUTRAL" and momentum == "NEUTRAL":
        direction = "NEUTRAL"
        agreement = False
        status = "NEUTRAL"
    else:
        direction = "MIXED"
        agreement = False
        status = "DISAGREEMENT"

    return {
        "symbol": payload.get("symbol", "UNKNOWN"),
        "timeframe": payload.get("timeframe", "UNKNOWN"),
        "trend": trend,
        "momentum": momentum,
        "direction": direction,
        "agreement": agreement,
        "status": status,
        "ema20": ema20,
        "ema50": ema50,
        "rsi14": rsi14,
        "research_only": True,
        "trading_enabled": False,
    }


def handle_indicator_event(event):
    """Process an indicator event and publish its consensus."""

    try:
        result = evaluate_consensus(event.payload)

        result["source_event_id"] = event.event_id

        event_bus.publish("indicator.consensus", result)

        logger.info(
            "Indicator consensus: symbol=%s timeframe=%s status=%s",
            result["symbol"],
            result["timeframe"],
            result["status"],
        )

        return result

    except Exception:
        logger.exception("Indicator consensus processing failed")
        return None


def register_indicator_consensus(bus=None):
    """Register the consensus handler on an event bus."""

    selected_bus = bus or event_bus

    return selected_bus.subscribe(
        "indicator.updated",
        lambda event: _handle_with_bus(selected_bus, event),
    )


def _handle_with_bus(bus, event):
    """Process an event using the same bus that received it."""

    try:
        result = evaluate_consensus(event.payload)
        result["source_event_id"] = event.event_id

        bus.publish("indicator.consensus", result)

        logger.info(
            "Indicator consensus: symbol=%s timeframe=%s status=%s",
            result["symbol"],
            result["timeframe"],
            result["status"],
        )

        return result

    except Exception:
        logger.exception("Indicator consensus processing failed")
        return None
