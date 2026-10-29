import unittest

from backend.rea.rules import extract_rules


class ReaRuleTests(unittest.TestCase):
    def test_extracts_nested_condition(self):
        source = """
void OnTick()
{
    if ((rsiValue > 50) && (closePrice > emaValue))
    {
        Print("possible buy condition");
    }
}
"""
        report = extract_rules(source)

        self.assertEqual(report["condition_count"], 1)
        condition = report["conditions"][0]
        self.assertIn("rsiValue > 50", condition["expression"])
        self.assertIn("RSI", condition["possible_clues"])
        self.assertIn("moving_average", condition["possible_clues"])
        self.assertIn("comparison", condition["possible_clues"])

    def test_ignores_conditions_inside_comments(self):
        source = """
// if (rsiValue > 70) {}
/* if (closePrice < emaValue) {} */
void OnTick() {}
"""
        report = extract_rules(source)
        self.assertEqual(report["condition_count"], 0)

    def test_ignores_if_conditions_inside_strings(self):
        source = 'void OnTick() { Print("if (rsiValue > 70) {}"); }'
        report = extract_rules(source)
        self.assertEqual(report["condition_count"], 0)

    def test_reports_multiple_conditions(self):
        source = """
if (rsiValue > 70) {}
if (rsiValue < 30) {}
"""
        report = extract_rules(source)
        self.assertEqual(report["condition_count"], 2)

    def test_rejects_non_text(self):
        with self.assertRaises(TypeError):
            extract_rules(None)

    def test_does_not_execute_or_trade(self):
        report = extract_rules("if (price > average) {}")
        self.assertFalse(report["source_executed"])
        self.assertFalse(report["orders_submitted"])


if __name__ == "__main__":
    unittest.main()
