"""Static, read-only analyzer for MQL5 Expert Advisor source files.

This module never executes or compiles source code and never connects to MT5.
Its findings are heuristic evidence, not proof of runtime behavior.
"""

import re
from pathlib import Path

MAX_SOURCE_BYTES = 2 * 1024 * 1024

PATTERNS = {
    "event_handlers": (
        r"\bOnInit\s*\(",
        r"\bOnDeinit\s*\(",
        r"\bOnTick\s*\(",
        r"\bOnTimer\s*\(",
        r"\bOnTrade\s*\(",
        r"\bOnTradeTransaction\s*\(",
    ),
    "indicators": (
        r"\biMA\s*\(",
        r"\biRSI\s*\(",
        r"\biATR\s*\(",
        r"\biMACD\s*\(",
        r"\biBands\s*\(",
        r"\biStochastic\s*\(",
        r"\biIchimoku\s*\(",
        r"\biCustom\s*\(",
    ),
    "trade_calls": (
        r"\bOrderSend\s*\(",
        r"\bOrderSendAsync\s*\(",
        r"\bCTrade\b",
        r"\.Buy\s*\(",
        r"\.Sell\s*\(",
        r"\.BuyLimit\s*\(",
        r"\.SellLimit\s*\(",
        r"\.BuyStop\s*\(",
        r"\.SellStop\s*\(",
        r"\.PositionClose\s*\(",
        r"\.PositionModify\s*\(",
        r"\.OrderDelete\s*\(",
    ),
    "risk_and_exit": (
        r"\b(stop_loss|stoploss|sl)\b",
        r"\b(take_profit|takeprofit|tp)\b",
        r"\b(lots|lot_size|volume|risk_percent|risk_per_trade)\b",
        r"\b(ACCOUNT_EQUITY|ACCOUNT_BALANCE|OrderCalcProfit)\b",
        r"\b(trailing.?stop|break.?even)\b",
    ),
    "market_data": (
        r"\b(CopyRates|CopyBuffer|CopyClose|CopyOpen|CopyHigh|CopyLow)\s*\(",
        r"\b(SymbolInfoTick|SymbolInfoDouble|SymbolInfoInteger)\s*\(",
        r"\biTime\s*\(",
        r"\biClose\s*\(",
    ),
}

INPUT_RE = re.compile(
    r"^\s*(?:sinput|input)\s+"
    r"(?P<type>\w+)\s+"
    r"(?P<name>\w+)\s*"
    r"(?:=\s*(?P<value>[^;]+))?\s*;",
    re.MULTILINE,
)

def _mask_comments(source):
    """Blank comments and string contents while preserving line numbers."""
    out = list(source)
    i = 0
    state = "code"

    while i < len(source):
        ch = source[i]
        nxt = source[i + 1] if i + 1 < len(source) else ""

        if state == "code":
            if ch == "/" and nxt == "/":
                out[i] = out[i + 1] = " "
                i += 2
                state = "line_comment"
                continue
            if ch == "/" and nxt == "*":
                out[i] = out[i + 1] = " "
                i += 2
                state = "block_comment"
                continue
            if ch == '"':
                out[i] = " "
                state = "string"

        elif state == "line_comment":
            if ch == "\n":
                state = "code"
            else:
                out[i] = " "

        elif state == "block_comment":
            if ch == "*" and nxt == "/":
                out[i] = out[i + 1] = " "
                i += 2
                state = "code"
                continue
            if ch != "\n":
                out[i] = " "

        elif state == "string":
            if ch == "\\":
                out[i] = " "
                if i + 1 < len(source):
                    if source[i + 1] != "\n":
                        out[i + 1] = " "
                    i += 2
                    continue
            elif ch == '"':
                out[i] = " "
                state = "code"
            elif ch != "\n":
                out[i] = " "

        i += 1

    return "".join(out)

def _find_matches(source, pattern):
    results = []
    for match in re.finditer(pattern, source, flags=re.IGNORECASE | re.MULTILINE):
        results.append({
            "line": source.count("\n", 0, match.start()) + 1,
            "evidence": match.group(0).strip(),
        })
    return results


def analyze_source(source, filename="<memory>"):
    """Analyze supplied MQL5 text without executing it."""
    if not isinstance(source, str):
        raise TypeError("source must be text")
    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("Source exceeds the 2 MiB analysis limit")

    clean = _mask_comments(source)
    from .rules import extract_rules
    from .variables import trace_assignments
    rule_analysis = extract_rules(source)
    variable_names = {
        name
        for condition in rule_analysis["conditions"]
        for name in re.findall(
            r"\b[A-Za-z_]\w*\b", condition["expression"]
        )
    }

    # Include indicator handles passed as the first argument to CopyBuffer.
    for match in re.finditer(
        r"\bCopyBuffer\s*\(\s*([A-Za-z_]\w*)\s*,",
        clean,
        flags=re.IGNORECASE,
    ):
        variable_names.add(match.group(1))

    variable_analysis = trace_assignments(source, variable_names)
    sections = {}

    for section, patterns in PATTERNS.items():
        matches = []
        for pattern in patterns:
            matches.extend(_find_matches(clean, pattern))
        sections[section] = sorted(
            matches, key=lambda item: (item["line"], item["evidence"])
        )

    inputs = []
    for match in INPUT_RE.finditer(clean):
        inputs.append({
            "line": clean.count("\n", 0, match.start()) + 1,
            "type": match.group("type"),
            "name": match.group("name"),
            "default": (
                match.group("value").strip()
                if match.group("value") is not None else None
            ),
        })

    warnings = [
        "Static pattern matching cannot establish runtime behavior.",
        "Conditional logic, indicator parameters, and trade outcomes need manual review.",
        "A compiled .ex5 file cannot be reliably reconstructed by this source analyzer.",
    ]
    if sections["trade_calls"]:
        warnings.append(
            "Potential order or position operations were found; this report "
            "does not execute or authorize them."
        )

    return {
        "rea_version": 1,
        "filename": str(filename),
        "analysis_mode": "static_source_only",
        "source_executed": False,
        "orders_submitted": False,
        "summary": {
            "input_count": len(inputs),
            "indicator_match_count": len(sections["indicators"]),
            "trade_call_match_count": len(sections["trade_calls"]),
            "event_handler_match_count": len(sections["event_handlers"]),
            "condition_count": rule_analysis["condition_count"],
        },
        "inputs": inputs,
        "findings": sections,
        "rule_analysis": rule_analysis,
        "variable_analysis": variable_analysis,
        "warnings": warnings,
    }


def analyze_file(path):
    """Read and analyze an existing .mq5 file, with strict size/type checks."""
    candidate = Path(path)

    if candidate.suffix.lower() != ".mq5":
        raise ValueError("Only .mq5 source files are supported")
    if not candidate.is_file():
        raise ValueError("Source path must point to an existing regular file")

    size = candidate.stat().st_size
    if size > MAX_SOURCE_BYTES:
        raise ValueError("Source exceeds the 2 MiB analysis limit")

    source = candidate.read_text(encoding="utf-8-sig")
    return analyze_source(source, filename=candidate.name)
