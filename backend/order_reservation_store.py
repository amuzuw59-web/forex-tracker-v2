"""Permanent PostgreSQL reservations for broker order submissions."""


import psycopg
from backend.db_config import get_database_url

from backend.signal_identity import make_candle_id


def _database_url():
    return get_database_url()


def reserve_order_signal(symbol, timeframe, candle_time):
    """Atomically reserve a signal identity; never release automatically."""

    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("A valid symbol is required.")

    if not isinstance(timeframe, str) or not timeframe.strip():
        raise ValueError("A valid timeframe is required.")

    normalized_symbol = symbol.strip().upper()
    normalized_timeframe = timeframe.strip().lower()
    candle_id = make_candle_id(candle_time)

    with psycopg.connect(
        _database_url(),
        connect_timeout=10,
    ) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS forex_order_reservations (
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                candle_id TEXT NOT NULL,
                reserved_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (symbol, timeframe, candle_id)
            )
        """)

        row = conn.execute("""
            INSERT INTO forex_order_reservations (
                symbol, timeframe, candle_id
            )
            VALUES (%s, %s, %s)
            ON CONFLICT (symbol, timeframe, candle_id) DO NOTHING
            RETURNING candle_id
        """, (
            normalized_symbol,
            normalized_timeframe,
            candle_id,
        )).fetchone()

        return row is not None
