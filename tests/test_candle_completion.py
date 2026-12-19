import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, MagicMock, AsyncMock

from backend import data_provider


class TestCandleCompletion(unittest.IsolatedAsyncioTestCase):

    def make_candles(self, count, latest_age_minutes):
        now = datetime.now(timezone.utc)
        latest = now - timedelta(minutes=latest_age_minutes)

        return [
            {
                "time": (
                    latest - timedelta(minutes=5 * (count - 1 - i))
                ).isoformat(),
                "open": 1.1000,
                "high": 1.1010,
                "low": 1.0990,
                "close": 1.1005,
            }
            for i in range(count)
        ]

    async def fetch_mocked(self, candles):
        api = MagicMock()
        api._metaapi_websocket_client.close = AsyncMock()
        api._metaapi_websocket_client.stop = MagicMock()
        api._terminal_hash_manager._stop = MagicMock()

        account = MagicMock()
        connection = MagicMock()

        api.metatrader_account_api.get_account = AsyncMock(
            return_value=account
        )
        account.get_rpc_connection.return_value = connection
        connection.connect = AsyncMock()
        connection.wait_synchronized = AsyncMock()
        connection.close = AsyncMock()

        account.get_historical_candles = AsyncMock(
            return_value=candles
        )

        async def complete_awaitable(awaitable, timeout):
            return await awaitable

        with patch.dict(os.environ, {
            "METAAPI_TOKEN": "test-token",
            "METAAPI_ACCOUNT_ID": "test-account",
        }), patch.object(
            data_provider, "MetaApi", return_value=api
        ), patch.object(
            data_provider,
            "load_market_config",
            return_value=(
                {
                    "symbol": "EURUSD",
                    "timeframe": "5m",
                    "candle_count": len(candles),
                },
                {"max_candle_age_minutes": {"5m": 20}},
            ),
        ), patch.object(
            data_provider.asyncio,
            "wait_for",
            new=complete_awaitable,
        ):
            result = await data_provider.fetch_candles()

        connection.close.assert_awaited_once()
        return result

    async def test_completed_latest_candle_is_retained(self):
        candles = self.make_candles(100, 10)

        _, _, result = await self.fetch_mocked(candles)

        self.assertEqual(len(result), 100)

    async def test_forming_latest_candle_is_excluded(self):
        candles = self.make_candles(100, 2)

        _, _, result = await self.fetch_mocked(candles)

        self.assertEqual(len(result), 99)

    async def test_exactly_sixty_closed_candles_are_accepted(self):
        candles = self.make_candles(60, 10)

        _, _, result = await self.fetch_mocked(candles)

        self.assertEqual(len(result), 60)

    async def test_fifty_nine_closed_candles_are_rejected(self):
        candles = self.make_candles(60, 2)

        with self.assertRaisesRegex(RuntimeError, "at least 60"):
            await self.fetch_mocked(candles)


if __name__ == "__main__":
    unittest.main()
