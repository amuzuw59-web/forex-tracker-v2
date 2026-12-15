import unittest

import pandas as pd
from unittest.mock import patch

from backend.candlestick_tracker import track_next_move, _resolve_price_digits


def make_candles(direction="flat", count=80):
    rows = []

    for i in range(count):
        if direction == "bullish":
            close = 4000.0 + i
            open_price = close - 0.2
        elif direction == "bearish":
            close = 4100.0 - i
            open_price = close + 0.2
        else:
            close = 4000.0
            open_price = close

        rows.append({
            "open": open_price,
            "high": max(open_price, close) + 1.0,
            "low": min(open_price, close) - 1.0,
            "close": close,
        })

    return pd.DataFrame(rows)


class TestCandlestickTracker(unittest.TestCase):
    def test_precision_prefers_broker_digits(self):
        self.assertEqual(_resolve_price_digits("EURUSD", digits=5), 5)
        self.assertEqual(_resolve_price_digits("USDJPY", digits=3), 3)

    def test_precision_uses_tick_size_when_digits_unavailable(self):
        self.assertEqual(_resolve_price_digits("OTHER", tick_size=0.00001), 5)
        self.assertEqual(_resolve_price_digits("OTHER", tick_size=0.001), 3)
        self.assertEqual(_resolve_price_digits("OTHER", tick_size=0.25), 2)

    def test_precision_has_safe_symbol_fallbacks(self):
        self.assertEqual(_resolve_price_digits("EURUSD"), 5)
        self.assertEqual(_resolve_price_digits("USDJPY"), 3)
        self.assertEqual(_resolve_price_digits("XAUUSD"), 2)

    def test_precision_supports_common_broker_symbol_suffixes(self):
        self.assertEqual(_resolve_price_digits("EURUSDm"), 5)
        self.assertEqual(_resolve_price_digits("EURUSD.pro"), 5)
        self.assertEqual(_resolve_price_digits("USDJPYm"), 3)
        self.assertEqual(_resolve_price_digits("USDJPY.pro"), 3)




    def test_insufficient_candles_are_unavailable(self):
        result = track_next_move(make_candles(count=59))

        self.assertEqual(result["status"], "unavailable")
        self.assertIn("60", result["message"])
        self.assertFalse(result["order_execution_enabled"])

    def test_bullish_market_outlook(self):
        result = track_next_move(make_candles("bullish"))

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["outlook"], "BULLISH")
        self.assertGreaterEqual(result["score"], 2)
        self.assertIsNotNone(result["ema20"])
        self.assertIsNotNone(result["ema50"])
        self.assertIsNotNone(result["rsi14"])
        self.assertIsNotNone(result["atr14"])
        self.assertFalse(result["order_execution_enabled"])

    def test_bearish_market_outlook(self):
        result = track_next_move(make_candles("bearish"))

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["outlook"], "BEARISH")
        self.assertLessEqual(result["score"], -2)
        self.assertFalse(result["order_execution_enabled"])

    def test_flat_market_outlook_is_neutral(self):
        result = track_next_move(make_candles("flat"))

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["outlook"], "NEUTRAL")
        self.assertEqual(result["pattern"], "DOJI")
        self.assertFalse(result["order_execution_enabled"])

    def test_invalid_candle_data_is_unavailable(self):
        candles = make_candles()
        candles.loc[0, "high"] = float("nan")

        result = track_next_move(candles)

        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["order_execution_enabled"])

    def test_missing_ohlc_column_is_unavailable(self):
        candles = make_candles().drop(columns=["high"])

        result = track_next_move(candles)

        self.assertEqual(result["status"], "unavailable")
        self.assertFalse(result["order_execution_enabled"])



    def test_invalid_ohlc_relationship_is_unavailable(self):
        candles = make_candles()
        candles.loc[candles.index[-1], "high"] = (
            candles.loc[candles.index[-1], "close"] - 1.0
        )

        def indicators(frame):
            result = frame.copy()
            result["EMA20"] = 3999.0
            result["EMA50"] = 3998.0
            result["RSI14"] = 50.0
            result["ATR14"] = 1.0
            return result

        with patch(
            "backend.candlestick_tracker.calculate_indicators",
            side_effect=indicators,
        ):
            result = track_next_move(candles)

        self.assertEqual(result["status"], "unavailable")
        self.assertIn("OHLC relationships", result["message"])
        self.assertFalse(result["order_execution_enabled"])

    def test_rsi_outside_valid_range_is_unavailable(self):
        for invalid_rsi in (-0.1, 100.1):
            with self.subTest(rsi=invalid_rsi):
                candles = make_candles()

                def indicators(frame):
                    result = frame.copy()
                    result["EMA20"] = 3999.0
                    result["EMA50"] = 3998.0
                    result["RSI14"] = invalid_rsi
                    result["ATR14"] = 1.0
                    return result

                with patch(
                    "backend.candlestick_tracker.calculate_indicators",
                    side_effect=indicators,
                ):
                    result = track_next_move(candles)

                self.assertEqual(result["status"], "unavailable")
                self.assertIn("RSI", result["message"])
                self.assertFalse(result["order_execution_enabled"])

    def test_negative_atr_is_unavailable(self):
        candles = make_candles()

        def indicators(frame):
            result = frame.copy()
            result["EMA20"] = 3999.0
            result["EMA50"] = 3998.0
            result["RSI14"] = 50.0
            result["ATR14"] = -1.0
            return result

        with patch(
            "backend.candlestick_tracker.calculate_indicators",
            side_effect=indicators,
        ):
            result = track_next_move(candles)

        self.assertEqual(result["status"], "unavailable")
        self.assertIn("ATR", result["message"])
        self.assertFalse(result["order_execution_enabled"])

    def test_valid_rsi_boundaries_are_accepted(self):
        for valid_rsi in (0.0, 100.0):
            with self.subTest(rsi=valid_rsi):
                candles = make_candles()

                def indicators(frame):
                    result = frame.copy()
                    result["EMA20"] = 3999.0
                    result["EMA50"] = 3998.0
                    result["RSI14"] = valid_rsi
                    result["ATR14"] = 1.0
                    return result

                with patch(
                    "backend.candlestick_tracker.calculate_indicators",
                    side_effect=indicators,
                ):
                    result = track_next_move(candles)

                self.assertEqual(result["status"], "ok")
                self.assertFalse(result["order_execution_enabled"])

if __name__ == "__main__":
    unittest.main()
