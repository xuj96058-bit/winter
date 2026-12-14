"""Deterministic, same-index ETF scenarios. No prices, products or trading APIs."""
from __future__ import annotations

from decimal import Context, Decimal, DecimalException, Inexact, Underflow, localcontext
import re


_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_HUNDRED = Decimal(100)


def _values(items, field):
    if not isinstance(items, (list, tuple)) or not items:
        raise ValueError(f"{field} must be a nonempty list or tuple")
    result = []
    for index, item in enumerate(items):
        if type(item) in (int, float, Decimal):
            value = item if isinstance(item, Decimal) else Decimal(str(item))
        elif isinstance(item, str) and _NUMBER.fullmatch(item.strip()):
            value = Decimal(item.strip())
        else:
            raise ValueError(f"{field}[{index}] must be a decimal number")
        if not value.is_finite():
            raise ValueError(f"{field}[{index}] must be finite")
        result.append(value)
    return result


def _compound(path, multiple, name):
    value = Decimal(1)
    for day, move in enumerate(path, 1):
        # Check each day before compounding. A later rebound cannot repair a wipeout.
        with localcontext() as check:
            check.traps[Inexact] = True
            change = move * multiple
            if change <= -_HUNDRED:
                raise ValueError(f"{name} loses 100% or more on day {day}")
            factor = 1 + change / _HUNDRED
        value *= factor
    return (value - 1) * _HUNDRED


def calculate(weights_pct, daily_multiples, returns_pct) -> dict[str, Decimal | list[Decimal]]:
    """Calculate opening exposure and cumulative percentage returns.

    Inputs are long-only initial fund weights in percent, signed daily target
    multiples and a common index path in percent (e.g. -10 is a 10% loss).
    Funds reset leverage daily. The portfolio never rebalances between funds,
    its remaining cash earns zero, and there are no costs or tracking errors.
    The two per-fund lists follow input order. Spreads are percentage points.
    """
    try:
        # Make the result independent of a caller's ambient decimal precision.
        with localcontext(Context(prec=64)) as ctx:
            ctx.traps[Underflow] = True
            weights = _values(weights_pct, "weights_pct")
            multiples = _values(daily_multiples, "daily_multiples")
            path = _values(returns_pct, "returns_pct")
            if len(weights) != len(multiples):
                raise ValueError("provide one daily multiple per fund")
            if any(m == 0 for m in multiples):
                raise ValueError("daily multiples must be nonzero")
            with localcontext() as check:
                check.traps[Inexact] = True
                if any(w < 0 for w in weights) or sum(weights) > _HUNDRED:
                    raise ValueError("weights must be nonnegative and total at most 100%")
                exposures = [w * m for w, m in zip(weights, multiples)]
                net, gross = sum(exposures), sum(abs(x) for x in exposures)
            index = _compound(path, Decimal(1), "index")
            funds = [_compound(path, m, f"fund {i}") for i, m in enumerate(multiples, 1)]
            return {
                "net_pct": net,
                "gross_pct": gross,
                "index_pct": index,
                "funds_pct": funds,
                "portfolio_pct": sum(w * r for w, r in zip(weights, funds)) / _HUNDRED,
                "spread_pp": [r - index for r in funds],
            }
    except DecimalException as exc:
        raise ValueError("scenario exceeds supported decimal range or precision") from exc
