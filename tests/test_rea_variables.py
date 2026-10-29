import unittest

from backend.rea.variables import trace_assignments


class ReaVariableTests(unittest.TestCase):
    def test_classifies_hard_coded_values(self):
        report = trace_assignments("""
double rsiValue = 55;
double closePrice = 1.12;
double emaValue = 1.11;
""")

        self.assertEqual(report["assignment_count"], 3)
        self.assertTrue(all(
            item["classification"] == "hard_coded_numeric"
            for item in report["assignments"]
        ))

    def test_detects_indicator_call(self):
        report = trace_assignments(
            "double rsiValue = iRSI(_Symbol, PERIOD_M5, 14, PRICE_CLOSE);"
        )
        self.assertEqual(
            report["assignments"][0]["classification"],
            "indicator_call",
        )

    def test_detects_market_data_call(self):
        report = trace_assignments(
            "double closePrice = iClose(_Symbol, PERIOD_M5, 0);"
        )
        self.assertEqual(
            report["assignments"][0]["classification"],
            "market_data_call",
        )

    def test_filters_requested_variables(self):
        report = trace_assignments(
            "double rsiValue = 55;\ndouble emaValue = 1.11;",
            variable_names=["emaValue"],
        )
        self.assertEqual(report["assignment_count"], 1)
        self.assertEqual(
            report["assignments"][0]["variable"],
            "emaValue",
        )

    def test_ignores_comments(self):
        report = trace_assignments(
            "// double fakeValue = 123;\n"
            "/* double hiddenValue = 456; */\n"
            "double realValue = 7;"
        )
        self.assertEqual(report["assignment_count"], 1)
        self.assertEqual(
            report["assignments"][0]["variable"],
            "realValue",
        )

    def test_never_executes_or_trades(self):
        report = trace_assignments("double value = 10;")
        self.assertFalse(report["source_executed"])
        self.assertFalse(report["orders_submitted"])

    def test_rejects_non_text(self):
        with self.assertRaises(TypeError):
            trace_assignments(None)


if __name__ == "__main__":
    unittest.main()
