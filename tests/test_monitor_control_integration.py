import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from backend import monitor


class TestMonitorControlIntegration(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        monitor.STOP_EVENT = None
        monitor.STOP_LOOP = None

    def make_config(self, history_path):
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
        }

    def database_patches(self, config):
        return [
            patch.object(monitor, "load_config", return_value=config),
            patch.object(monitor, "_database_history_enabled",
                         return_value=True),
            patch("backend.history_store.initialize_history_store"),
            patch("backend.history_store.load_last_processed_candle",
                  return_value=None),
            patch.object(monitor, "initialize_monitor_control"),
            patch.object(monitor, "initialize_event_store"),
            patch.object(
                monitor, "load_recent_intelligence_events",
                return_value=[],
            ),
        ]

    async def test_paused_monitor_does_not_fetch_candles(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "history.jsonl"
            config = self.make_config(history)
            statuses = []

            def update_status(state, last_error=None):
                statuses.append(state)
                if state == "paused":
                    monitor.request_stop()
                return state

            patches = self.database_patches(config)

            with (
                patches[0],
                patches[1],
                patches[2],
                patches[3],
                patches[4],
                patches[5],
                patches[6],
                patch.object(
                    monitor, "get_monitor_control_state",
                    return_value={"desired_state": "paused"},
                ),
                patch.object(
                    monitor, "update_worker_status",
                    side_effect=update_status,
                ),
                patch.object(monitor, "get_candles") as fetch,
            ):
                await asyncio.wait_for(monitor.monitor(), timeout=3)

            self.assertEqual(fetch.call_count, 0)
            self.assertIn("paused", statuses)
            self.assertIn("stopped", statuses)

    async def test_monitor_resumes_after_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "history.jsonl"
            config = self.make_config(history)
            statuses = []
            states = iter([
                {"desired_state": "paused"},
                {"desired_state": "running"},
            ])

            original_wait_for = asyncio.wait_for
            wait_calls = 0

            async def quick_wait_for(awaitable, timeout):
                nonlocal wait_calls
                wait_calls += 1
                if wait_calls == 1:
                    awaitable.close()
                    raise asyncio.TimeoutError
                return await original_wait_for(awaitable, timeout)

            def update_status(state, last_error=None):
                statuses.append(state)
                return state

            def fake_fetch():
                monitor.request_stop()
                return "EURUSD", "5m", pd.DataFrame()

            patches = self.database_patches(config)

            with (
                patches[0],
                patches[1],
                patches[2],
                patches[3],
                patches[4],
                patches[5],
                patches[6],
                patch.object(
                    monitor, "get_monitor_control_state",
                    side_effect=lambda: next(states),
                ),
                patch.object(
                    monitor, "update_worker_status",
                    side_effect=update_status,
                ),
                patch.object(
                    monitor, "get_candles",
                    side_effect=fake_fetch,
                ) as fetch,
                patch.object(monitor.asyncio, "wait_for",
                             side_effect=quick_wait_for),
            ):
                await original_wait_for(monitor.monitor(), timeout=3)

            self.assertEqual(fetch.call_count, 1)
            self.assertIn("paused", statuses)
            self.assertIn("running", statuses)
            self.assertIn("stopped", statuses)

    async def test_control_database_failure_blocks_fetching(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "history.jsonl"
            config = self.make_config(history)
            statuses = []

            def update_status(state, last_error=None):
                statuses.append(state)
                if state == "error":
                    monitor.request_stop()
                return state

            patches = self.database_patches(config)

            with (
                patches[0],
                patches[1],
                patches[2],
                patches[3],
                patches[4],
                patches[5],
                patches[6],
                patch.object(
                    monitor, "get_monitor_control_state",
                    side_effect=RuntimeError("simulated database failure"),
                ),
                patch.object(
                    monitor, "update_worker_status",
                    side_effect=update_status,
                ),
                patch.object(monitor, "get_candles") as fetch,
            ):
                await asyncio.wait_for(monitor.monitor(), timeout=3)

            self.assertEqual(fetch.call_count, 0)
            self.assertIn("error", statuses)
            self.assertIn("stopped", statuses)


if __name__ == "__main__":
    unittest.main()
