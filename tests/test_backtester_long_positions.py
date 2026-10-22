import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from backend.backtester import run_backtest


class TestBacktesterLongPositions(unittest.TestCase):
    def make_candles(self, outcome):
        count = 65
        candles = pd.DataFrame({
            "open": np.full(count, 100.0),
            "high": np.full(count, 101.0),
            "low": np.full(count, 99.0),
            "close": np.full(count, 100.0),
        })

        # The first BUY enters at candle 1's open.
        # Reach the target for a win, or the stop for a loss.
        if outcome == "win":
            candles.loc[1, "high"] = 104.0
        elif outcome == "loss":
            candles.loc[1, "low"] = 98.0
        else:
            raise ValueError("Unknown test outcome")

        return candles

    def run_long_trade(self, outcome):
        candles = self.make_candles(outcome)
        indicators = candles.copy()

        # Only candle 0 produces a BUY signal.
        indicators["EMA20"] = 99.0
        indicators.loc[0, "EMA20"] = 101.0
        indicators["EMA50"] = 100.0
        indicators["RSI14"] = 60.0
        indicators["ATR14"] = 1.0

        with patch(
            "backend.backtester.calculate_indicators",
            return_value=indicators,
        ):
            return run_backtest(candles)

    def test_long_take_profit_has_correct_prices_and_r_multiple(self):
        result = self.run_long_trade("win")

        self.assertEqual(result["trades_count"], 1)
        trade = result["trades"][0]

        self.assertEqual(trade["side"], "BUY")
        self.assertEqual(trade["entry_price"], 100.0)
        self.assertEqual(trade["stop_loss"], 98.5)
        self.assertEqual(trade["take_profit"], 103.0)
        self.assertEqual(trade["exit_price"], 103.0)
        self.assertEqual(trade["exit_reason"], "take_profit")
        self.assertAlmostEqual(trade["r_multiple"], 2.0)
        self.assertAlmostEqual(result["net_profit_r"], 2.0)

    def test_long_stop_loss_has_negative_one_r(self):
        result = self.run_long_trade("loss")

        self.assertEqual(result["trades_count"], 1)
        trade = result["trades"][0]

        self.assertEqual(trade["side"], "BUY")
        self.assertEqual(trade["entry_price"], 100.0)
        self.assertEqual(trade["exit_price"], 98.5)
        self.assertEqual(trade["exit_reason"], "stop_loss")
        self.assertAlmostEqual(trade["r_multiple"], -1.0)
        self.assertAlmostEqual(result["net_profit_r"], -1.0)
        self.assertEqual(result["losing_trades"], 1)

    def test_long_simulation_never_enables_trading(self):
        for outcome in ("win", "loss"):
            with self.subTest(outcome=outcome):
                result = self.run_long_trade(outcome)
                self.assertFalse(result["trading_enabled"])
                self.assertFalse(result["monetary_results_available"])


if __name__ == "__main__":
    unittest.main()
