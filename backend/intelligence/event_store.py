
"""PostgreSQL persistence for read-only intelligence research events."""

import json
from datetime import datetime, timezone

import psycopg
from backend.db_config import get_database_url
from psycopg.types.json import Jsonb


TABLE_NAME = "forex_intelligence_events"

ALLOWED_EVENT_TYPES = {
    "indicator.updated",
    "indicator.consensus",
    "strategy.evaluated",
}


def _database_url():
    return get_database_url()


def initialize_event_store():
    """Create the independent intelligence-event table and index."""
    with psycopg.connect(
        _database_url(),
        connect_timeout=10,
    ) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS forex_intelligence_events (
                event_id TEXT PRIMARY KEY,
                event_type TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                payload JSONB NOT NULL,
                research_only BOOLEAN NOT NULL DEFAULT TRUE
                    CHECK (research_only IS TRUE)
            )
            """
        )

        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS
                forex_intelligence_events_latest_idx
            ON forex_intelligence_events
                (event_type, created_at DESC)
            """
        )


def append_intelligence_event(event):
    """
    Persist one event.

    Returns True when inserted, False when the event ID already exists.
    """
    event_id = getattr(event, "event_id", None)
    event_type = getattr(event, "event_type", None)
    timestamp = getattr(event, "timestamp", None)
    payload = getattr(event, "payload", None)

    if not isinstance(event_id, str) or not event_id.strip():
        raise ValueError("Invalid event ID")

    if event_type not in ALLOWED_EVENT_TYPES:
        raise ValueError("Unsupported intelligence event type")

    if not isinstance(timestamp, datetime):
        raise ValueError("Event timestamp must be a datetime")

    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Event timestamp must be timezone-aware")

    if not isinstance(payload, dict):
        raise ValueError("Event payload must be a dictionary")

    clean_payload = json.loads(json.dumps(payload, default=str))

    with psycopg.connect(
        _database_url(),
        connect_timeout=10,
    ) as conn:
        inserted = conn.execute(
            """
            INSERT INTO forex_intelligence_events (
                event_id,
                event_type,
                created_at,
                payload,
                research_only
            )
            VALUES (%s, %s, %s, %s, TRUE)
            ON CONFLICT (event_id) DO NOTHING
            RETURNING event_id
            """,
            (
                event_id,
                event_type,
                timestamp.astimezone(timezone.utc),
                Jsonb(clean_payload),
            ),
        ).fetchone()

    return inserted is not None


def load_recent_intelligence_events(limit=50, event_type=None):
    """Return recent research events, newest first."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("limit must be an integer")

    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")

    if event_type is not None and event_type not in ALLOWED_EVENT_TYPES:
        raise ValueError("Unsupported intelligence event type")

    with psycopg.connect(
        _database_url(),
        connect_timeout=10,
    ) as conn:
        if event_type is None:
            rows = conn.execute(
                """
                SELECT event_id, event_type, created_at,
                       payload, research_only
                FROM forex_intelligence_events
                ORDER BY created_at DESC, event_id DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT event_id, event_type, created_at,
                       payload, research_only
                FROM forex_intelligence_events
                WHERE event_type = %s
                ORDER BY created_at DESC, event_id DESC
                LIMIT %s
                """,
                (event_type, limit),
            ).fetchall()

    return [
        {
            "event_id": row[0],
            "event_type": row[1],
            "created_at": row[2],
            "payload": row[3],
            "research_only": row[4],
        }
        for row in rows
    ]
