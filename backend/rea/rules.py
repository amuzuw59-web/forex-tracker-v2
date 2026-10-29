"""Heuristic extraction of trading conditions from MQL5 source.

Read-only analysis only. This module never executes EA source or places orders.
"""

import re

from .analyzer import MAX_SOURCE_BYTES, _mask_comments


def extract_rules(source):
    """Extract if-condition expressions and classify possible signal clues."""
    if not isinstance(source, str):
        raise TypeError("source must be text")

    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("Source exceeds the 2 MiB analysis limit")

    clean = _mask_comments(source)
    conditions = []

    # Find if (...) conditions, including nested parentheses.
    for match in re.finditer(r"\bif\s*\(", clean, flags=re.IGNORECASE):
        opening = clean.find("(", match.start())
        depth = 0
        closing = None

        for index in range(opening, len(clean)):
            if clean[index] == "(":
                depth += 1
            elif clean[index] == ")":
                depth -= 1
                if depth == 0:
                    closing = index
                    break

        if closing is None:
            continue

        expression = clean[opening + 1:closing].strip()
        if not expression:
            continue

        line = clean.count("\n", 0, match.start()) + 1
        clues = []

        if re.search(r"\b\w*rsi\w*\b", expression, re.I):
            clues.append("RSI")
        if re.search(r"\b(?:\w*ema\w*|\w*sma\w*|iMA|ma)\b", expression, re.I):
            clues.append("moving_average")
        if re.search(r"\b(atr|iATR)\b", expression, re.I):
            clues.append("ATR")
        if re.search(r"\b\w*(?:bid|ask|close|open|high|low)\w*\b", expression, re.I):
            clues.append("price_or_quote")
        if re.search(r"(>=|<=|==|!=|>|<)", expression):
            clues.append("comparison")

        conditions.append({
            "line": line,
            "expression": expression,
            "possible_clues": clues,
        })

    return {
        "analysis_mode": "static_source_only",
        "source_executed": False,
        "orders_submitted": False,
        "condition_count": len(conditions),
        "conditions": conditions,
        "limitations": [
            "Extracted conditions are clues, not a verified strategy.",
            "Variable assignments and function calls may need manual tracing.",
            "An if-condition alone does not prove a BUY or SELL decision.",
        ],
    }
