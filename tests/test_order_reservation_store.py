from datetime import datetime, timezone
from unittest.mock import Mock, patch

import pytest

from backend.order_reservation_store import reserve_order_signal


@patch("backend.order_reservation_store.psycopg.connect")
def test_first_signal_is_reserved(mock_connect, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    connection = Mock()
    connection.__enter__ = Mock(return_value=connection)
    connection.__exit__ = Mock(return_value=False)
    cursor = Mock()
    cursor.fetchone.return_value = ("2026-12-14T10:00:00+00:00",)
    connection.execute.return_value = cursor
    mock_connect.return_value = connection

    result = reserve_order_signal(
        " eurusd ",
        " 5M ",
        "2026-12-14T10:00:00+00:00",
    )

    assert result is True
    mock_connect.assert_called_once()
    insert_call = connection.execute.call_args_list[1]
    assert insert_call.args[1][0] == "EURUSD"
    assert insert_call.args[1][1] == "5m"


@patch("backend.order_reservation_store.psycopg.connect")
def test_duplicate_signal_is_not_reserved_again(mock_connect, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://test")
    connection = Mock()
    connection.__enter__ = Mock(return_value=connection)
    connection.__exit__ = Mock(return_value=False)
    cursor = Mock()
    cursor.fetchone.return_value = None
    connection.execute.return_value = cursor
    mock_connect.return_value = connection

    result = reserve_order_signal(
        "EURUSD",
        "5m",
        "2026-12-14T10:00:00+00:00",
    )

    assert result is False


def test_missing_database_url_fails_closed(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        reserve_order_signal(
            "EURUSD",
            "5m",
            "2026-12-14T10:00:00+00:00",
        )
