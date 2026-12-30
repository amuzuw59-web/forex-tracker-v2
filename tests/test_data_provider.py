import asyncio
import os
import unittest
from unittest.mock import patch, MagicMock, AsyncMock

from backend import data_provider


class TestDataProvider(unittest.IsolatedAsyncioTestCase):

    async def test_missing_credentials_fails_safely(self):
        with patch.dict(os.environ, {
            "METAAPI_TOKEN": "",
            "METAAPI_ACCOUNT_ID": "",
        }), patch.object(data_provider, "MetaApiSession") as mock_session:
            with self.assertRaisesRegex(
                RuntimeError, "credentials are missing"
            ):
                await data_provider.fetch_candles()

            mock_session.assert_not_called()

    async def test_empty_candle_response_is_rejected(self):
        api = MagicMock()
        account = MagicMock()
        connection = MagicMock()

        api.metatrader_account_api.get_account = AsyncMock(
            return_value=account
        )
        account.get_rpc_connection.return_value = connection
        connection.connect = AsyncMock()
        connection.wait_synchronized = AsyncMock()
        connection.close = AsyncMock()
        account.get_historical_candles = AsyncMock(return_value=[])

        async def complete_awaitable(awaitable, timeout):
            return await awaitable

        with patch.dict(os.environ, {
            "METAAPI_TOKEN": "test-token",
            "METAAPI_ACCOUNT_ID": "test-account",
        }), patch(
            "backend.metaapi_session.MetaApi", return_value=api
        ), patch.object(
            data_provider,
            "load_market_config",
            return_value=(
                {
                    "symbol": "XAUUSD",
                    "timeframe": "5m",
                    "candle_count": 100,
                },
                {},
            ),
        ), patch.object(
            data_provider.asyncio,
            "wait_for",
            new=complete_awaitable,
        ):
            with self.assertRaisesRegex(RuntimeError, "no candles"):
                await data_provider.fetch_candles()

        connection.close.assert_awaited_once()
        api.close.assert_called_once()


    async def test_sync_timeout_still_closes_rpc_connection(self):
        api = MagicMock()
        account = MagicMock()
        connection = MagicMock()

        api.metatrader_account_api.get_account = AsyncMock(
            return_value=account
        )
        account.get_rpc_connection.return_value = connection
        connection.connect = AsyncMock()
        connection.wait_synchronized = AsyncMock(
            side_effect=TimeoutError("simulated synchronization timeout")
        )
        connection.close = AsyncMock()

        async def complete_awaitable(awaitable, timeout):
            return await awaitable

        with patch.dict("os.environ", {
            "METAAPI_TOKEN": "test-token",
            "METAAPI_ACCOUNT_ID": "test-account",
        }), patch(
            "backend.metaapi_session.MetaApi", return_value=api
        ), patch.object(
            data_provider,
            "load_market_config",
            return_value=({"symbol": "XAUUSD", "timeframe": "5m",
                           "candle_count": 100}, {}),
        ), patch.object(
            data_provider.asyncio, "wait_for",
            new=complete_awaitable,
        ):
            with self.assertRaisesRegex(
                TimeoutError, "simulated synchronization timeout"
            ):
                await data_provider.fetch_candles()

        connection.close.assert_awaited_once()
        api.close.assert_called_once()
        account.get_historical_candles.assert_not_called()


    async def _run_timestamp_validation_test(self, timestamp):
        import pandas as pd
        from datetime import datetime, timedelta, timezone

        api = MagicMock()
        account = MagicMock()
        connection = MagicMock()
        api.metatrader_account_api.get_account = AsyncMock(
            return_value=account
        )
        account.get_rpc_connection.return_value = connection
        connection.connect = AsyncMock()
        connection.wait_synchronized = AsyncMock()
        connection.close = AsyncMock()

        now = datetime.now(timezone.utc)
        # Shift the entire candle series so that the latest closed candle
        # has the exact timestamp under test. The final candle is treated
        # as the potentially forming candle and removed by the provider.
        normal_latest_closed = now - timedelta(minutes=5)
        time_shift = timestamp - normal_latest_closed

        candles = []
        for i in range(100):
            candle_time = (
                now - timedelta(minutes=5 * (99 - i)) + time_shift
            )
            candles.append({
                "time": candle_time.isoformat(),
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
            })
        account.get_historical_candles = AsyncMock(return_value=candles)

        async def complete_awaitable(awaitable, timeout):
            return await awaitable

        with patch.dict("os.environ", {
            "METAAPI_TOKEN": "test-token",
            "METAAPI_ACCOUNT_ID": "test-account",
        }), patch(
            "backend.metaapi_session.MetaApi", return_value=api
        ), patch.object(
            data_provider, "load_market_config",
            return_value=(
                {"symbol": "XAUUSD", "timeframe": "5m",
                 "candle_count": 100},
                {"max_candle_age_minutes": {"5m": 20}},
            ),
        ), patch.object(
            data_provider.asyncio, "wait_for",
            new=complete_awaitable,
        ):
            with self.assertRaisesRegex(RuntimeError, "stale"):
                await data_provider.fetch_candles()

        connection.close.assert_awaited_once()
        api.close.assert_called_once()

    async def test_stale_closed_candle_is_rejected(self):
        from datetime import datetime, timedelta, timezone
        old_time = datetime.now(timezone.utc) - timedelta(hours=3)
        await self._run_timestamp_validation_test(old_time)

    async def test_future_dated_closed_candle_is_rejected(self):
        from datetime import datetime, timedelta, timezone
        future_time = datetime.now(timezone.utc) + timedelta(minutes=10)
        await self._run_timestamp_validation_test(future_time)

    def _valid_candles(self, count=100):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        latest_open = now - timedelta(minutes=10)
        return [
            {
                "time": (
                    latest_open - timedelta(minutes=5 * (count - 1 - i))
                ).isoformat(),
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
            }
            for i in range(count)
        ]

    def _make_api(self, candles):
        api = MagicMock()
        account = MagicMock()
        connection = MagicMock()
        api.metatrader_account_api.get_account = AsyncMock(
            return_value=account
        )
        account.get_rpc_connection.return_value = connection
        connection.connect = AsyncMock()
        connection.wait_synchronized = AsyncMock()
        connection.close = AsyncMock()
        account.get_historical_candles = AsyncMock(return_value=candles)
        return api, connection

    async def test_cleanup_failure_preserves_successful_result(self):
        api, connection = self._make_api(self._valid_candles())
        connection.close = AsyncMock(
            side_effect=RuntimeError("connection cleanup failed")
        )
        api.close = MagicMock(side_effect=RuntimeError("api cleanup failed"))

        with patch.dict(os.environ, {
            "METAAPI_TOKEN": "test-token",
            "METAAPI_ACCOUNT_ID": "test-account",
        }), patch(
            "backend.metaapi_session.MetaApi", return_value=api
        ), patch.object(
            data_provider,
            "load_market_config",
            return_value=(
                {"symbol": "XAUUSD", "timeframe": "5m", "candle_count": 100},
                {},
            ),
        ):
            symbol, timeframe, df = await data_provider.fetch_candles()

        self.assertEqual(symbol, "XAUUSD")
        self.assertEqual(timeframe, "5m")
        self.assertEqual(len(df), 100)
        connection.connect.assert_awaited_once()
        connection.wait_synchronized.assert_awaited_once_with(
            timeout_in_seconds=12
        )
        connection.close.assert_awaited_once()
        api.close.assert_called_once()

    async def test_cleanup_failure_preserves_operation_exception(self):
        api, connection = self._make_api([])
        connection.close = AsyncMock(
            side_effect=RuntimeError("connection cleanup failed")
        )
        api.close = MagicMock(side_effect=RuntimeError("api cleanup failed"))

        with patch.dict(os.environ, {
            "METAAPI_TOKEN": "test-token",
            "METAAPI_ACCOUNT_ID": "test-account",
        }), patch(
            "backend.metaapi_session.MetaApi", return_value=api
        ), patch.object(
            data_provider,
            "load_market_config",
            return_value=(
                {"symbol": "XAUUSD", "timeframe": "5m", "candle_count": 100},
                {},
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "no candles"):
                await data_provider.fetch_candles()

        connection.close.assert_awaited_once()
        api.close.assert_called_once()

    async def test_history_timeout_closes_connection_and_api(self):
        api, connection = self._make_api([])
        real_wait_for = asyncio.wait_for

        async def timeout_historical(awaitable, timeout):
            if timeout == 18:
                awaitable.close()
                raise TimeoutError("simulated historical fetch timeout")
            return await real_wait_for(awaitable, timeout=timeout)

        with patch.dict(os.environ, {
            "METAAPI_TOKEN": "test-token",
            "METAAPI_ACCOUNT_ID": "test-account",
        }), patch(
            "backend.metaapi_session.MetaApi", return_value=api
        ), patch.object(
            data_provider,
            "load_market_config",
            return_value=(
                {"symbol": "XAUUSD", "timeframe": "5m", "candle_count": 100},
                {},
            ),
        ), patch.object(
            data_provider.asyncio,
            "wait_for",
            new=timeout_historical,
        ):
            with self.assertRaisesRegex(
                TimeoutError, "simulated historical fetch timeout"
            ):
                await data_provider.fetch_candles()

        connection.close.assert_awaited_once()
        api.close.assert_called_once()

    async def test_cancellation_closes_connection_and_api(self):
        started = asyncio.Event()

        async def blocked_candles(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        api, connection = self._make_api([])
        account = api.metatrader_account_api.get_account.return_value
        account.get_historical_candles = AsyncMock(
            side_effect=blocked_candles
        )

        with patch.dict(os.environ, {
            "METAAPI_TOKEN": "test-token",
            "METAAPI_ACCOUNT_ID": "test-account",
        }), patch(
            "backend.metaapi_session.MetaApi", return_value=api
        ), patch.object(
            data_provider,
            "load_market_config",
            return_value=(
                {"symbol": "XAUUSD", "timeframe": "5m", "candle_count": 100},
                {},
            ),
        ):
            task = asyncio.create_task(data_provider.fetch_candles())
            await asyncio.wait_for(started.wait(), timeout=2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        connection.close.assert_awaited_once()
        api.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
