import unittest

from backend.rea.variables import trace_assignments


class ReaIndicatorTracingTests(unittest.TestCase):
    def test_links_rsi_handle_to_copybuffer_and_value(self):
        source = """
int rsiHandle = iRSI(_Symbol, PERIOD_M5, 14, PRICE_CLOSE);
double rsiBuffer[];
int copied = CopyBuffer(rsiHandle, 0, 0, 1, rsiBuffer);
double rsiValue = rsiBuffer[0];
"""
        report = trace_assignments(source)

        self.assertEqual(len(report["indicator_handles"]), 1)
        self.assertEqual(
            report["indicator_handles"][0]["indicator"].lower(),
            "irsi",
        )
        self.assertEqual(len(report["copybuffer_reads"]), 1)
        self.assertTrue(
            report["copybuffer_reads"][0]["indicator_link_detected"]
        )

        value = next(
            item for item in report["assignments"]
            if item["variable"] == "rsiValue"
        )
        self.assertEqual(
            value["classification"],
            "indicator_buffer_value",
        )
        self.assertEqual(value["source_indicator"].lower(), "irsi")

    def test_unrecognized_handle_is_not_claimed_as_indicator(self):
        source = """
double buffer[];
int copied = CopyBuffer(unknownHandle, 0, 0, 1, buffer);
"""
        report = trace_assignments(source)
        self.assertEqual(len(report["copybuffer_reads"]), 1)
        self.assertFalse(
            report["copybuffer_reads"][0]["indicator_link_detected"]
        )

    def test_remains_static_only(self):
        report = trace_assignments("double value = 10;")
        self.assertFalse(report["source_executed"])
        self.assertFalse(report["orders_submitted"])



    def test_indicator_value_flows_include_direct_condition_references(self):
        from backend.rea.variables import trace_assignments

        source = """
int rsiHandle = iRSI(_Symbol, PERIOD_M5, 14, PRICE_CLOSE);
int emaHandle = iMA(_Symbol, PERIOD_M5, 20, 0, MODE_EMA, PRICE_CLOSE);
double rsiBuffer[];
double emaBuffer[];
int rsiCopied = CopyBuffer(rsiHandle, 0, 0, 1, rsiBuffer);
int emaCopied = CopyBuffer(emaHandle, 0, 0, 1, emaBuffer);

void OnTick()
{
    if (rsiBuffer[0] > 50 && emaBuffer[0] > 0)
        Print("Example only");
}
"""
        report = trace_assignments(source)
        flows = report["indicator_value_flows"]

        rsi_flow = next(item for item in flows if item["buffer"] == "rsiBuffer")
        ema_flow = next(item for item in flows if item["buffer"] == "emaBuffer")

        self.assertEqual(rsi_flow["indicator"].lower(), "irsi")
        self.assertEqual(ema_flow["indicator"].lower(), "ima")
        self.assertEqual(rsi_flow["copybuffer_line"], 6)
        self.assertEqual(ema_flow["copybuffer_line"], 7)
        self.assertTrue(rsi_flow["condition_references"])
        self.assertTrue(ema_flow["condition_references"])
        self.assertFalse(report["source_executed"])
        self.assertFalse(report["orders_submitted"])

    def test_indicator_value_flows_report_named_value_assignments(self):
        from backend.rea.variables import trace_assignments

        source = """
int rsiHandle = iRSI(_Symbol, PERIOD_M5, 14, PRICE_CLOSE);
double rsiBuffer[];
int copied = CopyBuffer(rsiHandle, 0, 0, 1, rsiBuffer);
double rsiValue = rsiBuffer[0];
"""
        report = trace_assignments(source)
        flow = next(
            item for item in report["indicator_value_flows"]
            if item["buffer"] == "rsiBuffer"
        )

        self.assertEqual(len(flow["value_assignments"]), 1)
        self.assertEqual(flow["value_assignments"][0]["variable"], "rsiValue")

if __name__ == "__main__":
    unittest.main()


class ReaBufferValueRegressionTests(unittest.TestCase):
    def test_rsi_buffer_value_is_linked_to_indicator(self):
        source = """
int rsiHandle = iRSI(_Symbol, PERIOD_M5, 14, PRICE_CLOSE);
double rsiBuffer[];
int copied = CopyBuffer(rsiHandle, 0, 0, 1, rsiBuffer);
double rsiValue = rsiBuffer[0];
"""
        report = trace_assignments(source)
        value = next(
            item for item in report["assignments"]
            if item["variable"] == "rsiValue"
        )
        self.assertEqual(value["classification"], "indicator_buffer_value")
        self.assertEqual(value["source_indicator"].lower(), "irsi")

    def test_ema_buffer_value_is_linked_to_indicator(self):
        source = """
int emaHandle = iMA(_Symbol, PERIOD_M5, 20, 0, MODE_EMA, PRICE_CLOSE);
double emaBuffer[];
int copied = CopyBuffer(emaHandle, 0, 0, 1, emaBuffer);
double emaValue = emaBuffer[0];
"""
        report = trace_assignments(source)
        value = next(
            item for item in report["assignments"]
            if item["variable"] == "emaValue"
        )
        self.assertEqual(value["classification"], "indicator_buffer_value")
        self.assertEqual(value["source_indicator"].lower(), "ima")


class ReaCopyBufferRegressionTests(unittest.TestCase):
    def test_nested_commas_do_not_break_destination_detection(self):
        source = """
int rsiHandle = iRSI(_Symbol, PERIOD_M5, 14, PRICE_CLOSE);
double rsiBuffer[];
int copied = CopyBuffer(
    rsiHandle, 0, MathMax(0, 1), 1, rsiBuffer
);
"""
        report = trace_assignments(source)
        read = next(
            item for item in report["copybuffer_reads"]
            if item["destination_buffer"] == "rsiBuffer"
        )
        self.assertTrue(read["indicator_link_detected"])
        self.assertEqual(read["indicator"].lower(), "irsi")

    def test_shared_destination_does_not_hide_ambiguous_indicator_link(self):
        source = """
int rsiHandle = iRSI(_Symbol, PERIOD_M5, 14, PRICE_CLOSE);
int emaHandle = iMA(_Symbol, PERIOD_M5, 20, 0, MODE_EMA, PRICE_CLOSE);
double sharedBuffer[];
int rsiCopied = CopyBuffer(rsiHandle, 0, 0, 1, sharedBuffer);
int emaCopied = CopyBuffer(emaHandle, 0, 0, 1, sharedBuffer);
double value = sharedBuffer[0];
"""
        report = trace_assignments(source)
        reads = [
            item for item in report["copybuffer_reads"]
            if item["destination_buffer"] == "sharedBuffer"
        ]
        self.assertEqual(len(reads), 2)
        self.assertTrue(all(item["indicator_link_detected"] for item in reads))
        value = next(
            item for item in report["assignments"]
            if item["variable"] == "value"
        )
        self.assertNotIn(
            "source_indicator",
            value,
            "A shared buffer should not be attributed to one indicator with certainty.",
        )
