from datetime import datetime, timedelta, timezone

import pytest

from backend import paper_trading as paper


def valid_payload(side="BUY"):
    now = datetime.now(timezone.utc)
    if side == "BUY":
        prices = {"close": 1.1000, "stop_loss": 1.0900, "take_profit": 1.1200}
    else:
        prices = {"close": 1.1000, "stop_loss": 1.1200, "take_profit": 1.0800}

    return {
        "symbol": "EURUSD",
        "timeframe": "5m",
        "latest_candle": now.isoformat(),
        "signal": {"signal": side, **prices},
    }


@pytest.fixture(autouse=True)
def mock_config(monkeypatch):
    monkeypatch.setattr(
        paper,
        "_load_config",
        lambda: {"data": {"max_candle_age_minutes": {"5m": 20}}},
    )


def test_valid_buy_signal_is_accepted():
    result = paper._validate_signal(valid_payload("BUY"))

    assert result["side"] == "BUY"
    assert result["entry_price"] == 1.1000
    assert result["stop_loss"] < result["entry_price"]
    assert result["take_profit"] > result["entry_price"]


def test_valid_sell_signal_is_accepted():
    result = paper._validate_signal(valid_payload("SELL"))

    assert result["side"] == "SELL"
    assert result["take_profit"] < result["entry_price"]
    assert result["stop_loss"] > result["entry_price"]


@pytest.mark.parametrize("side", ["HOLD", "WAIT", "", None])
def test_non_trade_signal_is_rejected(side):
    payload = valid_payload()
    payload["signal"]["signal"] = side

    with pytest.raises(ValueError):
        paper._validate_signal(payload)


def test_stale_signal_is_rejected():
    payload = valid_payload()
    old_time = datetime.now(timezone.utc) - timedelta(minutes=30)
    payload["latest_candle"] = old_time.isoformat()

    with pytest.raises(ValueError, match="stale"):
        paper._validate_signal(payload)


def test_future_signal_is_rejected():
    payload = valid_payload()
    future_time = datetime.now(timezone.utc) + timedelta(minutes=2)
    payload["latest_candle"] = future_time.isoformat()

    with pytest.raises(ValueError, match="stale"):
        paper._validate_signal(payload)


def test_timezone_naive_signal_is_rejected():
    payload = valid_payload()
    payload["latest_candle"] = datetime.now().isoformat()

    with pytest.raises(ValueError, match="timezone"):
        paper._validate_signal(payload)


@pytest.mark.parametrize(
    "field,value",
    [
        ("close", 0),
        ("close", -1),
        ("close", float("inf")),
        ("stop_loss", True),
        ("take_profit", None),
    ],
)
def test_invalid_price_values_are_rejected(field, value):
    payload = valid_payload()
    payload["signal"][field] = value

    with pytest.raises(ValueError):
        paper._validate_signal(payload)


def test_inconsistent_buy_levels_are_rejected():
    payload = valid_payload("BUY")
    payload["signal"]["stop_loss"] = 1.1100

    with pytest.raises(ValueError, match="inconsistent"):
        paper._validate_signal(payload)


def test_inconsistent_sell_levels_are_rejected():
    payload = valid_payload("SELL")
    payload["signal"]["take_profit"] = 1.1100

    with pytest.raises(ValueError, match="inconsistent"):
        paper._validate_signal(payload)


def test_invalid_signal_does_not_open_database_connection(monkeypatch):
    def unexpected_connection(*args, **kwargs):
        pytest.fail("Database must not be accessed for an invalid signal.")

    monkeypatch.setattr(paper.psycopg, "connect", unexpected_connection)

    payload = valid_payload()
    payload["signal"]["signal"] = "HOLD"

    with pytest.raises(ValueError):
        paper.start_paper_trade(payload)


def test_paper_store_creates_one_open_position_constraint(monkeypatch):
    statements = []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=None):
            statements.append(" ".join(query.split()).lower())

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(
        paper.psycopg,
        "connect",
        lambda *args, **kwargs: FakeConnection(),
    )

    paper.initialize_paper_store()

    index_sql = next(
        sql for sql in statements
        if "forex_paper_one_open_position" in sql
    )
    assert "create unique index" in index_sql
    assert "where status = 'open'" in index_sql


def test_database_failure_is_propagated_without_broker_execution(monkeypatch):
    def failed_connection(*args, **kwargs):
        raise RuntimeError("Database unavailable")

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(paper.psycopg, "connect", failed_connection)

    with pytest.raises(RuntimeError, match="Database unavailable"):
        paper.start_paper_trade(valid_payload())


def test_missing_database_url_is_rejected(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        paper.start_paper_trade(valid_payload())


def run_exit_evaluation(monkeypatch, side, candle, last_evaluated=None):
    import pandas as pd

    entry_time = datetime.now(timezone.utc) - timedelta(minutes=10)
    candle_time = datetime.now(timezone.utc)

    position = {
        "id": 7,
        "side": side,
        "entry_candle_time": entry_time,
        "last_evaluated_candle_id": last_evaluated,
        "stop_loss": 1.09 if side == "BUY" else 1.12,
        "take_profit": 1.12 if side == "BUY" else 1.08,
    }

    updates = []

    class FakeResult:
        def fetchall(self):
            return [position]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=None):
            sql = " ".join(query.split()).lower()
            if sql.startswith("select"):
                return FakeResult()
            updates.append((sql, params))
            return FakeResult()

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(
        paper.psycopg,
        "connect",
        lambda *args, **kwargs: FakeConnection(),
    )

    frame = pd.DataFrame([{
        "datetime": pd.Timestamp(candle_time),
        **candle,
    }])

    count = paper.update_open_paper_trades("EURUSD", "5m", frame)
    return count, updates


@pytest.mark.parametrize(
    "side,candle,expected_price",
    [
        (
            "BUY",
            {"open": 1.10, "high": 1.115, "low": 1.085},
            1.09,
        ),
        (
            "BUY",
            {"open": 1.10, "high": 1.125, "low": 1.095},
            1.12,
        ),
        (
            "SELL",
            {"open": 1.10, "high": 1.125, "low": 1.095},
            1.12,
        ),
        (
            "SELL",
            {"open": 1.10, "high": 1.105, "low": 1.075},
            1.08,
        ),
    ],
)
def test_virtual_position_closes_at_stop_or_target(
    monkeypatch, side, candle, expected_price
):
    count, updates = run_exit_evaluation(monkeypatch, side, candle)

    assert count == 1
    close_updates = [
        item for item in updates
        if "status = 'closed'" in item[0]
    ]
    assert len(close_updates) == 1
    params = close_updates[0][1]
    assert params[0] == pytest.approx(expected_price)
    assert params[1] in ("stop_loss", "take_profit")


def test_virtual_position_remains_open_when_no_exit_level_is_hit(monkeypatch):
    candle = {"open": 1.10, "high": 1.11, "low": 1.095}

    count, updates = run_exit_evaluation(monkeypatch, "BUY", candle)

    assert count == 1
    assert len(updates) == 1
    assert "last_evaluated_candle_id" in updates[0][0]
    assert "status = 'closed'" not in updates[0][0]


def test_entry_candle_is_not_used_to_close_position(monkeypatch):
    import pandas as pd

    entry_time = datetime.now(timezone.utc)

    class FakeResult:
        def fetchall(self):
            return [{
                "id": 7,
                "side": "BUY",
                "entry_candle_time": entry_time,
                "last_evaluated_candle_id": None,
                "stop_loss": 1.09,
                "take_profit": 1.12,
            }]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params=None):
            return FakeResult()

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(
        paper.psycopg,
        "connect",
        lambda *args, **kwargs: FakeConnection(),
    )

    frame = pd.DataFrame([{
        "datetime": pd.Timestamp(entry_time),
        "open": 1.10,
        "high": 1.13,
        "low": 1.08,
    }])

    assert paper.update_open_paper_trades("EURUSD", "5m", frame) == 0


def test_empty_candles_do_not_access_database(monkeypatch):
    import pandas as pd

    def unexpected_connection(*args, **kwargs):
        pytest.fail("Empty candles should not access the database.")

    monkeypatch.setattr(paper.psycopg, "connect", unexpected_connection)

    assert paper.update_open_paper_trades(
        "EURUSD", "5m", pd.DataFrame()
    ) == 0


def test_try_start_paper_trade_returns_created_position(monkeypatch):
    from unittest.mock import MagicMock

    expected = (1, "EURUSD", "5m", "BUY", 1.1, 1.09, 1.12, "open", None)

    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.return_value = expected

    monkeypatch.setattr(
        paper,
        "_database_url",
        lambda: "postgresql://test",
    )
    monkeypatch.setattr(
        paper.psycopg,
        "connect",
        lambda *args, **kwargs: connection,
    )

    result = paper.try_start_paper_trade(valid_payload("BUY"))

    assert result == expected

    sql = connection.execute.call_args.args[0]
    assert "ON CONFLICT DO NOTHING" in sql.upper()


def test_try_start_paper_trade_skips_conflict(monkeypatch):
    from unittest.mock import MagicMock

    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.return_value = None

    monkeypatch.setattr(
        paper,
        "_database_url",
        lambda: "postgresql://test",
    )
    monkeypatch.setattr(
        paper.psycopg,
        "connect",
        lambda *args, **kwargs: connection,
    )

    result = paper.try_start_paper_trade(valid_payload("BUY"))

    assert result is None

    sql = connection.execute.call_args.args[0]
    assert "ON CONFLICT DO NOTHING" in sql.upper()
