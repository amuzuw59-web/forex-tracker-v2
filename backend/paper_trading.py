"""Database-backed paper trading only. Never submits broker orders."""

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from backend.db_config import get_database_url
from psycopg.rows import dict_row

from backend.backtester import evaluate_trade_exit


BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "backend" / "config.json"


def _database_url():
    return get_database_url()


def _load_config():
    with CONFIG_PATH.open("r", encoding="utf-8") as file:
        return json.load(file)


def _positive_number(value, field):
    if isinstance(value, bool):
        raise ValueError(f"Invalid {field}.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {field}.") from exc
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"Invalid {field}.")
    return number


def _validate_signal(payload):
    if not isinstance(payload, dict):
        raise ValueError("A valid server-generated signal is required.")

    signal = payload.get("signal")
    if not isinstance(signal, dict):
        raise ValueError("Signal data is unavailable.")

    side = signal.get("signal")
    if side not in ("BUY", "SELL"):
        raise ValueError("Only BUY or SELL signals can be simulated.")

    symbol = payload.get("symbol")
    timeframe = payload.get("timeframe")
    candle_time = payload.get("latest_candle")

    if not all(isinstance(value, str) and value.strip()
               for value in (symbol, timeframe, candle_time)):
        raise ValueError("Signal identity or candle time is missing.")

    try:
        parsed = datetime.fromisoformat(candle_time.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("Signal candle time is invalid.") from exc

    if parsed.tzinfo is None:
        raise ValueError("Signal candle time must include a timezone.")

    parsed = parsed.astimezone(timezone.utc)
    age_minutes = (datetime.now(timezone.utc) - parsed).total_seconds() / 60

    limits = _load_config().get("data", {}).get(
        "max_candle_age_minutes", {}
    )
    max_age = limits.get(timeframe)

    if max_age is None or age_minutes < 0 or age_minutes > float(max_age):
        raise ValueError("Signal is stale or its freshness limit is missing.")

    entry = _positive_number(signal.get("close"), "entry price")
    stop = _positive_number(signal.get("stop_loss"), "stop loss")
    target = _positive_number(signal.get("take_profit"), "take profit")

    if side == "BUY" and not stop < entry < target:
        raise ValueError("BUY signal price levels are inconsistent.")
    if side == "SELL" and not target < entry < stop:
        raise ValueError("SELL signal price levels are inconsistent.")

    return {
        "symbol": symbol.strip(),
        "timeframe": timeframe.strip(),
        "side": side,
        "entry_price": entry,
        "stop_loss": stop,
        "take_profit": target,
        "entry_candle_time": parsed,
        "entry_candle_id": f"{symbol}:{timeframe}:{parsed.isoformat()}",
    }


def initialize_paper_store():
    """Create paper-trade storage in the existing PostgreSQL database."""
    with psycopg.connect(_database_url()) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS forex_paper_trades (
                id BIGSERIAL PRIMARY KEY,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
                entry_price DOUBLE PRECISION NOT NULL,
                stop_loss DOUBLE PRECISION NOT NULL,
                take_profit DOUBLE PRECISION NOT NULL,
                entry_candle_id TEXT NOT NULL,
                entry_candle_time TIMESTAMPTZ NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'closed')),
                exit_price DOUBLE PRECISION,
                exit_reason TEXT,
                exit_candle_id TEXT,
                opened_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                closed_at TIMESTAMPTZ,
                last_evaluated_candle_id TEXT,
                UNIQUE (symbol, timeframe, entry_candle_id)
            )
        """)
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS
            forex_paper_one_open_position
            ON forex_paper_trades (symbol, timeframe)
            WHERE status = 'open'
        """)


def start_paper_trade(payload):
    """Start one virtual position from a trusted server-side signal."""
    trade = _validate_signal(payload)

    with psycopg.connect(_database_url()) as conn:
        row = conn.execute("""
            INSERT INTO forex_paper_trades (
                symbol, timeframe, side, entry_price,
                stop_loss, take_profit, entry_candle_id,
                entry_candle_time
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id, symbol, timeframe, side, entry_price,
                      stop_loss, take_profit, status, opened_at
        """, (
            trade["symbol"], trade["timeframe"], trade["side"],
            trade["entry_price"], trade["stop_loss"],
            trade["take_profit"], trade["entry_candle_id"],
            trade["entry_candle_time"],
        )).fetchone()

    return row


def try_start_paper_trade(payload):
    """Create a virtual position; safely skip duplicate or occupied slots."""
    trade = _validate_signal(payload)

    with psycopg.connect(_database_url()) as conn:
        row = conn.execute("""
            INSERT INTO forex_paper_trades (
                symbol, timeframe, side, entry_price,
                stop_loss, take_profit, entry_candle_id,
                entry_candle_time
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            RETURNING id, symbol, timeframe, side, entry_price,
                      stop_loss, take_profit, status, opened_at
        """, (
            trade["symbol"], trade["timeframe"], trade["side"],
            trade["entry_price"], trade["stop_loss"],
            trade["take_profit"], trade["entry_candle_id"],
            trade["entry_candle_time"],
        )).fetchone()

    return row

def list_paper_trades(limit=30):
    """Return recent virtual positions for dashboard display."""
    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        return conn.execute("""
            SELECT id, symbol, timeframe, side, entry_price,
                   stop_loss, take_profit, status, exit_price,
                   exit_reason, opened_at, closed_at
            FROM forex_paper_trades
            ORDER BY id DESC
            LIMIT %s
        """, (max(1, min(int(limit), 100)),)).fetchall()


def load_latest_signal_for_paper():
    """Load and validate the latest saved signal from PostgreSQL."""
    config = _load_config()
    market = config.get("market", {})
    symbol = market.get("symbol")
    timeframe = market.get("timeframe")

    if not symbol or not timeframe:
        raise ValueError("Market symbol or timeframe is not configured.")

    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        row = conn.execute("""
            SELECT record
            FROM forex_signal_history
            WHERE symbol = %s AND timeframe = %s
            ORDER BY logged_at DESC
            LIMIT 1
        """, (symbol, timeframe)).fetchone()

    if not row or not isinstance(row.get("record"), dict):
        raise ValueError("No saved market signal is available.")

    record = row["record"]
    details = record.get("details")

    if not isinstance(details, dict):
        raise ValueError("Saved signal details are unavailable.")

    payload = {
        "symbol": record.get("symbol"),
        "timeframe": record.get("timeframe"),
        "latest_candle": record.get("candle_time"),
        "signal": details,
    }

    _validate_signal(payload)
    return payload


def update_open_paper_trades(symbol, timeframe, candles):
    """Evaluate open virtual positions using already-fetched closed candles."""
    if candles is None or candles.empty:
        return 0

    candle = candles.iloc[-1]
    candle_time = candle["datetime"]

    if candle_time.tzinfo is None:
        raise ValueError("Candle timestamp must include a timezone.")

    candle_time = candle_time.to_pydatetime().astimezone(timezone.utc)
    candle_id = f"{symbol}:{timeframe}:{candle_time.isoformat()}"

    updated = 0

    with psycopg.connect(_database_url(), row_factory=dict_row) as conn:
        positions = conn.execute("""
            SELECT *
            FROM forex_paper_trades
            WHERE symbol = %s AND timeframe = %s AND status = 'open'
            FOR UPDATE
        """, (symbol, timeframe)).fetchall()

        for position in positions:
            if candle_time <= position["entry_candle_time"]:
                continue

            if position["last_evaluated_candle_id"] == candle_id:
                continue

            exit_price, exit_reason = evaluate_trade_exit(
                position["side"],
                float(candle["open"]),
                float(candle["high"]),
                float(candle["low"]),
                position["stop_loss"],
                position["take_profit"],
            )

            if exit_price is None:
                conn.execute("""
                    UPDATE forex_paper_trades
                    SET last_evaluated_candle_id = %s
                    WHERE id = %s AND status = 'open'
                """, (candle_id, position["id"]))
            else:
                conn.execute("""
                    UPDATE forex_paper_trades
                    SET status = 'closed',
                        exit_price = %s,
                        exit_reason = %s,
                        exit_candle_id = %s,
                        closed_at = NOW(),
                        last_evaluated_candle_id = %s
                    WHERE id = %s AND status = 'open'
                """, (
                    float(exit_price), exit_reason, candle_id,
                    candle_id, position["id"],
                ))

            updated += 1

    return updated
