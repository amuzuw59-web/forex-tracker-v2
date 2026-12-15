import unittest

from backend.backtester import evaluate_trade_exit


class TestEvaluateTradeExit(unittest.TestCase):

    def test_buy_stop_loss(self):
        self.assertEqual(
            evaluate_trade_exit("BUY", 100, 102, 94, 95, 110),
            (95, "stop_loss"),
        )

    def test_buy_take_profit(self):
        self.assertEqual(
            evaluate_trade_exit("BUY", 100, 112, 98, 95, 110),
            (110, "take_profit"),
        )

    def test_sell_stop_loss(self):
        self.assertEqual(
            evaluate_trade_exit("SELL", 100, 106, 98, 105, 90),
            (105, "stop_loss"),
        )

    def test_sell_take_profit(self):
        self.assertEqual(
            evaluate_trade_exit("SELL", 100, 102, 88, 105, 90),
            (90, "take_profit"),
        )

    def test_buy_gap_through_stop(self):
        self.assertEqual(
            evaluate_trade_exit("BUY", 93, 96, 91, 95, 110),
            (93, "stop_loss_gap"),
        )

    def test_sell_gap_through_stop(self):
        self.assertEqual(
            evaluate_trade_exit("SELL", 107, 109, 104, 105, 90),
            (107, "stop_loss_gap"),
        )

    def test_buy_gap_through_target(self):
        self.assertEqual(
            evaluate_trade_exit("BUY", 112, 114, 111, 95, 110),
            (112, "take_profit_gap"),
        )

    def test_sell_gap_through_target(self):
        self.assertEqual(
            evaluate_trade_exit("SELL", 88, 89, 86, 105, 90),
            (88, "take_profit_gap"),
        )

    def test_buy_both_levels_touched_stop_first(self):
        self.assertEqual(
            evaluate_trade_exit("BUY", 100, 112, 94, 95, 110),
            (95, "stop_loss_ambiguous_candle"),
        )

    def test_sell_both_levels_touched_stop_first(self):
        self.assertEqual(
            evaluate_trade_exit("SELL", 100, 106, 88, 105, 90),
            (105, "stop_loss_ambiguous_candle"),
        )

    def test_no_exit_when_neither_level_is_hit(self):
        self.assertEqual(
            evaluate_trade_exit("BUY", 100, 104, 98, 95, 110),
            (None, None),
        )

    def test_sell_no_exit_when_neither_level_is_hit(self):
        self.assertEqual(
            evaluate_trade_exit("SELL", 100, 104, 98, 105, 90),
            (None, None),
        )

    def test_buy_stop_loss_touched_exactly(self):
        self.assertEqual(
            evaluate_trade_exit("BUY", 100, 104, 95, 95, 110),
            (95, "stop_loss"),
        )

    def test_buy_take_profit_touched_exactly(self):
        self.assertEqual(
            evaluate_trade_exit("BUY", 100, 110, 98, 95, 110),
            (110, "take_profit"),
        )

    def test_sell_stop_loss_touched_exactly(self):
        self.assertEqual(
            evaluate_trade_exit("SELL", 100, 105, 98, 105, 90),
            (105, "stop_loss"),
        )

    def test_sell_take_profit_touched_exactly(self):
        self.assertEqual(
            evaluate_trade_exit("SELL", 100, 104, 90, 105, 90),
            (90, "take_profit"),
        )

    def test_invalid_side_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_trade_exit("HOLD", 100, 102, 98, 95, 110)

    def test_nan_price_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_trade_exit("BUY", float("nan"), 102, 98, 95, 110)

    def test_invalid_ohlc_range_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_trade_exit("BUY", 100, 98, 99, 95, 110)

    def test_invalid_buy_levels_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_trade_exit("BUY", 100, 102, 98, 110, 95)

    def test_invalid_sell_levels_rejected(self):
        with self.assertRaisesRegex(
            ValueError, "SELL stop-loss must be above take-profit"
        ):
            evaluate_trade_exit("SELL", 100, 104, 98, 90, 105)


if __name__ == "__main__":
    unittest.main()
