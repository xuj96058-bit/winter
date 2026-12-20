"""Recognize short, printed indicator equations. Never execute document content."""
from __future__ import annotations

import re
from unicodedata import normalize

from . import lab_formula, lab_worker

_FUNCTIONS = frozenset((*lab_worker.WINDOWS, *lab_worker.UNARY, *lab_formula.ALIASES))
_SUBSCRIPT = re.compile(
    r"(?<![\w.])(P|O|H|L|C|V|open|high|low|close|volume)(?:_\{t(?:\s*-\s*(\d{1,4}))?\}"
    r"|_t|\[t(?:\s*-\s*(\d{1,4}))?\])(?!\w)", re.I)
_LABEL = re.compile(r"^(?:公式|算式|因子公式|指標公式|指标公式|score|factor|formula|equation|eq\.?)"
                    r"\s*(?:\(?\d+\)?)?\s*[:：]\s*", re.I)
_ASSIGN = re.compile(r"^([^\W\d]\w{0,39})\s*(?::?=(?!=)|≔)\s*(.+)$")
_IGNORE = re.compile(
    r"^(?:ticker|symbol|instrument|asset|security|buy|sell|enter|entry|exit|hold|stop|"
    r"capital|commission|cost|slippage|benchmark|weight|date|start|end|"
    r"交易標的|交易标的|標的|标的|代碼|代码|買入|买入|賣出|卖出|止蝕|止損|止盈|本金|資金)$", re.I)


def _time_series(m):
    key = m[1].lower()
    field = dict(p="close", o="open", h="high", l="low", c="close", v="volume").get(key, key)
    lag = m[2] or m[3]
    return f"lag({field},{lag})" if lag else field


def _notation(value):
    # Replace typography before NFKC, which would silently turn x² into x2.
    value = normalize("NFKC", value.replace("²", "**2").replace("³", "**3"))
    value = value.translate(str.maketrans({"−": "-", "–": "-", "×": "*", "·": "*", "÷": "/", "^": "**"}))
    value = re.sub(r"\\(?:left|right)\b", "", value)
    value = re.sub(r"\\(?:times|cdot)\b", "*", value)
    value = re.sub(r"\\(?:ln|log)\b", lambda m: m[0][1:], value)
    value = _SUBSCRIPT.sub(_time_series, value)
    # Only rewrite fully delimited terms. Nested or incomplete TeX is flagged.
    value = re.sub(r"\\(?:d?frac)\s*\{([^{}]+)\}\s*\{([^{}]+)\}", r"((\1)/(\2))", value)
    value = re.sub(r"\\sqrt\{([^{}]+)\}", r"sqrt(\1)", value)
    return value.strip()


def equation(raw: str, page: int) -> dict | None:
    """Return the original line and the parsed expression, even on ambiguity."""
    line = raw.strip(" \t.;。；$")
    if not line:
        return None
    cleaned = _LABEL.sub("", line, count=1)
    expr = _notation(cleaned.strip("$"))
    match = _ASSIGN.fullmatch(expr)
    if match:
        lhs, expr = match.groups()
        if _IGNORE.fullmatch(lhs) or re.fullmatch(r"[+-]?[\d.,]+(?:%|\s*bps)?", expr, re.I):
            return None
    elif cleaned != line or (re.match(r"^\w+\(", expr) and expr.partition("(")[0].lower() in _FUNCTIONS
                             and not re.search(r"[<>:=]|[\u3400-\u9fff]|\b(?:buy|sell|exit|enter)\b", expr, re.I)):
        lhs = ""
    else:
        return None
    value = re.sub(r"\s+\(\d{1,3}\)\s*$", "", expr).strip().lower()
    record = dict(page=page, raw=raw, lhs=lhs, rhs=value, normalized=value,
                  variables=[], functions=[], verified_syntax=False)
    if len(value) > 512 or re.search(r"_t[-+]\s*\d|[#;]", cleaned, re.I):
        return record
    try:
        # Use the same bounded, non-executing grammar as the research engine.
        compiled = lab_formula.compile_formula(value)
    except ValueError:
        return record
    ops = {op for op, _, _ in compiled["program"]}
    record.update(variables=sorted(ops.intersection(lab_worker.FIELDS)), functions=sorted(ops & _FUNCTIONS),
                  windows=compiled["windows"], normalized=compiled["formula"], verified_syntax=True)
    return record
