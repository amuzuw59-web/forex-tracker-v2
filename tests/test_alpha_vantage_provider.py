import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from backend import alpha_vantage_provider as provider


def mock_response(payload):
    response = MagicMock()
    response.__enter__.return_value = response
    response.read.return_value = json.dumps(payload).encode("utf-8")
    return response


def valid_payload(date_string=None):
    if date_string is None:
        end_date = datetime.now(timezone.utc).date() - timedelta(days=1)
    else:
        end_date = datetime.strptime(date_string, "%Y-%m-%d").date()

    series = {}
    for offset in range(60):
        candle_date = end_date - timedelta(days=offset)
        series[candle_date.isoformat()] = {
            "1. open": "1.12000",
            "2. high": "1.13000",
            "3. low": "1.11000",
            "4. close": "1.12500",
        }

    return {"Time Series FX (Daily)": series}


class TestAlphaVantageDailyProvider(unittest.TestCase):

    def test_missing_key_fails_without_network_call(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(provider.urllib.request, "urlopen") as call:
                with self.assertRaisesRegex(RuntimeError, "API key"):
                    provider.fetch_daily_candles()
                call.assert_not_called()

    def test_valid_daily_response_returns_dataframe(self):
        with patch.dict(
            os.environ, {"ALPHA_VANTAGE_API_KEY": "test-key"}
        ), patch.object(
            provider.urllib.request,
            "urlopen",
            return_value=mock_response(valid_payload()),
        ):
            symbol, timeframe, df = provider.fetch_daily_candles()

        self.assertEqual(symbol, "EURUSD")
        self.assertEqual(timeframe, "1d")
        self.assertEqual(len(df), 60)
        self.assertEqual(
            list(df.columns),
            ["datetime", "open", "high", "low", "close"],
        )
        self.assertAlmostEqual(df.iloc[0]["close"], 1.125)

    def test_premium_or_api_error_is_rejected(self):
        secret_text = "unexpected-sensitive-response"
        payload = {
            "Information": f"Premium endpoint restriction: {secret_text}"
        }
        with patch.dict(
            os.environ, {"ALPHA_VANTAGE_API_KEY": "test-key"}
        ), patch.object(
            provider.urllib.request,
            "urlopen",
            return_value=mock_response(payload),
        ):
            with self.assertRaisesRegex(RuntimeError, "Information field") as caught:
                provider.fetch_daily_candles()

            self.assertNotIn(secret_text, str(caught.exception))

    def test_insufficient_daily_history_is_rejected(self):
        payload = valid_payload()
        series = payload["Time Series FX (Daily)"]
        payload["Time Series FX (Daily)"] = dict(list(series.items())[:59])

        with patch.dict(
            os.environ, {"ALPHA_VANTAGE_API_KEY": "test-key"}
        ), patch.object(
            provider.urllib.request,
            "urlopen",
            return_value=mock_response(payload),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "at least 60 are required"
            ):
                provider.fetch_daily_candles()

    def test_malformed_ohlc_is_rejected(self):
        payload = valid_payload()
        payload["Time Series FX (Daily)"][
            next(iter(payload["Time Series FX (Daily)"]))
        ]["2. high"] = "1.10000"

        with patch.dict(
            os.environ, {"ALPHA_VANTAGE_API_KEY": "test-key"}
        ), patch.object(
            provider.urllib.request,
            "urlopen",
            return_value=mock_response(payload),
        ):
            with self.assertRaisesRegex(RuntimeError, "inconsistent"):
                provider.fetch_daily_candles()

    def test_stale_daily_data_is_rejected(self):
        old_date = "2020-01-02"
        with patch.dict(
            os.environ, {"ALPHA_VANTAGE_API_KEY": "test-key"}
        ), patch.object(
            provider.urllib.request,
            "urlopen",
            return_value=mock_response(valid_payload(old_date)),
        ):
            with self.assertRaisesRegex(RuntimeError, "stale"):
                provider.fetch_daily_candles()


if __name__ == "__main__":
    unittest.main()
