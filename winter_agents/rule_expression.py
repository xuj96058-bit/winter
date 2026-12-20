"""A small close-of-session formula language for reviewed Winter strategy drafts."""
from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal, localcontext
import math
import operator
import re


FIELDS = frozenset({"open", "high", "low", "close", "volume", "spy_close", "weekday"})
_WINDOW = {"sma", "ema", "rsi", "highest", "lowest", "lag", "all_true"}
_CROSS = {"cross_above", "cross_below"}
_ARITH = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
_COMP = {ast.Gt: operator.gt, ast.GtE: operator.ge, ast.Lt: operator.lt,
         ast.LtE: operator.le, ast.Eq: operator.eq, ast.NotEq: operator.ne}
_MAX_ABS = Decimal("1e100")


def _invalid(message):
    return ValueError("策略公式無效 / Invalid strategy formula — " + message)


def _shape(node):
    """Check every input to each operator and compute bars preceding its first valid value."""
    if isinstance(node, ast.Name) and node.id in FIELDS:
        return "number", 0
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        if abs(node.value) > 1e12 or not math.isfinite(node.value):
            raise _invalid("數值超出範圍 / numeric literal out of range")
        return "number", 0
    if isinstance(node, ast.UnaryOp) and type(node.op) in (ast.UAdd, ast.USub, ast.Not):
        required = "boolean" if isinstance(node.op, ast.Not) else "number"
        return required, _require(node.operand, required)
    if isinstance(node, ast.BinOp) and type(node.op) in _ARITH:
        return "number", max(_require(node.left, "number"), _require(node.right, "number"))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _COMP:
        return "boolean", max(_require(node.left, "number"), _require(node.comparators[0], "number"))
    if isinstance(node, ast.BoolOp) and type(node.op) in (ast.And, ast.Or):
        return "boolean", max(_require(child, "boolean") for child in node.values)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords
            and len(node.args) == 2):
        op = node.func.id
        left, right = node.args
        if op in _CROSS:
            return "boolean", 1 + max(_require(left, "number"), _require(right, "number"))
        if op in _WINDOW:
            if not isinstance(right, ast.Constant) or type(right.value) is not int or not 1 <= right.value <= 252:
                raise _invalid("交易日數必須是 1 至 252 的整數 / expected a 1–252 session window")
            kind, needed = _shape(left)
            if op == "lag":
                return kind, needed + right.value
            if kind != ("boolean" if op == "all_true" else "number"):
                raise _invalid(f"{op} 的輸入類別不符 / incompatible series")
            # A first RSI needs n changes, hence n+1 input observations.
            return kind, needed + right.value - (0 if op == "rsi" else 1)
    raise _invalid("只支援已列明的欄位、比較及指標運算 / unrecognized field or operation")


def _require(node, kind):
    actual, warmup = _shape(node)
    if actual != kind:
        raise _invalid("條件和數值的類別不符 / expected " + kind)
    return warmup


def _parse(expr):
    if (not isinstance(expr, str) or len(expr) > 600 or
            not re.fullmatch(r"[a-z0-9_ ,.()+*/><=!-]+", expr)):
        raise _invalid("請使用一行公式，最多 600 字元 / expected a single formula of up to 600 characters")
    try:
        root = ast.parse(expr.strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise _invalid("語法不完整 / incomplete syntax") from exc
    nodes = list(ast.walk(root))
    if len(nodes) > 120:
        raise _invalid("運算項目過多 / too many operations")
    if not any(isinstance(node, ast.Name) and node.id in FIELDS for node in nodes):
        raise _invalid("條件需要引用行情或交易日 / a price, volume or calendar input is required")
    warmup = _require(root, "boolean")
    if warmup > 1008:
        raise _invalid("所需歷史資料超過 1008 個交易日 / formula lookback exceeds 1008 sessions")
    return root, warmup


def canonical_expression(expr):
    """Return the reviewable formula obtained from the validated operator tree."""
    root, _ = _parse(expr)
    return ast.unparse(root)


def required_fields(expr):
    root, _ = _parse(expr)
    return {node.id for node in ast.walk(root) if isinstance(node, ast.Name) and node.id in FIELDS}


def expression_family_key(expr):
    root, _ = _parse(expr)
    for node in ast.walk(root):
        if isinstance(node, ast.Constant):
            node.value = 0
    return ast.unparse(root)


_ZH = {"open": "開市價", "high": "最高價", "low": "最低價", "close": "收市價", "volume": "成交量",
       "spy_close": "SPY 收市價", "weekday": "星期序號（週一為 1）"}
_EN = {"open": "open", "high": "high", "low": "low", "close": "close", "volume": "volume",
       "spy_close": "SPY close", "weekday": "weekday (Monday = 1)"}
_SYMBOL = {ast.Add: "+", ast.Sub: "−", ast.Mult: "×", ast.Div: "÷", ast.Gt: ">", ast.Lt: "<",
           ast.GtE: "≥", ast.LtE: "≤", ast.Eq: "=", ast.NotEq: "≠"}


def describe_expression(expr, output_language="zh-Hant"):
    root, _ = _parse(expr)
    en = output_language == "en"
    def describe(node):
        if isinstance(node, ast.Name):
            return (_EN if en else _ZH)[node.id]
        if isinstance(node, ast.Constant):
            return str(node.value)
        if isinstance(node, ast.UnaryOp):
            op = ("not " if en else "不符合") if isinstance(node.op, ast.Not) else ("−" if isinstance(node.op, ast.USub) else "+")
            return f"{op}({describe(node.operand)})"
        if isinstance(node, ast.BoolOp):
            op = (" and " if en else " 且 ") if isinstance(node.op, ast.And) else (" or " if en else " 或 ")
            return "(" + op.join(describe(child) for child in node.values) + ")"
        if isinstance(node, (ast.Compare, ast.BinOp)):
            op, right = ((node.ops[0], node.comparators[0]) if isinstance(node, ast.Compare) else (node.op, node.right))
            return f"({describe(node.left)} {_SYMBOL[type(op)]} {describe(right)})"
        f = node.func.id
        series = describe(node.args[0])
        if f in _CROSS:
            op = ("crosses above" if en else "上穿") if f == "cross_above" else ("crosses below" if en else "下穿")
            return f"({series} {op} {describe(node.args[1])})"
        n = node.args[1].value
        if f == "lag":
            return f"({series} from {n} sessions ago)" if en else f"（{n} 個交易日前的{series}）"
        if f == "all_true":
            return f"({series} true for {n} consecutive sessions)" if en else f"（{series} 連續 {n} 個交易日成立）"
        if f == "rsi":
            return f"Wilder RSI({series}, {n})"
        if f == "ema":
            return f"EMA({series}, {n})"
        label = {"highest": ("最高值", "maximum"), "lowest": ("最低值", "minimum"), "sma": ("平均值", "mean")}[f]
        return (f"({n}-session {label[1]} of {series}, including this bar)" if en
                else f"（{series}近 {n} 個交易日的{label[0]}，含當日）")
    return describe(root)


def _apply_to_values(operation, values):
    # Series are computed in batches. A fault belongs to one observation and
    # only becomes a run error if the final rule actually depends on it.
    for value in values:
        if isinstance(value, ValueError):
            return value
    return None if None in values else operation(*values)


def _boolean_value(parts, stop):
    # Keep the historical-window warm-up separate from short-circuit errors.
    for part in parts:
        if isinstance(part, ValueError):
            return part
        if part is stop:
            return None if None in parts else stop
    return None if None in parts else not stop


def _smoothed(values, n, *, rsi):
    """Seed EMA from the first n values or Wilder RSI from the first n changes."""
    count, mean, gain, loss, prev = 0, Decimal(0), Decimal(0), Decimal(0), None
    alpha = Decimal(2) / (n + 1)
    fault = None
    for x in values:
        # A missing operand during warm-up is not an observed zero. An error
        # cannot be dropped from the history of a recursive statistic.
        if isinstance(x, ValueError) and fault is None:
            fault = x
        if fault is not None or x is None:
            yield fault
            continue
        if rsi and prev is None:
            prev = x
            yield None
            continue
        count += 1
        if rsi:
            delta, prev = x - prev, x
            up, down = max(delta, Decimal(0)), max(-delta, Decimal(0))
            if count <= n:
                gain += up
                loss += down
                if count == n:
                    gain /= n
                    loss /= n
            else:
                gain = (gain * (n - 1) + up) / n
                loss = (loss * (n - 1) + down) / n
            mean = 100 * gain / (gain + loss) if gain + loss else Decimal(50)
        elif count <= n:
            mean += x
            if count == n:
                mean /= n
        else:
            mean += alpha * (x - mean)
        yield mean if count >= n else None


def evaluate_expression(expr, days, columns):
    """Evaluate the bounded operator tree over aligned, chronological daily bars."""
    root, warmup = _parse(expr)
    n = len(days)
    operands, checks, previous = {}, {}, {}

    def evaluate(node):
        label = ast.unparse(node)
        if label in operands:
            return operands[label]
        if label in checks:
            return checks[label]
        if isinstance(node, ast.Name):
            if node.id == "weekday":
                result = [Decimal(date.fromisoformat(day).isoweekday()) for day in days]
            else:
                values = columns.get(node.id)
                if (values is None or len(values) != n or
                        any(type(x) not in (int, float) or not math.isfinite(x) for x in values)):
                    raise ValueError(f"{node.id} 行情不完整 / incomplete price or volume series")
                result = [Decimal(str(value)) for value in values]
        elif isinstance(node, ast.Constant):
            return [Decimal(str(node.value))] * n
        elif isinstance(node, ast.UnaryOp):
            op = {ast.UAdd: operator.pos, ast.USub: operator.neg, ast.Not: operator.not_}[type(node.op)]
            result = [_apply_to_values(op, (x,)) for x in evaluate(node.operand)]
        elif isinstance(node, ast.BinOp):
            op = _ARITH[type(node.op)]
            result = []
            for day, left, right in zip(days, evaluate(node.left), evaluate(node.right)):
                if isinstance(left, ValueError) or isinstance(right, ValueError):
                    result.append(left if isinstance(left, ValueError) else right)
                    continue
                if left is None or right is None:
                    result.append(None)
                    continue
                if right == 0 and isinstance(node.op, ast.Div):
                    result.append(ValueError(f"{day} 除數為零 / division by zero in {label}"))
                    continue
                value = op(left, right)
                if abs(value) > _MAX_ABS:
                    value = ValueError(f"{day} 運算結果超出範圍 / value out of range in {label}")
                result.append(value)
        elif isinstance(node, ast.Compare):
            op = _COMP[type(node.ops[0])]
            result = [_apply_to_values(op, parts) for parts in zip(evaluate(node.left), evaluate(node.comparators[0]))]
        elif isinstance(node, ast.BoolOp):
            stop = isinstance(node.op, ast.Or)
            result = [_boolean_value(parts, stop) for parts in zip(*(evaluate(child) for child in node.values))]
        else:
            f = node.func.id
            left = evaluate(node.args[0])
            if f in _CROSS:
                right = evaluate(node.args[1])
                previous[ast.unparse(node.args[0])] = left
                previous[ast.unparse(node.args[1])] = right
                result = [None] if n else []
                def crossed(a, b, c, d):
                    return (a <= b and c > d) if f == "cross_above" else (a >= b and c < d)
                for values in zip(left, right, left[1:], right[1:]):
                    result.append(_apply_to_values(crossed, values))
            else:
                length = node.args[1].value
                if f == "lag":
                    result = [None] * min(length, n) + left[:max(0, n - length)]
                elif f in ("ema", "rsi"):
                    result = list(_smoothed(left, length, rsi=f == "rsi"))
                else:
                    op = {"highest": max, "lowest": min, "sma": lambda data: sum(data) / length, "all_true": all}[f]
                    def aggregate(*values):
                        return op(values)
                    result = [None] * min(length - 1, n)
                    for offset in range(length, n + 1):
                        window = left[offset - length:offset]
                        result.append(_apply_to_values(aggregate, window))
        kind, _ = _shape(node)
        (operands if kind == "number" else checks)[label] = result
        return result

    with localcontext() as context:
        context.prec = 40
        flags = evaluate(root)
    hits = {}
    for i, flag in enumerate(flags):
        if isinstance(flag, ValueError):
            raise flag
        if flag is True:
            details = {"expression": ast.unparse(root), "operands": {key: float(data[i]) for key, data in operands.items()
                                                                    if data[i] is not None and not isinstance(data[i], ValueError)},
                       "checks": {key: data[i] for key, data in checks.items() if type(data[i]) is bool}}
            if previous and i:
                details["previous_date"] = days[i - 1]
                details["previous_operands"] = {key: float(data[i-1]) for key, data in previous.items()
                                                if data[i-1] is not None and not isinstance(data[i-1], ValueError)}
            hits[days[i]] = details
    return warmup, hits
