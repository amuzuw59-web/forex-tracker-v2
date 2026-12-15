"""Research-only strategy evaluation.

Evaluates indicator consensus events and records explainable assessments.
Never connects to a broker or submits orders.
"""

import logging

from backend.intelligence.event_bus import event_bus

logger = logging.getLogger(__name__)


def evaluate_strategy(payload):
    """Evaluate a consensus event without executing a trade."""

    if not isinstance(payload, dict):
        raise TypeError("payload must be a dictionary")

    status = payload.get("status")

    if status == "AGREEMENT":
        assessment = "FAVORABLE_ALIGNMENT"
        explanation = (
            "EMA trend and RSI momentum agree. "
            "This is an aligned research observation, not a trade instruction."
        )
    elif status == "DISAGREEMENT":
        assessment = "CONFLICTING_EVIDENCE"
        explanation = (
            "EMA trend and RSI momentum disagree. "
            "The indicators provide conflicting research evidence."
        )
    elif status == "NEUTRAL":
        assessment = "NO_CLEAR_ALIGNMENT"
        explanation = (
            "The indicators do not establish a clear directional consensus."
        )
    else:
        raise ValueError("Unsupported consensus status")

    return {
        "symbol": payload.get("symbol", "UNKNOWN"),
        "timeframe": payload.get("timeframe", "UNKNOWN"),
        "consensus_status": status,
        "assessment": assessment,
        "explanation": explanation,
        "source_event_id": payload.get("source_event_id"),
        "research_only": True,
        "trading_enabled": False,
        "order_submission_enabled": False,
    }


def register_strategy_evaluator(bus=None):
    """Subscribe the strategy evaluator to consensus events."""

    selected_bus = bus or event_bus

    return selected_bus.subscribe(
        "indicator.consensus",
        lambda event: _handle_with_bus(selected_bus, event),
    )


def _handle_with_bus(bus, event):
    """Evaluate consensus and publish a research assessment."""

    try:
        result = evaluate_strategy(event.payload)
        result["source_event_id"] = event.event_id

        bus.publish("strategy.evaluated", result)

        logger.info(
            "Strategy research assessment: symbol=%s assessment=%s",
            result["symbol"],
            result["assessment"],
        )

        return result

    except Exception:
        logger.exception("Strategy evaluation failed")
        return None
