import unittest

from backend.backtester import _calculate_cost_scenario


class TestBacktesterCostScenario(unittest.TestCase):
    def setUp(self):
        self.trades = [
            {"entry_price": 100.0, "stop_loss": 98.5, "r_multiple": 2.0},
            {"entry_price": 100.0, "stop_loss": 98.5, "r_multiple": -1.0},
        ]

    def test_missing_assumptions_leave_scenario_unavailable(self):
        result = _calculate_cost_scenario(
            self.trades,
            {"pip_size": 0.0001, "spread_pips": None,
             "slippage_pips_per_execution": None},
        )
        self.assertFalse(result["cost_scenario_available"])
        self.assertIsNone(result["estimated_profit_r"])
        self.assertEqual(
            result["net_performance_unavailable_reason"],
            "Transaction costs are not modelled.",
        )

    def test_cost_scenario_calculates_separate_estimates(self):
        result = _calculate_cost_scenario(
            self.trades,
            {"pip_size": 1.0, "spread_pips": 0.1,
             "slippage_pips_per_execution": 0.05},
        )
        self.assertTrue(result["cost_scenario_available"])
        self.assertEqual(result["estimated_transaction_cost_r"], 0.2667)
        self.assertEqual(result["estimated_profit_r"], 0.7333)
        self.assertEqual(result["estimated_profit_factor"], 1.6471)
        self.assertEqual(result["estimated_max_drawdown_r"], 1.1333)
        self.assertFalse(result["cost_scenario_assumptions"]["commission_included"])
        self.assertFalse(result["cost_scenario_assumptions"]["swaps_included"])
        self.assertFalse(result["cost_scenario_assumptions"]["historical_bid_ask_verified"])

    def test_invalid_assumptions_are_rejected(self):
        cases = [
            {"pip_size": 0, "spread_pips": 1,
             "slippage_pips_per_execution": 0},
            {"pip_size": 0.0001, "spread_pips": -1,
             "slippage_pips_per_execution": 0},
            {"pip_size": 0.0001, "spread_pips": 1,
             "slippage_pips_per_execution": float("nan")},
        ]
        for settings in cases:
            with self.subTest(settings=settings):
                with self.assertRaises(ValueError):
                    _calculate_cost_scenario(self.trades, settings)

    def test_zero_cost_assumptions_are_valid(self):
        result = _calculate_cost_scenario(
            self.trades,
            {"pip_size": 0.0001, "spread_pips": 0,
             "slippage_pips_per_execution": 0},
        )
        self.assertTrue(result["cost_scenario_available"])
        self.assertEqual(result["estimated_transaction_cost_r"], 0.0)
        self.assertEqual(result["estimated_profit_r"], 1.0)


    def test_non_positive_trade_prices_are_rejected(self):
        for field, value in (
            ("entry_price", 0),
            ("entry_price", -100),
            ("stop_loss", 0),
            ("stop_loss", -98.5),
        ):
            with self.subTest(field=field, value=value):
                trades = [dict(self.trades[0])]
                trades[0][field] = value
                with self.assertRaises(ValueError):
                    _calculate_cost_scenario(
                        trades,
                        {
                            "pip_size": 1.0,
                            "spread_pips": 0.1,
                            "slippage_pips_per_execution": 0.05,
                        },
                    )

    def test_overflowing_cost_estimate_is_rejected(self):
        with self.assertRaises(ValueError):
            _calculate_cost_scenario(
                self.trades,
                {
                    "pip_size": 1e308,
                    "spread_pips": 1e308,
                    "slippage_pips_per_execution": 0,
                },
            )


if __name__ == "__main__":
    unittest.main()
