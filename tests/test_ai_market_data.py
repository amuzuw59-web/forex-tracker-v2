import asyncio
import os
import unittest
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from backend.ai.market_data import (
    fetch_symbol_timeframe,
    normalize_candles,
    save_dataset,
    validate_candle,
)


class TestMarketDataValidation(unittest.TestCase):

    def setUp(self):
        self.now = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)

    def candle(self, timestamp, **overrides):
        result = {
            "time": timestamp.isoformat(),
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.5,
        }
        result.update(overrides)
        return result

    def test_forming_candle_is_excluded(self):
        candles = [
            self.candle(self.now - timedelta(minutes=10)),
            self.candle(self.now - timedelta(minutes=2)),
        ]

        result = normalize_candles(candles, "5m", self.now)

        self.assertEqual(len(result), 1)
        self.assertEqual(
            result.iloc[0]["datetime"],
            self.now - timedelta(minutes=10),
        )

    def test_duplicate_timestamps_are_removed(self):
        timestamp = self.now - timedelta(minutes=10)
        candles = [
            self.candle(timestamp, close=100.2),
            self.candle(timestamp, close=100.7),
        ]

        result = normalize_candles(candles, "5m", self.now)

        self.assertEqual(len(result), 1)
        self.assertEqual(result.iloc[0]["close"], 100.7)

    def test_invalid_ohlc_is_rejected(self):
        candle = self.candle(
            self.now - timedelta(minutes=10),
            high=99.0,
            close=100.5,
        )

        with self.assertRaisesRegex(ValueError, "high"):
            validate_candle(candle)

    def test_zero_price_is_rejected(self):
        candle = self.candle(
            self.now - timedelta(minutes=10),
            open=0,
        )

        with self.assertRaises(ValueError):
            validate_candle(candle)

    def test_future_timestamp_is_rejected(self):
        candle = self.candle(self.now + timedelta(minutes=5))

        with self.assertRaisesRegex(ValueError, "Future"):
            normalize_candles([candle], "5m", self.now)


class TestHistoricalPagination(unittest.IsolatedAsyncioTestCase):

    async def test_fetches_multiple_pages(self):
        now = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)

        def make_candle(timestamp):
            return {
                "time": timestamp.isoformat(),
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.5,
            }

        first_page = [
            make_candle(now - timedelta(minutes=5 * (i + 1)))
            for i in range(1000)
        ]

        second_page = [
            make_candle(now - timedelta(minutes=5005)),
            make_candle(now - timedelta(minutes=5010)),
        ]

        account = unittest.mock.MagicMock()
        account.get_historical_candles = AsyncMock(
            side_effect=[first_page, second_page]
        )

        result = await fetch_symbol_timeframe(
            account,
            "EURUSD",
            "5m",
            candle_count=1001,
            min_candles=60,
            now=now,
        )

        self.assertEqual(len(result), 1001)
        self.assertEqual(account.get_historical_candles.await_count, 2)

        first_call = account.get_historical_candles.await_args_list[0]
        second_call = account.get_historical_candles.await_args_list[1]

        self.assertEqual(first_call.args, ("EURUSD", "5m"))
        self.assertEqual(first_call.kwargs["limit"], 1000)
        self.assertIsNotNone(second_call.kwargs["start_time"])

        timestamps = result["datetime"].tolist()
        self.assertEqual(timestamps, sorted(timestamps))
        self.assertEqual(len(set(timestamps)), len(timestamps))

    async def test_insufficient_closed_candles_are_rejected(self):
        now = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)

        account = unittest.mock.MagicMock()
        account.get_historical_candles = AsyncMock(return_value=[])

        with self.assertRaisesRegex(RuntimeError, "Insufficient"):
            await fetch_symbol_timeframe(
                account,
                "EURUSD",
                "5m",
                candle_count=100,
                min_candles=60,
                now=now,
            )


class TestDatasetSaving(unittest.TestCase):
    def setUp(self):
        import pandas as pd
        self.data = pd.DataFrame([{
            "datetime": datetime(2026, 1, 10, 11, 55, tzinfo=timezone.utc),
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5,
        }])

    def test_new_dataset_is_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = save_dataset("EURUSD", "5m", self.data, directory)
            self.assertTrue(path.is_file())
            self.assertIn("EURUSD", path.read_text(encoding="utf-8"))

    def test_existing_dataset_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "EURUSD_5m.csv"
            original = "preserve this original file\\n"
            path.write_text(original, encoding="utf-8")

            with self.assertRaisesRegex(FileExistsError, "refusing to overwrite"):
                save_dataset("EURUSD", "5m", self.data, directory)

            self.assertEqual(path.read_text(encoding="utf-8"), original)
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_write_failure_does_not_delete_existing_destination(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "EURUSD_5m.csv"
            original = "preserve this file\\n"
            destination.write_text(original, encoding="utf-8")

            # Force a non-FileExistsError before destination creation.
            with patch.object(
                type(self.data),
                "to_csv",
                side_effect=OSError("simulated export failure"),
            ):
                with self.assertRaisesRegex(OSError, "simulated export failure"):
                    save_dataset("EURUSD", "5m", self.data, directory)

            self.assertEqual(destination.read_text(encoding="utf-8"), original)



class TestStagedCollection(unittest.IsolatedAsyncioTestCase):
    async def test_metaapi_initialization_failure_preserves_manifest(self):
        from unittest.mock import patch
        import json
        import os
        from backend.ai import market_data

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(
                os.environ,
                {
                    "METAAPI_TOKEN": "test-token",
                    "METAAPI_ACCOUNT_ID": "test-account",
                },
            ):
                with patch(
                    "backend.metaapi_session.MetaApi",
                    side_effect=RuntimeError("simulated SDK initialization failure"),
                ):
                    with self.assertRaisesRegex(
                        RuntimeError,
                        "simulated SDK initialization failure",
                    ):
                        await market_data.collect_all(
                            candle_count=60,
                            output_dir=directory,
                        )

            root = Path(directory)
            self.assertEqual(list(root.glob("run-*")), [])

            partial_runs = list(root.glob(".*.partial"))
            self.assertEqual(len(partial_runs), 1)

            manifest_path = partial_runs[0] / "manifest.json"
            self.assertTrue(manifest_path.is_file())

            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "incomplete")
            self.assertEqual(manifest["completed_datasets"], 0)
            self.assertEqual(manifest["expected_datasets"], 20)

    async def test_invalid_credentials_preserve_incomplete_manifest(self):
        from unittest.mock import patch
        import json
        from backend.ai import market_data

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(
                os.environ,
                {
                    "METAAPI_TOKEN": "   ",
                    "METAAPI_ACCOUNT_ID": "   ",
                },
            ):
                with patch(
                    "backend.metaapi_session.MetaApi"
                ) as metaapi_class:
                    with self.assertRaisesRegex(
                        ValueError,
                        "non-empty MetaApi token",
                    ):
                        await market_data.collect_all(
                            candle_count=60,
                            output_dir=directory,
                        )
                    metaapi_class.assert_not_called()

            root = Path(directory)
            self.assertEqual(list(root.glob("run-*")), [])

            partial_runs = list(root.glob(".*.partial"))
            self.assertEqual(len(partial_runs), 1)

            manifest_path = partial_runs[0] / "manifest.json"
            self.assertTrue(manifest_path.is_file())

            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "incomplete")
            self.assertEqual(manifest["error_type"], "ValueError")
            self.assertEqual(manifest["completed_datasets"], 0)
            self.assertEqual(manifest["expected_datasets"], 20)


    def make_environment(self):
        import os
        from unittest.mock import MagicMock, patch

        connection = MagicMock()
        connection.connect = AsyncMock()
        connection.wait_synchronized = AsyncMock()
        connection.close = AsyncMock()

        account = MagicMock()
        account.get_rpc_connection.return_value = connection

        account_api = MagicMock()
        account_api.get_account = AsyncMock(return_value=account)

        api = MagicMock()
        api.metatrader_account_api = account_api
        api.close = MagicMock()

        return connection, api, patch.dict(
            os.environ,
            {
                "METAAPI_TOKEN": "test-token",
                "METAAPI_ACCOUNT_ID": "test-account",
            },
        )

    def make_dataframe(self):
        import pandas as pd

        start = datetime(2026, 1, 10, 0, 0, tzinfo=timezone.utc)
        rows = []

        for index in range(60):
            rows.append({
                "datetime": start + timedelta(minutes=5 * index),
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.5,
            })

        return pd.DataFrame(rows)

    async def test_complete_collection_is_published(self):
        from unittest.mock import patch
        import json
        from backend.ai import market_data

        connection, api, environment = self.make_environment()

        with tempfile.TemporaryDirectory() as directory:
            with environment:
                with patch(
                    "backend.metaapi_session.MetaApi", return_value=api
                ):
                    with patch.object(
                        market_data,
                        "fetch_symbol_timeframe",
                        new=AsyncMock(return_value=self.make_dataframe()),
                    ) as fetch:
                        results = await market_data.collect_all(
                            candle_count=60,
                            output_dir=directory,
                        )

            self.assertEqual(len(results), 20)
            self.assertEqual(fetch.await_count, 20)
            connection.connect.assert_awaited_once()
            connection.wait_synchronized.assert_awaited_once_with(
                timeout_in_seconds=15
            )
            connection.close.assert_awaited_once()
            api.close.assert_called_once()

            root = Path(directory)
            final_runs = list(root.glob("run-*"))
            partial_runs = list(root.glob(".*.partial"))

            self.assertEqual(len(final_runs), 1)
            self.assertEqual(partial_runs, [])

            run_dir = final_runs[0]
            manifest = json.loads(
                (run_dir / "manifest.json").read_text(encoding="utf-8")
            )

            self.assertEqual(manifest["status"], "complete")
            self.assertEqual(manifest["expected_datasets"], 20)
            self.assertEqual(manifest["completed_datasets"], 20)
            self.assertEqual(len(manifest["datasets"]), 20)
            self.assertEqual(len(list(run_dir.glob("*.csv"))), 20)

    async def test_failure_preserves_incomplete_staging_run(self):
        from unittest.mock import patch
        import json
        from backend.ai import market_data

        connection, api, environment = self.make_environment()
        call_count = 0

        async def fetch_with_failure(*args, **kwargs):
            nonlocal call_count
            call_count += 1

            if call_count == 4:
                raise RuntimeError("Simulated collection interruption")

            return self.make_dataframe()

        with tempfile.TemporaryDirectory() as directory:
            with environment:
                with patch(
                    "backend.metaapi_session.MetaApi", return_value=api
                ):
                    with patch.object(
                        market_data,
                        "fetch_symbol_timeframe",
                        new=AsyncMock(side_effect=fetch_with_failure),
                    ):
                        with self.assertRaisesRegex(
                            RuntimeError,
                            "Simulated collection interruption",
                        ):
                            await market_data.collect_all(
                                candle_count=60,
                                output_dir=directory,
                            )

            connection.close.assert_awaited_once()
            api.close.assert_called_once()

            root = Path(directory)
            self.assertEqual(list(root.glob("run-*")), [])

            partial_runs = list(root.glob(".*.partial"))
            self.assertEqual(len(partial_runs), 1)

            partial_dir = partial_runs[0]
            manifest_path = partial_dir / "manifest.json"
            self.assertTrue(manifest_path.is_file())

            manifest = json.loads(
                manifest_path.read_text(encoding="utf-8")
            )

            self.assertEqual(manifest["status"], "incomplete")
            self.assertEqual(manifest["expected_datasets"], 20)
            self.assertEqual(manifest["completed_datasets"], 3)
            self.assertEqual(len(list(partial_dir.glob("*.csv"))), 3)

    async def test_cleanup_failure_preserves_published_collection(self):
        from unittest.mock import MagicMock, patch
        from backend.ai import market_data

        connection, api, environment = self.make_environment()
        connection.close = AsyncMock(
            side_effect=RuntimeError("connection cleanup failed")
        )
        api.close = MagicMock(
            side_effect=RuntimeError("api cleanup failed")
        )

        with tempfile.TemporaryDirectory() as directory:
            with environment:
                with patch(
                    "backend.metaapi_session.MetaApi", return_value=api
                ):
                    with patch.object(
                        market_data,
                        "fetch_symbol_timeframe",
                        new=AsyncMock(return_value=self.make_dataframe()),
                    ):
                        results = await market_data.collect_all(
                            candle_count=60,
                            output_dir=directory,
                        )

            self.assertEqual(len(results), 20)
            connection.close.assert_awaited_once()
            api.close.assert_called_once()
            self.assertEqual(len(list(Path(directory).glob("run-*"))), 1)

    async def test_cleanup_failure_preserves_collection_error(self):
        from unittest.mock import MagicMock, patch
        import json
        from backend.ai import market_data

        connection, api, environment = self.make_environment()
        connection.close = AsyncMock(
            side_effect=RuntimeError("connection cleanup failed")
        )
        api.close = MagicMock(
            side_effect=RuntimeError("api cleanup failed")
        )

        async def fail_fetch(*args, **kwargs):
            raise RuntimeError("Simulated fetch failure")

        with tempfile.TemporaryDirectory() as directory:
            with environment:
                with patch(
                    "backend.metaapi_session.MetaApi", return_value=api
                ):
                    with patch.object(
                        market_data,
                        "fetch_symbol_timeframe",
                        new=AsyncMock(side_effect=fail_fetch),
                    ):
                        with self.assertRaisesRegex(
                            RuntimeError, "Simulated fetch failure"
                        ):
                            await market_data.collect_all(
                                candle_count=60,
                                output_dir=directory,
                            )

            connection.close.assert_awaited_once()
            api.close.assert_called_once()
            partial_runs = list(Path(directory).glob(".*.partial"))
            self.assertEqual(len(partial_runs), 1)
            manifest = json.loads(
                (partial_runs[0] / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["status"], "incomplete")

    async def test_connection_timeout_cleans_up_session(self):
        from unittest.mock import patch
        import json
        from backend.ai import market_data

        connection, api, environment = self.make_environment()
        connection.connect = AsyncMock(
            side_effect=TimeoutError("simulated connect timeout")
        )

        with tempfile.TemporaryDirectory() as directory:
            with environment:
                with patch(
                    "backend.metaapi_session.MetaApi", return_value=api
                ):
                    with self.assertRaisesRegex(
                        TimeoutError, "simulated connect timeout"
                    ):
                        await market_data.collect_all(
                            candle_count=60,
                            output_dir=directory,
                        )

            connection.close.assert_awaited_once()
            api.close.assert_called_once()
            partial_runs = list(Path(directory).glob(".*.partial"))
            self.assertEqual(len(partial_runs), 1)
            manifest = json.loads(
                (partial_runs[0] / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(manifest["status"], "incomplete")

    async def test_cancellation_cleans_up_session(self):
        from unittest.mock import patch
        from backend.ai import market_data

        connection, api, environment = self.make_environment()
        started = asyncio.Event()

        async def blocked_fetch(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        with tempfile.TemporaryDirectory() as directory:
            with environment:
                with patch(
                    "backend.metaapi_session.MetaApi", return_value=api
                ):
                    with patch.object(
                        market_data,
                        "fetch_symbol_timeframe",
                        new=AsyncMock(side_effect=blocked_fetch),
                    ):
                        task = asyncio.create_task(
                            market_data.collect_all(
                                candle_count=60,
                                output_dir=directory,
                            )
                        )
                        await asyncio.wait_for(started.wait(), timeout=2)
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task

            connection.close.assert_awaited_once()
            api.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
