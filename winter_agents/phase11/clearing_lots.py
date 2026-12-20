"""Private lot mechanics for the daily cash account. Monetary amounts are USD."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math
from numbers import Real


def number(value, *, positive=False):
    return (isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)
            and (value > 0 if positive else value >= 0))


def stamp(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def name(value):
    return isinstance(value, str) and 0 < len(value) <= 64 and value == value.strip()


def quantity(lots):
    return math.fsum(x.units for x in lots)


@dataclass
class Lot:
    """Unamortised entry cost follows each lot, including through stock conversions."""
    origin: str
    opened: str
    session: int
    units: float
    paid: float
    income: float = 0.
    sell: float = 0.
    signal: str = ""
    reason: str = ""
    retry: bool = False
    tradable: str | None = ""

    def resize(self, factor):
        self.units *= factor
        self.sell *= factor

    def close(self, symbol, day, session, units, gross, fees, reason, *, event_id=None):
        if not 0 < units <= self.units:
            raise ArithmeticError("退出股數超出原批次。")
        fraction = units / self.units
        principal, earned = self.paid * fraction, self.income * fraction
        self.paid -= principal
        self.income -= earned
        self.units -= units
        self.sell = max(0., self.sell - units)
        proceeds = gross - fees
        return dict(symbol=symbol, origin=self.origin, entry_day=self.opened, exit_day=day,
                    holding_days=session-self.session, units=units, paid=principal,
                    proceeds=proceeds, income=earned, sell_cost=fees, reason=reason,
                    profit=proceeds+earned-principal, event_id=event_id)


def portions(total, sizes):
    """Split a USD amount pro rata, allocating the numeric tail to the last lot."""
    remaining = total
    size = math.fsum(sizes)
    for i, amount in enumerate(sizes):
        part = remaining if i == len(sizes)-1 else min(remaining, total * (amount / size))
        remaining -= part
        yield part


def check_day(prior, marks, lots, orders, entries, cash, due, nav, realized, capital):
    """Independently rebuild cash, rights, quantities, P&L and total lot economics."""
    old_units, old_marks, old_cash, old_due, old_nav = prior
    units = old_units.copy()
    credit = released = fees = traded = 0.
    predicted_cash = old_cash
    # A sold/converted name needs no closing quote. Its mark terms cancel out.
    gross = math.fsum(q * (marks.get(s, 0.) - old_marks[s]) for s, q in old_units.items())
    for event in entries:
        credit += event.get("accrued", 0.)
        released += event.get("released", 0.)
        for symbol, delta in event.get("quantity_change", {}).items():
            units[symbol] = units.get(symbol, 0.) + delta
            gross += delta * marks.get(symbol, 0.)
    for row in orders:
        q = row["filled"]
        if not q:
            continue
        symbol = row["symbol"]
        units[symbol] = units.get(symbol, 0.) + q
        price = row["opening_price"]
        value = q * price
        charge = math.fsum(row["fees"].values())
        if (abs(abs(value) - row["notional"]) > 1e-7 or abs(row["cost"] - charge) > 1e-7
                or abs(q) > row["cap"] or (q > 0 and value + charge > row["budget"] + 1e-7)):
            raise ArithmeticError("成交價格、費用、容量或預留資金不一致。")
        gross += q * (marks.get(symbol, 0.) - price)
        predicted_cash -= value + charge
        traded += abs(value)
        fees += charge
    residual = 0.
    for s in units.keys() | lots.keys():
        booked = quantity(lots.get(s, ()))
        delta = abs(booked - units.get(s, 0.))
        if delta > max(1e-10, 1e-12 * max(booked, old_units.get(s, 0.))):
            raise ArithmeticError("持倉與逐筆股數變化不一致。")
        residual = max(residual, delta * marks.get(s, 0.))
    unrealized = math.fsum(x.units * marks[s] + x.income - x.paid
                           for s, positions in lots.items() for x in positions)
    pnl = math.fsum((gross, credit, -fees))
    error = max(residual, abs(cash - (predicted_cash + released)),
                abs(due - (old_due + credit - released)),
                abs(nav - (old_nav + pnl)), abs(nav - (capital + realized + unrealized)))
    if not math.isfinite(error) or error > max(1e-7, 1e-10 * max(capital, nav)):
        raise ArithmeticError("現金、應收款、持倉及實現損益無法獨立對帳。")
    return dict(audit_error=error, cost=fees, turnover=traded, gross_pnl=gross+credit,
                pnl=pnl, realized=realized, unrealized=unrealized,
                accrued=credit, released=released)
