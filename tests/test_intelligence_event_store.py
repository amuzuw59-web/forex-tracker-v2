
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from backend.intelligence.event_bus import Event
from backend.intelligence import event_store


class FakeCursor:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, row=None, rows=None):
        self.row = row
        self.rows = rows or []
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query, params=None):
        self.statements.append((query, params))
        if "RETURNING event_id" in query:
            return FakeCursor(row=self.row)
        if "SELECT event_id" in query:
            return FakeCursor(rows=self.rows)
        return FakeCursor()


def make_event(
    event_id="event-001",
    event_type="indicator.updated",
    payload=None,
):
    return Event(
        event_id=event_id,
        event_type=event_type,
        timestamp=datetime.now(timezone.utc),
        payload=payload or {"symbol": "EURUSD"},
    )


def test_initialize_creates_event_table_and_index(monkeypatch):
    fake = FakeConnection()

    monkeypatch.setattr(
        event_store.psycopg,
        "connect",
        lambda *args, **kwargs: fake,
    )

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")

    event_store.initialize_event_store()

    sql = " ".join(
        statement[0] for statement in fake.statements
    )

    assert "forex_intelligence_events" in sql
    assert "PRIMARY KEY" in sql
    assert "research_only" in sql
    assert "CHECK (research_only IS TRUE)" in sql


def test_append_event_returns_true_when_inserted(monkeypatch):
    fake = FakeConnection(row=("event-001",))

    monkeypatch.setattr(
        event_store.psycopg,
        "connect",
        lambda *args, **kwargs: fake,
    )

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")

    assert event_store.append_intelligence_event(make_event()) is True


def test_append_event_returns_false_for_duplicate(monkeypatch):
    fake = FakeConnection(row=None)

    monkeypatch.setattr(
        event_store.psycopg,
        "connect",
        lambda *args, **kwargs: fake,
    )

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")

    assert event_store.append_intelligence_event(make_event()) is False


@pytest.mark.parametrize(
    "event",
    [
        make_event(event_id=""),
        make_event(event_type="unknown.event"),
        Event(
            "event-002",
            "indicator.updated",
            datetime.now(),
            {},
        ),
        Event(
            "event-003",
            "indicator.updated",
            datetime.now(timezone.utc),
            "invalid",
        ),
    ],
)
def test_invalid_events_are_rejected(event):
    with pytest.raises(ValueError):
        event_store.append_intelligence_event(event)


def test_missing_database_url_is_rejected(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(RuntimeError):
        event_store.initialize_event_store()


@pytest.mark.parametrize("limit", [0, -1, 501, True, 1.5])
def test_invalid_event_query_limit_is_rejected(limit):
    with pytest.raises((ValueError, TypeError)):
        event_store.load_recent_intelligence_events(limit=limit)


def test_unsupported_event_filter_is_rejected():
    with pytest.raises(ValueError):
        event_store.load_recent_intelligence_events(
            event_type="unknown.event"
        )


def test_load_recent_events_returns_records(monkeypatch):
    now = datetime.now(timezone.utc)
    rows = [
        (
            "event-001",
            "strategy.evaluated",
            now,
            {"assessment": "FAVORABLE_ALIGNMENT"},
            True,
        )
    ]

    fake = FakeConnection(rows=rows)

    monkeypatch.setattr(
        event_store.psycopg,
        "connect",
        lambda *args, **kwargs: fake,
    )

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")

    result = event_store.load_recent_intelligence_events(limit=10)

    assert len(result) == 1
    assert result[0]["event_id"] == "event-001"
    assert result[0]["research_only"] is True
    assert result[0]["payload"]["assessment"] == "FAVORABLE_ALIGNMENT"
