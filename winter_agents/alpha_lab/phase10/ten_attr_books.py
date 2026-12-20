"""Reconcile the actual cash books with frozen same-signal equal-weight baskets.

All P&L components use starting equity as the denominator. The unit of timing
is a signal cohort, not a mark-to-market day. Daily NAV returns are separately
aligned and compounded. The candidate basket is a market proxy, not an index.
"""
from __future__ import annotations

import math

import numpy as np

from ..events import CLOCK
from .ten_attr_signal import mean, monthly


COMPONENTS = ("market", "timing", "holding", "selection", "unverified_gross", "cost")
MONEY = (*COMPONENTS, "screen", "within", "gross", "net", "notional", "verified_notional")


def _equal(x, y):
    if (not math.isfinite(x) or not math.isfinite(y)
            or not math.isclose(float(x), float(y), abs_tol=1e-8, rel_tol=1e-8)):
        raise ArithmeticError("持倉、成交或歸因金額與模擬帳本不符。")


class Market:
    """Same names throughout each trade. Never drop a name after observing its return."""
    def __init__(self, opening, active, passed, gross, horizon):
        self.opening, self.active, self.passed = opening, active, passed
        self.horizon = horizon
        self.schedule = [self._basket(gross[d], d) for d in range(len(gross))]
        self.average = mean(a for a, _ in self.schedule)
        self.cache = {}

    def _basket(self, moves, d):
        pool, screen = self.active[d], self.passed[d]
        if not pool.any() or not np.isfinite(moves[pool]).all():
            return None, None
        return float(moves[pool].mean()), float(moves[screen].mean()) if screen.any() else None

    def basket(self, d, finish):
        if finish == d + 1 + self.horizon:
            return self.schedule[d]
        # For delayed liquidation, keep the original members and change only
        # the exit observation. There is no reconstitution or forward fill.
        if (d, finish) not in self.cache:
            first, last = self.opening[d + 1], self.opening[finish]
            ok = np.isfinite(first) & (first > 0) & np.isfinite(last) & (last > 0)
            value = np.divide(last, first, out=np.full_like(first, np.nan), where=ok) - 1
            self.cache[d, finish] = self._basket(value, d)
        return self.cache[d, finish]


def _parts(trade, row, market, d, arm):
    """Attribute each partial sale using its share of actual pre-cost entry cash."""
    gross, net = float(trade["gross"]), float(trade["profit"])
    amount, fee = float(trade["paid_before_cost"]), float(trade["cost"])
    shares = float(trade["units"])
    if (not trade["matched"] or not amount > 0 or not shares > 0 or not fee >= 0
            or not trade["exits"] or int(trade["start"]) != (d + 1) * CLOCK):
        raise ValueError("歸因所用買入金額、時點或持倉數據不成立。")
    _equal(trade["proceeds"] - trade["paid"], net)
    _equal(amount + trade["buy_cost"], trade["paid"])
    _equal(gross - fee, net)
    _equal(sum(v["units"] for v in trade["exits"]), shares)
    _equal(sum(v["proceeds"] for v in trade["exits"]), trade["proceeds"])
    _equal(sum(v["cost"] for v in trade["exits"]) + trade["buy_cost"], fee)
    if int(trade["exits"][-1]["step"]) != int(trade["finish"]):
        raise ValueError("分批退出與最終清倉時點不一致。")
    scheduled = (d + 1 + market.horizon) * CLOCK
    if trade.get("scheduled_finish", scheduled) != scheduled:
        raise ValueError("預定持有期與歸因日曆不符。")
    base = market.schedule[d][0]
    row["trades"] += 1
    row["notional"] += amount
    row["cost"] += fee
    row["gross"] += gross
    row["net"] += net
    prior = scheduled - 1
    for sale in trade["exits"]:
        step = int(sale["step"])
        if (step <= prior or step % CLOCK or step >= len(market.opening) * CLOCK
                or sale["units"] <= 0 or sale["cost"] < 0):
            raise ValueError("歸因發現非預期的部分賣出或時鐘。")
        prior = step
        row["delayed_sales"] += int(step > scheduled)
        stake = amount * sale["units"] / shares
        contribution = sale["proceeds"] + sale["cost"] - stake
        actual, screen = market.basket(d, step // CLOCK)
        if base is None or actual is None or (arm != "B" and screen is None):
            row["unverified_sales"] += 1
            row["unverified_gross"] += contribution
            continue
        row["verified_notional"] += stake
        row["market"] += stake * market.average
        row["timing"] += stake * (base - market.average)
        row["holding"] += stake * (actual - base)
        row["selection"] += contribution - stake * actual
        row["screen"] += stake * (screen - actual) if arm != "B" else 0.
        row["within"] += contribution - stake * (screen if arm != "B" else actual)


def _tie(item):
    _equal(item["selection"], item["screen"] + item["within"])
    _equal(item["gross"], math.fsum(item[k] for k in COMPONENTS if k != "cost"))
    _equal(item["net"], item["gross"] - item["cost"])


def _summary(rows):
    ok = bool(rows and all(r["matched"] for r in rows))
    totals = {k: math.fsum(r[k] for r in rows) if ok else None for k in MONEY}
    returns = [r["nav_return"] for r in rows]
    if ok:
        _tie(totals)
    return dict(**totals, matched=ok, days=len(rows),
                nav_return=math.prod(1 + v for v in returns) - 1 if ok else None,
                exposure=mean(r["exposure"] for r in rows), cash=mean(r["cash"] for r in rows),
                cash_days=sum(r["exposure"] is not None and r["exposure"] <= 1e-12 for r in rows),
                unknown_days=sum(v is None for v in returns),
                trades=sum(r["trades"] for r in rows), delayed_sales=sum(r["delayed_sales"] for r in rows),
                unverified_sales=sum(r["unverified_sales"] for r in rows),
                unverified_days=sum(r["unverified_sales"] > 0 for r in rows),
                benchmark_days=sum(r["benchmark"] is not None for r in rows))


def summarize(arm, book, market, days, first):
    matched = bool(book["matched"])
    if len(book["daily"]) != len(days) - first:
        raise ValueError("歸因缺少完整的樣本外每日帳本。")
    rows, prior_nav = [], 1.
    for d, mark in enumerate(book["daily"], first):
        if mark["day"] != days[d] or mark["step"] != d * CLOCK + 99:
            raise ValueError("每日現金與暴露的收市時點不一致。")
        good = all(v is not None and math.isfinite(v) for v in (mark["nav"], mark["exposure"], mark["cash"]))
        if good:
            _equal(mark["cash"] + mark["exposure"], mark["nav"])
            good = mark["nav"] > 0
        if matched and (not good or mark["net"] is None or not math.isfinite(mark["net"])):
            raise ArithmeticError("帳本標示已結算但每日估值不完整。")
        if matched:
            _equal(mark["net"], mark["nav"] / prior_nav - 1)
            prior_nav = mark["nav"]
        rows.append(dict(day=days[d], matched=matched, benchmark=market.schedule[d][0],
                         exposure=float(mark["exposure"] / mark["nav"]) if good else None,
                         cash=float(mark["cash"] / mark["nav"]) if good else None,
                         nav_return=float(mark["net"]) if matched else None, trades=0,
                         delayed_sales=0, unverified_sales=0, **dict.fromkeys(MONEY, 0. if matched else None)))
    for trade in book["ledger"]:
        d = int(trade["clock"]) // CLOCK
        if not first <= d < len(days):
            raise ValueError("成交位於樣本外評估日期以外。")
        if matched:
            _parts(trade, rows[d - first], market, d, arm)
        else:
            rows[d - first]["trades"] += int(trade.get("matched", False))
    if matched:
        for row in rows:
            _tie(row)
    totals = _summary(rows)
    if matched:
        for key in ("trades", "net", "gross", "cost"):
            _equal(totals[key], book[key])
        _equal(totals["nav_return"], book["net"])
    return dict(**totals, complete=matched and not totals["unverified_sales"],
                unresolved=book.get("unresolved", 0), daily=rows, monthly=monthly(rows, _summary))


def paired(a, b):
    """Cash and NAV on identical dates, and selection at common deployed notional."""
    if [r["day"] for r in a["daily"]] != [r["day"] for r in b["daily"]]:
        raise ValueError("歸因的日期不可錯配。")
    ok = a["matched"] and b["matched"]
    delta = {k: a[k] - b[k] if ok else None for k in MONEY}
    selection, stake, spreads = [], [], []
    if ok:
        _tie(delta)
        for x, y in zip(a["daily"], b["daily"]):
            spreads.append(x["nav_return"] - y["nav_return"])
            if x["unverified_sales"] or y["unverified_sales"]:
                continue
            left, right = x["notional"], y["notional"]
            if min(left, right) > 0:
                selection.append(x["selection"] / left - y["selection"] / right)
                stake.append(min(left, right))
    return dict(**delta, matched=ok, complete=a["complete"] and b["complete"], days=a["days"],
                exposure=a["exposure"] - b["exposure"] if ok else None,
                cash=a["cash"] - b["cash"] if ok else None, mean_daily_excess=mean(spreads),
                common_signal_days=len(selection), common_selection_mean=mean(selection),
                common_selection=sum(x * y for x, y in zip(selection, stake)) if selection else None,
                common_notional=math.fsum(stake) if selection else None)
