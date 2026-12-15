import pytest
from datetime import datetime, timezone

from backend import monitor_control


class FakeConnection:
    def __init__(self, row=None):
        self.row = row
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        self.calls.append((query, params))
        return self

    def fetchone(self):
        return self.row


def test_database_url_required(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        monitor_control._database_url()


def test_initialize_creates_table_and_initial_state(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    connection = FakeConnection()
    monkeypatch.setattr(
        monitor_control.psycopg, "connect",
        lambda *args, **kwargs: connection
    )

    monitor_control.initialize_monitor_control()

    assert len(connection.calls) == 2
    assert "CREATE TABLE IF NOT EXISTS" in connection.calls[0][0]
    assert "ON CONFLICT (singleton) DO NOTHING" in connection.calls[1][0]
    assert "'running', 'starting'" in connection.calls[1][0]


def test_get_monitor_control_state(monkeypatch):
    now = datetime.now(timezone.utc)
    row = ("paused", "paused", now, None, now)
    connection = FakeConnection(row)

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(
        monitor_control.psycopg, "connect",
        lambda *args, **kwargs: connection
    )

    result = monitor_control.get_monitor_control_state()

    assert result["desired_state"] == "paused"
    assert result["actual_state"] == "paused"
    assert result["heartbeat_at"] == now
    assert result["last_error"] is None


def test_set_desired_state_accepts_pause(monkeypatch):
    connection = FakeConnection(("paused",))

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(
        monitor_control.psycopg, "connect",
        lambda *args, **kwargs: connection
    )

    result = monitor_control.set_desired_monitor_state("paused")

    assert result == "paused"
    assert connection.calls[0][1] == ("paused",)
    assert "UPDATE forex_monitor_control" in connection.calls[0][0]


def test_invalid_desired_state_is_rejected():
    with pytest.raises(ValueError):
        monitor_control.set_desired_monitor_state("trading")


def test_invalid_worker_status_is_rejected():
    with pytest.raises(ValueError):
        monitor_control.update_worker_status("trading")


def test_worker_status_updates_heartbeat(monkeypatch):
    connection = FakeConnection(("running",))

    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(
        monitor_control.psycopg, "connect",
        lambda *args, **kwargs: connection
    )

    result = monitor_control.update_worker_status("running")

    assert result == "running"
    assert "heartbeat_at = NOW()" in connection.calls[0][0]
    assert connection.calls[0][1] == ("running", None)
