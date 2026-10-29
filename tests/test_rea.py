import unittest

from backend.rea.analyzer import analyze_source


class ReaAnalyzerTests(unittest.TestCase):
    def test_detects_inputs_indicators_and_trade_calls(self):
        source = '''
input double RiskPercent = 0.5;
input int EmaPeriod = 20;

int OnInit() { return INIT_SUCCEEDED; }
void OnTick() {
    double ma = iMA(_Symbol, PERIOD_M5, EmaPeriod, 0,
                    MODE_EMA, PRICE_CLOSE);
    trade.Buy(0.01, _Symbol);
}
'''
        report = analyze_source(source, "sample.mq5")
        self.assertEqual(report["summary"]["input_count"], 2)
        self.assertGreaterEqual(
            report["summary"]["indicator_match_count"], 1
        )
        self.assertGreaterEqual(
            report["summary"]["trade_call_match_count"], 1
        )
        self.assertFalse(report["source_executed"])
        self.assertFalse(report["orders_submitted"])

    def test_ignores_patterns_inside_comments(self):
        source = '''
// trade.Buy(1.0);
// iRSI(_Symbol, PERIOD_M5, 14, PRICE_CLOSE);
/* OrderSend(request, result); */
void OnTick() {}
'''
        report = analyze_source(source)
        self.assertEqual(report["summary"]["trade_call_match_count"], 0)
        self.assertEqual(report["summary"]["indicator_match_count"], 0)
        self.assertEqual(report["summary"]["event_handler_match_count"], 1)

    def test_ignores_patterns_inside_strings(self):
        source = 'void OnTick() { Print("OrderSend(request, result); iRSI(_Symbol, PERIOD_M5, 14, PRICE_CLOSE);"); }'
        report = analyze_source(source)
        self.assertEqual(report["summary"]["trade_call_match_count"], 0)
        self.assertEqual(report["summary"]["indicator_match_count"], 0)
        self.assertEqual(report["summary"]["event_handler_match_count"], 1)

    def test_reports_stop_and_target_terms(self):
        report = analyze_source(
            "double stop_loss = 1.0;\\ndouble take_profit = 2.0;"
        )
        matches = report["findings"]["risk_and_exit"]
        self.assertEqual(len(matches), 2)

    def test_rejects_non_text(self):
        with self.assertRaises(TypeError):
            analyze_source(None)

    def test_rejects_oversized_source(self):
        with self.assertRaises(ValueError):
            analyze_source("x" * (2 * 1024 * 1024 + 1))

    def test_report_is_marked_static_only(self):
        report = analyze_source("void OnTick() {}")
        self.assertEqual(report["analysis_mode"], "static_source_only")
        self.assertFalse(report["source_executed"])
        self.assertFalse(report["orders_submitted"])


if __name__ == "__main__":
    unittest.main()
