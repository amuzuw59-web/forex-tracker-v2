from unittest.mock import patch

from backend import monitor


def sample_result():
    return {
        "ema20": 2655.2,
        "ema50": 2649.8,
        "rsi14": 58.4,
        "atr14": 3.2,
        "signal": "BUY",
    }


def test_saved_indicator_result_publishes_event():
    with patch.object(monitor.event_bus, "publish") as publish:
        success = monitor._publish_indicator_event(
            "EURUSD",
            "5m",
            "2026-12-13T10:00:00+00:00",
            "EURUSD:5m:2026-12-13T10:00:00+00:00",
            sample_result(),
        )

    assert success is True
    publish.assert_called_once()

    event_type, payload = publish.call_args.args

    assert event_type == "indicator.updated"
    assert payload["symbol"] == "EURUSD"
    assert payload["timeframe"] == "5m"
    assert payload["ema20"] == 2655.2
    assert payload["ema50"] == 2649.8
    assert payload["rsi14"] == 58.4
    assert payload["atr14"] == 3.2
    assert payload["signal"] == "BUY"


def test_event_publication_failure_does_not_crash_monitor():
    with patch.object(
        monitor.event_bus,
        "publish",
        side_effect=RuntimeError("Simulated event failure"),
    ):
        success = monitor._publish_indicator_event(
            "EURUSD",
            "5m",
            "2026-12-13T10:00:00+00:00",
            "EURUSD:5m:test",
            sample_result(),
        )

    assert success is False
