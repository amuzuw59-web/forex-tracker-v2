import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

from backend import dashboard_data


class TestDashboardData(unittest.TestCase):

    def test_jsonl_history_filters_symbol_and_timeframe(self):
        records = [
            {"symbol": "EURUSD", "timeframe": "5m", "signal": "BUY"},
            {"symbol": "XAUUSD", "timeframe": "5m", "signal": "SELL"},
            {"symbol": "EURUSD", "timeframe": "1h", "signal": "HOLD"},
            {"symbol": "EURUSD", "timeframe": "5m", "signal": "HOLD"},
        ]

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.jsonl"
            original = "".join(json.dumps(item) + "\n" for item in records)
            path.write_text(original, encoding="utf-8")

            result = dashboard_data._read_jsonl_history(
                "EURUSD", "5m", path, 20
            )

            self.assertEqual(
                [item["signal"] for item in result],
                ["HOLD", "BUY"],
            )
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_jsonl_history_ignores_malformed_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.jsonl"
            path.write_text(
                '{"symbol":"EURUSD","timeframe":"5m","signal":"BUY"}\n'
                'not valid json\n',
                encoding="utf-8",
            )

            result = dashboard_data._read_jsonl_history(
                "EURUSD", "5m", path, 20
            )

            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["signal"], "BUY")

    def test_missing_jsonl_file_returns_empty_without_creating_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.jsonl"

            result = dashboard_data._read_jsonl_history(
                "EURUSD", "5m", path, 20
            )

            self.assertEqual(result, [])
            self.assertFalse(path.exists())

    def test_jsonl_history_respects_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.jsonl"
            records = [
                {
                    "symbol": "EURUSD",
                    "timeframe": "5m",
                    "signal": signal,
                }
                for signal in ("BUY", "SELL", "HOLD")
            ]
            path.write_text(
                "".join(json.dumps(item) + "\n" for item in records),
                encoding="utf-8",
            )

            result = dashboard_data._read_jsonl_history(
                "EURUSD", "5m", path, 2
            )

            self.assertEqual(
                [item["signal"] for item in result],
                ["HOLD", "SELL"],
            )

    def test_postgres_reader_uses_read_only_connection_and_select(self):
        fake_connection = MagicMock()
        fake_connection.__enter__.return_value = fake_connection
        fake_connection.execute.return_value.fetchall.return_value = [
            ({"symbol": "EURUSD", "timeframe": "5m", "signal": "BUY"},)
        ]
        fake_psycopg = MagicMock()
        fake_psycopg.connect.return_value = fake_connection

        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test"}):
            with patch.dict("sys.modules", {"psycopg": fake_psycopg}):
                result = dashboard_data._read_postgres_history(
                    "EURUSD", "5m", 20
                )

        self.assertEqual(result[0]["signal"], "BUY")
        fake_psycopg.connect.assert_called_once()
        kwargs = fake_psycopg.connect.call_args.kwargs
        self.assertEqual(kwargs["connect_timeout"], 5)
        self.assertIn("default_transaction_read_only=on", kwargs["options"])

        sql = fake_connection.execute.call_args.args[0]
        self.assertIn("SELECT", sql.upper())
        self.assertNotIn("INSERT", sql.upper())
        self.assertNotIn("DELETE", sql.upper())
        self.assertNotIn("CREATE", sql.upper())

    def test_dashboard_history_uses_postgres_when_database_url_exists(self):
        expected = {
            "symbol": "EURUSD",
            "timeframe": "5m",
            "records": [],
            "source": "PostgreSQL",
        }

        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test"}):
            with patch.object(
                dashboard_data,
                "_dashboard_market_config",
                return_value=("EURUSD", "5m", "data/signal_history.jsonl"),
            ):
                with patch.object(
                    dashboard_data,
                    "_read_postgres_history",
                    return_value=[],
                ) as reader:
                    result = dashboard_data.load_dashboard_history()

        self.assertEqual(result, expected)
        reader.assert_called_once_with("EURUSD", "5m", 20)

    def test_dashboard_history_uses_jsonl_without_database_url(self):
        expected = {
            "symbol": "EURUSD",
            "timeframe": "5m",
            "records": [],
            "source": "JSONL",
        }

        with patch.dict(os.environ, {"DATABASE_URL": ""}):
            with patch.object(
                dashboard_data,
                "_dashboard_market_config",
                return_value=("EURUSD", "5m", "data/signal_history.jsonl"),
            ):
                with patch.object(
                    dashboard_data,
                    "_read_jsonl_history",
                    return_value=[],
                ) as reader:
                    result = dashboard_data.load_dashboard_history()

        self.assertEqual(result, expected)
        reader.assert_called_once()

    def test_history_limit_is_bounded(self):
        with patch.dict(os.environ, {"DATABASE_URL": ""}):
            with patch.object(
                dashboard_data,
                "_dashboard_market_config",
                return_value=("EURUSD", "5m", "history.jsonl"),
            ):
                with patch.object(
                    dashboard_data,
                    "_read_jsonl_history",
                    return_value=[],
                ) as reader:
                    dashboard_data.load_dashboard_history(limit=10000)

        self.assertEqual(reader.call_args.args[-1], 100)


if __name__ == "__main__":
    unittest.main()
