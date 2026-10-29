"""Heuristic variable-assignment tracing for MQL5 source.

Static analysis only: source is never executed and orders are never submitted.
"""
import re

from .analyzer import MAX_SOURCE_BYTES, _mask_comments

TYPE_PATTERN = (
    r"double|float|int|long|bool|string|datetime|ulong|uint|color|"
    r"ENUM_[A-Z0-9_]+"
)

ASSIGNMENT_RE = re.compile(
    r"^\s*"
    r"(?:(?:(?:const|static|input|sinput)\s+)*"
    r"(?P<type>" + TYPE_PATTERN + r")\s+)?"
    r"(?P<name>[A-Za-z_]\w*)\s*"
    r"(?:\[[^\]]*\]\s*)?"
    r"(?<![=!<>])=(?!=)\s*(?P<value>[^;]+);",
    re.IGNORECASE | re.MULTILINE,
)

INDICATOR_RE = re.compile(
    r"\b(iRSI|iMA|iATR|iMACD|iBands|iStochastic|iCustom)\s*\(",
    re.IGNORECASE,
)

MARKET_CALL_RE = re.compile(
    r"\b(CopyRates|CopyBuffer|CopyClose|CopyOpen|CopyHigh|CopyLow|"
    r"SymbolInfoTick|SymbolInfoDouble|iClose|iOpen|iHigh|iLow|iTime)\s*\(",
    re.IGNORECASE,
)

COPYBUFFER_RE = re.compile(
    r"\bCopyBuffer\s*\(\s*([A-Za-z_]\w*)\s*,([^;]*?)\)",
    re.IGNORECASE,
)


def _classify(value, buffer_names=None):
    value = value.strip()
    buffer_names = buffer_names or set()

    if re.fullmatch(
        r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?",
        value,
    ):
        return "hard_coded_numeric"

    if value.lower() in {"true", "false"}:
        return "hard_coded_boolean"

    if INDICATOR_RE.search(value):
        return "indicator_call"

    if MARKET_CALL_RE.search(value):
        return "market_data_call"

    if re.search(r"\b(NULL|EMPTY_VALUE|DBL_MAX)\b", value, re.I):
        return "special_constant"

    for buffer_name in buffer_names:
        if re.search(
            r"\b" + re.escape(buffer_name) + r"\s*\[",
            value,
        ):
            return "indicator_buffer_value"

    return "expression_or_unknown"



def _extract_if_conditions(clean):
    """Extract simple if-condition text without executing source."""
    conditions = []
    pattern = re.compile(r"\bif\s*\(", re.IGNORECASE)

    for match in pattern.finditer(clean):
        opening = clean.find("(", match.start())
        depth = 0
        closing = None

        for index in range(opening, len(clean)):
            char = clean[index]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    closing = index
                    break

        if closing is None:
            continue

        conditions.append({
            "line": clean.count("\n", 0, match.start()) + 1,
            "expression": clean[opening + 1:closing].strip(),
        })

    return conditions



def _split_call_arguments(text):
    """Split arguments without splitting commas inside nested expressions."""
    parts = []
    start = 0
    parens = brackets = braces = 0

    for i, char in enumerate(text):
        if char == "(":
            parens += 1
        elif char == ")":
            parens -= 1
        elif char == "[":
            brackets += 1
        elif char == "]":
            brackets -= 1
        elif char == "{":
            braces += 1
        elif char == "}":
            braces -= 1
        elif char == "," and parens == brackets == braces == 0:
            parts.append(text[start:i].strip())
            start = i + 1

    parts.append(text[start:].strip())
    return parts


def _iter_copybuffer_calls(source):
    """Find CopyBuffer calls using balanced parentheses."""
    pattern = re.compile(r"\bCopyBuffer\s*\(", re.IGNORECASE)

    for match in pattern.finditer(source):
        opening = source.find("(", match.start())
        depth = 0

        for i in range(opening, len(source)):
            if source[i] == "(":
                depth += 1
            elif source[i] == ")":
                depth -= 1
                if depth == 0:
                    yield match.start(), _split_call_arguments(
                        source[opening + 1:i]
                    )
                    break


def trace_assignments(source, variable_names=None):
    """Trace simple declarations, later assignments, and CopyBuffer links."""
    if not isinstance(source, str):
        raise TypeError("source must be text")

    if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("Source exceeds the 2 MiB analysis limit")

    clean = _mask_comments(source)
    wanted = set(variable_names) if variable_names is not None else None

    raw_assignments = []
    for match in ASSIGNMENT_RE.finditer(clean):
        raw_assignments.append({
            "line": clean.count("\n", 0, match.start()) + 1,
            "variable": match.group("name"),
            "declared_type": match.group("type"),
            "expression": match.group("value").strip(),
        })

    # Find variables initialized by indicator-handle functions.
    indicator_handles = []
    handle_to_indicator = {}

    for item in raw_assignments:
        indicator_match = INDICATOR_RE.search(item["expression"])
        if indicator_match:
            indicator = indicator_match.group(1)
            handle_to_indicator[item["variable"]] = indicator
            indicator_handles.append({
                "line": item["line"],
                "variable": item["variable"],
                "indicator": indicator,
                "expression": item["expression"],
            })

    # Track all detected indicator links for each destination buffer.
    buffer_reads = []
    buffer_to_indicators = {}

    for call_start, arguments in _iter_copybuffer_calls(clean):
        if len(arguments) < 5:
            continue

        handle = arguments[0].strip()
        destination = arguments[-1].strip()
        if not re.fullmatch(r"[A-Za-z_]\w*", destination):
            continue

        indicator = handle_to_indicator.get(handle)
        buffer_reads.append({
            "line": clean.count("\n", 0, call_start) + 1,
            "handle": handle,
            "indicator": indicator,
            "destination_buffer": destination,
            "indicator_link_detected": indicator is not None,
        })

        if indicator:
            indicators = buffer_to_indicators.setdefault(destination, [])
            if indicator not in indicators:
                indicators.append(indicator)

    buffer_names = set(buffer_to_indicators)
    assignments = []

    for item in raw_assignments:
        if wanted is not None and item["variable"] not in wanted:
            continue

        value = item["expression"]
        record = {
            **item,
            "classification": _classify(value, buffer_names),
        }

        for buffer_name, indicators in buffer_to_indicators.items():
            if re.search(
                r"\b" + re.escape(buffer_name) + r"\s*\[", value
            ):
                record["source_buffer"] = buffer_name
                if len(indicators) == 1:
                    record["source_indicator"] = indicators[0]
                break

        assignments.append(record)

    conditions = _extract_if_conditions(clean)
    indicator_value_flows = []

    for buffer_name, indicators in buffer_to_indicators.items():
        reads = [
            item for item in buffer_reads
            if item["destination_buffer"] == buffer_name
        ]

        value_assignments = [
            {
                "line": item["line"],
                "variable": item["variable"],
                "expression": item["expression"],
            }
            for item in raw_assignments
            if re.search(
                r"\b" + re.escape(buffer_name) + r"\s*\[",
                item["expression"],
            )
        ]

        condition_references = [
            {
                "line": item["line"],
                "expression": item["expression"],
            }
            for item in conditions
            if re.search(
                r"\b" + re.escape(buffer_name) + r"\s*\[",
                item["expression"],
            )
        ]

        indicator_value_flows.append({
            "indicator": indicators[0] if len(indicators) == 1 else None,
            "indicators": list(indicators),
            "ambiguous_indicator_link": len(indicators) > 1,
            "handle": (
                reads[0]["handle"]
                if reads and len(indicators) == 1 else None
            ),
            "buffer": buffer_name,
            "copybuffer_line": reads[0]["line"] if reads else None,
            "copybuffer_lines": [item["line"] for item in reads],
            "value_assignments": value_assignments,
            "condition_references": condition_references,
        })

    return {
        "analysis_mode": "static_source_only",
        "source_executed": False,
        "orders_submitted": False,
        "assignment_count": len(assignments),
        "assignments": assignments,
        "indicator_handles": indicator_handles,
        "copybuffer_reads": buffer_reads,
        "indicator_value_flows": indicator_value_flows,
        "limitations": [
            "Only simple initialized declarations and assignments are traced.",
            "CopyBuffer parsing is heuristic and may miss complex expressions.",
            "Later assignments are listed but control-flow paths are not resolved.",
            "Indicator links are reported only when a direct handle-to-buffer link is detected.",
            "Classifications are heuristic, not proof of runtime values.",
        ],
    }
