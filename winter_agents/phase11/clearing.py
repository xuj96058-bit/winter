"""Auditable daily history of a long-only, fractional USD cash account.

advance() observes the day's rights, executes previously reserved orders, and
marks inventory. submit() optionally fixes the next opening mandate. Dates are
ISO exchange sessions. Providers certify the price basis, lagged liquidity and
the provenance of actions. This module has no live order or data connection.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import math

from ..alpha_lab.phase10.ten_exec_cost import CHARGES
from .clearing_actions import Actions, ordered
from .clearing_lots import check_day, name, number, quantity, stamp
from .clearing_orders import Auction, Orders


class Account(Actions, Orders):
    """One independent chronological account. Amounts are USD except summary ratios.

    Common action keys are id, symbol, kind, effective, known_on, confirmed,
    source and (for a same-day announcement) before_open. Supplied cash is per
    legal old share. Payable rights use available_on. Exchange requires successor,
    ratio and a separate tradable_on for sale eligibility. The successor defaults
    to raw basis. For adjusted prices unit_factor = raw / adjusted, so legal
    shares = booked units / prior closing factor. No current closing conversion
    is available at the opening auction.
    """

    def __init__(self, capital=100_000., scenario="base", basis="adjusted", max_names=10):
        if (not number(capital, positive=True) or scenario not in ("base", "double", "thin")
                or basis not in ("adjusted", "raw") or type(max_names) is not int or max_names < 1):
            raise ValueError("起始本金、成交情境、計價基準或名額不正確。")
        self.capital = self.nav = self.cash = self._peak = float(capital)
        self.max_names, self.basis, self.scenario = max_names, basis, scenario
        self._auction = Auction()
        self._index = -1
        self.valid = True
        self.day = self._first_gap = self._submitted = None
        self._drawdown = self._max_drawdown = self._realized = 0.
        self._seen = set()
        self._status, self._lots, self._marks, self._basis, self._factors = {}, {}, {}, {}, {}
        self._last_factors = {}
        self._buys = {}
        self._dues, self._events, self._orders, self._closed, self._daily, self._targets = [], [], [], [], [], []
        self._issues = []

    def _issue(self, reason, symbol):
        self.valid = False
        if self._first_gap is None:
            self._first_gap = self.day
        self._issues.append(dict(reason=reason, symbol=symbol))

    def _quantities(self):
        return {s: quantity(lots) for s, lots in self._lots.items()}

    def _due(self):
        return math.fsum(right["amount"] for right in self._dues)

    def _mark(self, quotes):
        self._marks = {s: self._marks[s] for s in self._lots}
        for s in self._lots:
            close = quotes.get(s, {}).get("close")
            blocked = self._status.get(s)
            if blocked and blocked != "halt":
                self._issue("frozen_position", s)
            elif number(close, positive=True):
                self._marks[s] = float(close)
            else:
                self._issue("missing_close", s)
        # Snapshot only at the close. Never infer a missing legal-share
        # conversion from a later mark, or carry an unverified stale factor.
        self._factors = {s: float(q["unit_factor"]) for s, q in quotes.items()
                         if number(q.get("close"), positive=True) and number(q.get("unit_factor"), positive=True)}
        # Only a documented final trading day may bridge a subsequent suspension.
        # A missing closing conversion on that day deliberately invalidates it.
        self._last_factors = {
            s: ((self.day, self._factors.get(s)) if number(quotes.get(s, {}).get("close"), positive=True)
                else self._last_factors.get(s, (None, None)))
            for s in self._lots
        }

    def advance(self, day, quotes, actions=()):
        if not stamp(day) or (self.day is not None and day <= self.day):
            raise ValueError("交易日必須按時間先後且不可重複。")
        if not isinstance(quotes, dict) or any(not name(s) or not isinstance(q, dict)
                                               for s, q in quotes.items()):
            raise ValueError("行情必須按代號逐一提供。")
        batch = ordered(actions, day, self._seen)
        prior = self._quantities(), self._marks.copy(), self.cash, self._due(), self.nav
        old_nav = self.nav
        index, event_index, closed_index = len(self._orders), len(self._events), len(self._closed)
        self.day, self._issues = day, []
        self._index += 1
        for action in batch:
            self._apply(action)
        self._release()
        self._trade(quotes, prior[2])
        self._mark(quotes)
        positions = self._quantities()
        values = {s: q * self._marks[s] for s, q in positions.items()}
        exposure = math.fsum(values.values())
        due = self._due()
        self.nav = math.fsum((self.cash, due, exposure))
        if not number(self.nav) or not number(self.cash):
            raise ArithmeticError("無法核算日終資產或現金。")
        self._realized += math.fsum(t["profit"] for t in self._closed[closed_index:])
        account = check_day(prior, self._marks, self._lots, self._orders[index:],
                            self._events[event_index:], self.cash, due, self.nav,
                            self._realized, self.capital)
        if self.valid:
            self._peak = max(self._peak, self.nav)
            self._drawdown = max(0., 1. - self.nav/self._peak)
            self._max_drawdown = max(self._max_drawdown, self._drawdown)
        ret = (self.nav/old_nav - 1. if old_nav else 0.) if self.valid else None
        ages = {s: self._index - min(lot.session for lot in lots) + 1 for s, lots in self._lots.items()}
        weights = {s: value / self.nav for s, value in values.items() if value > 0.}
        row = dict(day=day, nav=self.nav, cash=self.cash, receivable=due, exposure=exposure,
                   positions=positions, marks=self._marks.copy(), weights=weights, ages=ages,
                   valid=self.valid, first_gap=self._first_gap, issues=self._issues, net=ret,
                   drawdown=self._drawdown, drawdown_verified=self.valid, **account)
        self._daily.append(row)
        return deepcopy(row)

    def report(self):
        """Only a complete cash-to-cash path supplies end-of-study performance."""
        unresolved = len(self._lots) + len(self._dues)
        matched = bool(self._daily and self.valid and not unresolved and not self._buys)
        fees = {k: math.fsum(r["fees"].get(k, 0.) for r in self._orders) for k in CHARGES}
        cost = math.fsum(fees.values())
        traded = math.fsum(r["turnover"] for r in self._daily)
        failures = Counter(r["reason"] for day in self._daily for r in day["issues"])
        rejected = Counter(r["reasons"][0] for r in self._orders if not r["filled"])
        summary = dict(
            scenario=self.scenario, basis=self.basis, capital=self.capital, days=len(self._daily),
            first_gap=self._first_gap, valid=self.valid, matched=matched, unresolved=unresolved,
            holdings=len(self._lots), pending_rights=len(self._dues), pending_buys=len(self._buys),
            receivable=self._due(), cash=self.cash, unresolved_symbols=sorted(self._lots),
            net=self.nav/self.capital - 1. if matched else None,
            gross=(self.nav + cost)/self.capital - 1. if matched else None,
            drawdown=self._max_drawdown if matched else None,
            turnover=traded/self.capital, turnover_usd=traded, cost=cost/self.capital, cost_usd=cost,
            fees=fees, trades=len(self._closed), fills=sum(bool(x["filled"]) for x in self._orders),
            capacity_hits=sum("capacity" in x["reasons"] for x in self._orders),
            sale_retries=sum(x["retry"] for x in self._orders if x["side"] == "sell"),
            max_audit_error=max((r["audit_error"] for r in self._daily), default=0.),
            issues=dict(failures), rejected=dict(rejected), research_only=True,
            execution_authorized=False, opening_cash_reuse=False, opening_slot_reuse=False)
        return deepcopy(dict(daily=self._daily, orders=self._orders, events=self._events,
                             targets=self._targets, closed=self._closed, receivables=self._dues,
                             summary=summary))
