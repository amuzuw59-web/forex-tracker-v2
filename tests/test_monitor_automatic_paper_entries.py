import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from backend import monitor


class TestAutomaticPaperEntries(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        monitor.STOP_EVENT = None
        monitor.STOP_LOOP = None

    def make_config(self, history_path, enabled):
        return {
            "market": {
                "symbol": "EURUSD",
                "timeframe": "5m",
            },
            "monitor": {
                "poll_seconds": 30,
                "max_history_entries": 10,
                "signal_history_file": str(history_path),
            },
            "paper_trading": {
                "automatic_entries": enabled,
            },
        }

    async def run_monitor_once(self, enabled, inserted):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "history.jsonl"
            config = self.make_config(history, enabled)

            fetch_started = asyncio.Event()
            entry_calls = []

            def fake_fetch():
                candles = pd.DataFrame({
                    "datetime": [
                        pd.Timestamp("2026-12-24T10:00:00Z")
                    ]
                })
                return "EURUSD", "5m", candles

            def fake_entry(payload):
                entry_calls.append(payload)
                monitor.request_stop()
                return (1,)

            def fake_persist(record, max_entries):
                fetch_started.set()
                monitor.request_stop()
                return inserted

            monitor.STOP_EVENT = None
            monitor.STOP_LOOP = None

            with (
                patch.object(
                    monitor, "load_config", return_value=config
                ),
                patch.object(
                    monitor, "_database_history_enabled",
                    return_value=True,
                ),
                patch.object(
                    monitor, "database_is_configured",
                    return_value=True,
                ),
                patch.object(
                    monitor, "initialize_monitor_control"
                ),
                patch.object(
                    monitor, "update_worker_status"
                ),
                patch.object(
                    monitor, "get_monitor_control_state",
                    return_value={"desired_state": "running"},
                ),
                patch.object(
                    monitor, "initialize_event_store"
                ),
                patch.object(
                    monitor, "load_recent_intelligence_events",
                    return_value=[],
                ),
                patch(
                    "backend.history_store.initialize_history_store"
                ),
                patch(
                    "backend.history_store.load_last_processed_candle",
                    return_value=None,
                ),
                patch(
                    "backend.history_store.append_database_record",
                    side_effect=fake_persist,
                ),
                patch(
                    "backend.paper_trading.initialize_paper_store"
                ),
                patch(
                    "backend.paper_trading.update_open_paper_trades",
                    return_value=0,
                ),
                patch.object(
                    monitor, "get_candles",
                    side_effect=fake_fetch,
                ),
                patch.object(
                    monitor, "analyze_candles",
                    return_value={
                        "signal": "BUY",
                        "close": 1.1000,
                        "stop_loss": 1.0900,
                        "take_profit": 1.1200,
                    },
                ),
                patch.object(
                    monitor, "_publish_indicator_event"
                ),
                patch(
                    "backend.paper_trading.try_start_paper_trade",
                    side_effect=fake_entry,
                ) as entry,
            ):
                await asyncio.wait_for(
                    monitor.monitor(),
                    timeout=4,
                )

            return entry_calls, entry.call_count

    async def test_new_saved_signal_attempts_virtual_entry(self):
        calls, count = await self.run_monitor_once(
            enabled=True,
            inserted=True,
        )

        self.assertEqual(count, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["symbol"], "EURUSD")
        self.assertEqual(calls[0]["timeframe"], "5m")
        self.assertEqual(calls[0]["signal"]["signal"], "BUY")

    async def test_duplicate_database_signal_does_not_attempt_entry(self):
        calls, count = await self.run_monitor_once(
            enabled=True,
            inserted=False,
        )

        self.assertEqual(count, 0)
        self.assertEqual(calls, [])

    async def test_disabled_automatic_entries_do_not_attempt_entry(self):
        calls, count = await self.run_monitor_once(
            enabled=False,
            inserted=True,
        )

        self.assertEqual(count, 0)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
