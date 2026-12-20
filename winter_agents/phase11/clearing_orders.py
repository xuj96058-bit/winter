"""Cash reservations at the close and one aggregate order per name at the open."""
from __future__ import annotations

import math

from ..alpha_lab.phase10.ten_exec_cost import Liquidity, forward
from .clearing_lots import Lot, name, number, portions, quantity, stamp


class Auction(Liquidity):
    """Use Phase 10's exact single-instruction settlement on externally lagged inputs."""

    def __init__(self):
        self.rates = forward.settings()


class Orders:
    def submit(self, day, targets, reason="target"):
        """Replace the desired weights once, after this close. No implicit daily rebalance."""
        if self.day is None or day != self.day or self._submitted == day:
            raise ValueError("只能在當日收市後發出一次目標指令。")
        if (not isinstance(targets, dict) or not name(reason)
                or any(not name(s) or not number(w) or w > 1 for s, w in targets.items())
                or math.fsum(targets.values()) > 1. + 1e-12
                or sum(w > 0 for w in targets.values()) > self.max_names):
            raise ValueError("長倉目標、合計權重、倉位數或交易原因不符。")
        self._submitted = day
        free = max(0, self.max_names - len(self._lots))
        desired = []
        for s in sorted(set(targets) | set(self._lots)):
            lots = self._lots.get(s, [])
            held = quantity(lots)
            price = self._marks.get(s, 0.)
            target = float(targets.get(s, 0.)) * self.nav
            delta = target - held * price
            # Only an explicit new mandate may cancel outstanding partial sales.
            for lot in lots:
                lot.sell = 0.
                lot.retry = False
            if lots and (not target or delta < -1e-8):
                left = held if not target else min(held, -delta / price)
                for lot in lots:
                    lot.sell = lot.units if not target else min(lot.units, max(0., left))
                    lot.signal, lot.reason = day, reason
                    left -= lot.sell
            elif delta > 1e-8:
                desired.append((s, delta))
        cash_needed = 0.
        for s, amount in sorted(desired, key=lambda x: (-x[1], x[0])):
            why = ""
            if not self.valid:
                why = "unverified_account"
            elif s not in self._lots:
                if not free:
                    why = "no_slot"
                else:
                    free -= 1
            if not why:
                cash_needed += amount
            self._buys[s] = dict(signal_day=day, reason=reason, original_budget=amount,
                                 blocked=why, budget=0.)
        factor = min(1., self.cash / cash_needed) if cash_needed else 0.
        for item in self._buys.values():
            if not item["blocked"]:
                item["budget"] = item["original_budget"] * factor
                if item["budget"] < 1e-8:
                    item["blocked"] = "no_cash"
        self._targets.append(dict(day=day, reason=reason, nav=self.nav, cash=self.cash,
                                  weights={s: float(x) for s, x in targets.items()},
                                  reserved=math.fsum(x["budget"] for x in self._buys.values())))

    def _fill(self, s, quote, signal, reason, *, sell=0., budget=0., requested=0.,
              retry=False, blocked=""):
        opening = quote.get("open")
        history = quote.get("history_day")
        adv, sigma, spread = (quote.get(k) for k in ("dollar_adv", "sigma", "spread_bps"))
        side = "sell" if sell else "buy"
        entry = dict(day=self.day, signal_day=signal, symbol=s, side=side, reason=reason,
                     budget=budget, original_budget=requested, retry=retry, history_day=history,
                     opening_price=float(opening) if number(opening, positive=True) else None)
        if not blocked:
            blocked = self._status.get(s, "")
        if not blocked:
            if entry["opening_price"] is None:
                blocked = "missing_exit" if sell else "missing_entry"
            elif (not stamp(history) or history >= self.day or not number(adv, positive=True)
                  or not number(sigma) or not number(spread)):
                blocked = "missing_liquidity"
            elif sell and sell * opening < 1e-8:
                blocked = "below_precision"
            if blocked:
                self._issue(blocked, s)
        if blocked:
            entry.update(requested=-sell if sell else None, filled=0., reasons=[blocked],
                         notional=0., cost=0., fees={}, cap=None)
        else:
            leg = self._auction.settle(self.scenario, float(opening), budget, sell,
                                       (float(adv), float(sigma), float(spread)), 0.)
            if not sell and budget + 1.e-8 < requested:
                leg["reasons"].append("cash_limited")
            entry.update(leg)
            entry.update(notional=abs(leg["filled"]) * float(opening),
                         cost=math.fsum(leg["fees"].values()))
            if not entry["filled"] or (sell and entry["cost"] > entry["notional"]):
                raise ArithmeticError("成交數量或賣出費用不合規。")
        self._orders.append(entry)
        return entry

    def _sell(self, s, quote):
        lots = self._lots[s]
        pending = [lot for lot in lots if lot.sell]
        if not pending:
            return False
        eligible = [x for x in pending if x.tradable is not None and x.tradable <= self.day]
        if not eligible:
            # No broker delivery date implies no authority to release the shares.
            # Do not reserve inferred cash or invent a future trade date.
            if any(not lot.retry for lot in pending):
                self._fill(s, quote, pending[0].signal, pending[0].reason,
                           sell=math.fsum(x.sell for x in pending), blocked="delivery_pending")
                for lot in pending:
                    lot.retry = True
            return True
        request = math.fsum(x.sell for x in eligible)
        row = self._fill(s, quote, min(x.signal for x in eligible), eligible[0].reason,
                         sell=request, retry=any(x.retry for x in eligible))
        if not row["filled"]:
            # A missing auction cannot be replaced by the next observable one.
            for lot in eligible:
                lot.sell = 0.
            return True
        filled = -row["filled"]
        self.cash += row["notional"] - row["cost"]
        taken, left = [], filled
        for lot in eligible:
            size = lot.sell if filled == request else min(lot.sell, left)
            if size > 0:
                taken.append((lot, size))
                left = max(0., left-size)
        charges = portions(row["cost"], [q for _, q in taken])
        for (lot, size), fee in zip(taken, charges):
            self._closed.append(lot.close(s, self.day, self._index, size, size * row["opening_price"],
                                          fee, lot.reason))
        for lot in eligible:
            lot.retry = bool(lot.sell)
        row["remaining"] = math.fsum(lot.sell for lot in eligible)
        self._lots[s] = [x for x in lots if x.units > 0.]
        if not self._lots[s]:
            del self._lots[s]
        return True

    def _trade(self, quotes, prior_cash):
        occupied = set(self._lots)
        sales = set()
        for s in sorted(occupied):
            if self._sell(s, quotes.get(s, {})):
                sales.add(s)
        paid = 0.
        for s, item in self._buys.items():
            blocked = item["blocked"]
            if s in sales:
                blocked = "sale_pending"
            elif s not in occupied and len(occupied) >= self.max_names:
                blocked = "no_slot"
            row = self._fill(s, quotes.get(s, {}), item["signal_day"], item["reason"],
                             budget=item["budget"], requested=item["original_budget"], blocked=blocked)
            if not row["filled"]:
                continue
            amount = row["notional"] + row["cost"]
            self.cash -= amount
            paid += amount
            self._lots.setdefault(s, []).append(Lot(s, self.day, self._index, row["filled"], amount))
            self._marks.setdefault(s, row["opening_price"])
            occupied.add(s)
        self._buys.clear()
        if paid > prior_cash + 1e-7 or self.cash < -1e-7 or len(self._lots) > self.max_names:
            raise ArithmeticError("開盤重用了未到帳資金、賣款或持倉名額。")
        self.cash = max(0., self.cash)
