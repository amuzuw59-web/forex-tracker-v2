"""Read-only data helpers for the authenticated Forex dashboard."""

import json
from collections import deque
from pathlib import Path
from backend.db_config import get_database_url, database_is_configured


BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "backend" / "config.json"


def _dashboard_market_config():
    with CONFIG_PATH.open("r", encoding="utf-8") as file:
        config = json.load(file)

    market = config["market"]
    monitor = config["monitor"]

    return (
        str(market["symbol"]),
        str(market["timeframe"]),
        str(monitor["signal_history_file"]),
    )


def _read_jsonl_history(symbol, timeframe, history_file, limit):
    """Read existing JSONL records without creating or modifying files."""
    path = Path(history_file)

    if not path.is_absolute():
        path = BASE_DIR / path

    if not path.is_file():
        return []

    matching = deque(maxlen=limit)

    with path.open("r", encoding="utf-8") as file:
        for line in file:
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue

            if (
                isinstance(record, dict)
                and record.get("symbol") == symbol
                and record.get("timeframe") == timeframe
            ):
                matching.append(record)

    return list(reversed(matching))


def _read_postgres_history(symbol, timeframe, limit):
    """Read PostgreSQL history using a read-only database connection."""
    import psycopg

    database_url = get_database_url()

    with psycopg.connect(
        database_url,
        connect_timeout=5,
        options="-c default_transaction_read_only=on",
    ) as connection:
        rows = connection.execute(
            """
            SELECT record
            FROM forex_signal_history
            WHERE symbol = %s AND timeframe = %s
            ORDER BY logged_at DESC, id DESC
            LIMIT %s
            """,
            (symbol, timeframe, limit),
        ).fetchall()

    return [
        row[0]
        for row in rows
        if isinstance(row[0], dict)
    ]


def load_dashboard_history(limit=20):
    """Return recent history and its source; never writes or initializes storage."""
    limit = max(1, min(int(limit), 100))
    symbol, timeframe, history_file = _dashboard_market_config()

    if database_is_configured():
        records = _read_postgres_history(symbol, timeframe, limit)
        source = "PostgreSQL"
    else:
        records = _read_jsonl_history(
            symbol,
            timeframe,
            history_file,
            limit,
        )
        source = "JSONL"

    return {
        "symbol": symbol,
        "timeframe": timeframe,
        "records": records,
        "source": source,
    }
