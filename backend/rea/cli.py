"""Command-line interface for read-only REA source reports."""

import argparse
import json
import sys
from pathlib import Path

from .analyzer import analyze_file


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Analyze MT5 .mq5 source without executing it."
    )
    parser.add_argument("source", help="Path to an .mq5 source file")
    parser.add_argument(
        "--output",
        help="Optional JSON report path; defaults to standard output",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow replacing an existing report file",
    )
    args = parser.parse_args(argv)

    try:
        report = analyze_file(args.source)
        rendered = json.dumps(report, indent=2, ensure_ascii=False) + "\n"

        if not args.output:
            sys.stdout.write(rendered)
            return 0

        source_path = Path(args.source).resolve()
        output_path = Path(args.output).resolve()

        if source_path == output_path:
            print("Error: report output cannot overwrite the source file.",
                  file=sys.stderr)
            return 2

        if output_path.exists() and not args.force:
            print(
                "Error: report already exists; choose another path or use --force.",
                file=sys.stderr,
            )
            return 2

        if not output_path.parent.is_dir():
            print("Error: report output directory does not exist.",
                  file=sys.stderr)
            return 2

        if output_path.exists() and not output_path.is_file():
            print("Error: report output must be a regular file.",
                  file=sys.stderr)
            return 2

        output_path.write_text(rendered, encoding="utf-8")
        print(f"REA report written to {output_path}", file=sys.stderr)
        return 0

    except (OSError, UnicodeError, TypeError, ValueError) as exc:
        print(f"REA analysis failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
