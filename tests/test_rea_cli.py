import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from backend.rea.cli import main


class ReaCliTests(unittest.TestCase):
    def test_writes_json_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "sample.mq5"
            output = root / "report.json"
            source.write_text(
                "input double RiskPercent = 0.5;\nvoid OnTick() {}\n",
                encoding="utf-8",
            )

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                result = main([str(source), "--output", str(output)])

            self.assertEqual(result, 0)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["analysis_mode"], "static_source_only")
            self.assertFalse(report["source_executed"])
            self.assertFalse(report["orders_submitted"])

    def test_does_not_overwrite_existing_report_without_force(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "sample.mq5"
            output = root / "report.json"
            source.write_text("void OnTick() {}", encoding="utf-8")
            output.write_text("keep this", encoding="utf-8")

            with contextlib.redirect_stderr(io.StringIO()):
                result = main([str(source), "--output", str(output)])

            self.assertEqual(result, 2)
            self.assertEqual(output.read_text(encoding="utf-8"), "keep this")

    def test_rejects_output_equal_to_source(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sample.mq5"
            source.write_text("void OnTick() {}", encoding="utf-8")

            with contextlib.redirect_stderr(io.StringIO()):
                result = main([
                    str(source), "--output", str(source), "--force"
                ])

            self.assertEqual(result, 2)
            self.assertEqual(source.read_text(encoding="utf-8"),
                             "void OnTick() {}")


if __name__ == "__main__":
    unittest.main()
