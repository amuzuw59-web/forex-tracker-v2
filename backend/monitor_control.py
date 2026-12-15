"""PostgreSQL-backed controls for the read-only Forex monitor."""


import psycopg
from backend.db_config import get_database_url


TABLE_NAME = "forex_monitor_control"

DESIRED_STATES = {"running", "paused"}
ACTUAL_STATES = {"starting", "running", "paused", "error", "stopped"}


def _database_url():
    return get_database_url()


def initialize_monitor_control():
    """Create the shared monitor-control table and initial state."""
    with psycopg.connect(_database_url(), connect_timeout=10) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS forex_monitor_control (
                singleton SMALLINT PRIMARY KEY CHECK (singleton = 1),
                desired_state TEXT NOT NULL
                    CHECK (desired_state IN ('running', 'paused')),
                actual_state TEXT NOT NULL
                    CHECK (actual_state IN (
                        'starting', 'running', 'paused', 'error', 'stopped'
                    )),
                heartbeat_at TIMESTAMPTZ,
                last_error TEXT,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )

        # Preserve existing monitor startup behavior.
        conn.execute(
            """
            INSERT INTO forex_monitor_control
                (singleton, desired_state, actual_state)
            VALUES (1, 'running', 'starting')
            ON CONFLICT (singleton) DO NOTHING
            """
        )


def get_monitor_control_state():
    """Read the shared desired and acknowledged monitor states."""
    with psycopg.connect(_database_url(), connect_timeout=10) as conn:
        row = conn.execute(
            """
            SELECT desired_state, actual_state, heartbeat_at,
                   last_error, updated_at
            FROM forex_monitor_control
            WHERE singleton = 1
            """
        ).fetchone()

    if row is None:
        raise RuntimeError("Monitor control state is not initialized")

    return {
        "desired_state": row[0],
        "actual_state": row[1],
        "heartbeat_at": row[2],
        "last_error": row[3],
        "updated_at": row[4],
    }


def set_desired_monitor_state(state):
    """Request a pause or resume; this does not execute broker orders."""
    if state not in DESIRED_STATES:
        raise ValueError("State must be 'running' or 'paused'")

    with psycopg.connect(_database_url(), connect_timeout=10) as conn:
        row = conn.execute(
            """
            UPDATE forex_monitor_control
            SET desired_state = %s, updated_at = NOW()
            WHERE singleton = 1
            RETURNING desired_state
            """,
            (state,),
        ).fetchone()

    if row is None:
        raise RuntimeError("Monitor control state is not initialized")

    return row[0]


def update_worker_status(state, last_error=None):
    """Record the worker's acknowledged state and heartbeat."""
    if state not in ACTUAL_STATES:
        raise ValueError("Invalid worker status")

    with psycopg.connect(_database_url(), connect_timeout=10) as conn:
        row = conn.execute(
            """
            UPDATE forex_monitor_control
            SET actual_state = %s,
                heartbeat_at = NOW(),
                last_error = %s,
                updated_at = NOW()
            WHERE singleton = 1
            RETURNING actual_state
            """,
            (state, last_error),
        ).fetchone()

    if row is None:
        raise RuntimeError("Monitor control state is not initialized")

    return row[0]
