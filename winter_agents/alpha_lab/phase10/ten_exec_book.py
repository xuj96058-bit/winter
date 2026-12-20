"""Single-pass daily cash and inventory journal for Phase 10.

The selection clock precedes the auction. The same pre-auction snapshot
governs *both* cash and vacant slots, including on partial-sale retry days.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import math

import numpy as np

from .. import events as calendar, regimes, replay
from ..events import CLOCK
from ..protocol import digest
from .ten_exec_cost import CAPITAL, CHARGES, Liquidity, forward, valid


def _group(ids, days):
    out = defaultdict(list)
    for i in ids:
        out[int(days[i])].append(int(i))
    return dict(out)


class Market:
    """Only pre-auction information can enter the order set."""

    def __init__(self, events, panel, folds, witness, cfg):
        if cfg["mode"] != "daily":
            raise ValueError("Phase 10 成交重播只接受日線。")
        days, _ = calendar._validate(panel)
        self.tape = tape = replay.Tape(events, panel, folds, witness, cfg)
        self.days = [d.date().isoformat() for d in days]
        self.symbols = tuple(map(str, tape.names))
        self.liquidity = Liquidity(panel, days)
        self.cfg = cfg
        self.policy = cfg.get("policy", "standard")
        self.cooling = self.policy in ("buffer", "combined")
        self.cooldown = regimes.cooldown(cfg) if self.cooling else 0
        self.slot_limit = int(cfg["top_k"])
        self.weight = min(.20, 1. / self.slot_limit)
        self.entry_day = tape.step // CLOCK
        if (not np.array_equal(events.day.to_numpy(), days.to_numpy()[tape.clock // CLOCK])
                or np.any(tape.clock % CLOCK != 80)
                or np.any(tape.step != tape.clock + 20)
                or np.any(tape.end != tape.step + int(cfg["horizon"]) * CLOCK)
                or events.duplicated(["clock", "symbol"]).any()):
            raise ValueError("日線訊號、下單或預定離場時點未對齊。")
        ok = tape.active & ~tape.diagnostic & (tape.fold > 0) & (tape.end < len(days) * CLOCK)
        if self.policy in ("regime", "combined"):
            ok &= tape.states[tape.clock // CLOCK] < regimes.WEAK_STRESS
        self.pool = _group(np.flatnonzero(ok), self.entry_day)
        # History for a day d auction ends strictly at the day d-1 decision.
        # Neither the auction price nor same-day volume is consulted here.
        liq = self.liquidity
        known = (np.isfinite(liq.adv) & (liq.adv > 0) & np.isfinite(liq.sigma)
                 & (liq.sigma >= 0) & np.isfinite(liq.spread) & (liq.spread > 0))
        self.known = np.zeros(len(events), dtype=bool)
        self.known[ok] = known[self.entry_day[ok], tape.codes[ok]]
        self.history_excluded = int(np.count_nonzero(ok & ~self.known))
        self.history_eligible = int(np.count_nonzero(self.known))

    def offers(self, scores, variant):
        ids = self.tape.offers(scores, False, False, method=variant, policy=self.policy)
        return _group(ids[self.known[ids]], self.entry_day)


@dataclass
class Position:
    remaining: float
    mark: float
    due: int | None
    trade: dict


class Account:
    """Dollar accounting internally. Exports use fractions of starting capital."""

    def __init__(self, market, variant, scenario, *, frozen=None, compact=False):
        self.market = market
        self.variant = variant
        self.scenario = scenario
        self.compact = compact
        self.delay = int(forward.SCENARIOS.get(scenario, {}).get("delay", 0))
        self.capital = CAPITAL * forward.SCENARIOS.get(scenario, {}).get("scale", 1.)
        self.cash = self.nav = self.capital
        self.minimum_cash = self.capital
        self.positions = {}
        self.cooloff = {}
        self.frozen = frozen is not None
        self.decisions = [] if frozen is None else list(frozen)
        self.schedule = defaultdict(list)
        self.boundary = 0
        if self.frozen:
            for intent in self.decisions:
                if intent["scheduled_finish"] // CLOCK + self.delay < len(market.days):
                    self.schedule[intent["start"] // CLOCK + self.delay].append(intent)
                else:
                    self.boundary += 1
        self.slots, self.orders, self.ledger, self.daily = {}, [], [], []
        self.rejects = Counter()
        self.stale = self.quality = self.no_price = self.no_history = 0
        self.peak_positions = self.capacity_hits = self.retries = 0
        self.requested = self.turnover = self.audit = 0.
        self.charges = dict.fromkeys(CHARGES, 0.)
        if scenario == "fixed":
            self.charges["fixed"] = 0.

    def _decision(self, i, budget):
        tape = self.market.tape
        return dict(event=i, symbol=self.market.symbols[tape.codes[i]], clock=int(tape.clock[i]),
                    start=int(tape.step[i]), scheduled_finish=int(tape.end[i]), budget=budget)

    def _reserve(self, day, ranked):
        """Freeze all reservations before seeing any opening price or same-time sale."""
        market = self.market
        codes = market.tape.codes
        cash, nav = self.cash / self.capital, self.nav / self.capital
        occupied = set(self.positions)
        blocked = {s for s, until in self.cooloff.items() if day <= until}
        free = market.slot_limit - len(occupied)
        maximum = nav * market.weight
        slot = None
        if not self.frozen:
            candidates = market.pool.get(day, ())
            if not candidates:
                return [], None
            chosen = []
            if free and cash > 1e-10:
                for i in ranked.get(day, ()):
                    if codes[i] not in occupied and codes[i] not in blocked:
                        chosen.append(i)
                        if len(chosen) == free:
                            break
            if not self.compact:
                slot = dict(cash=cash, nav=nav, free=free,
                            occupied=tuple(market.symbols[s] for s in sorted(occupied)),
                            blocked=tuple(market.symbols[s] for s in sorted(blocked)),
                            eligible=tuple(candidates),
                            history_excluded=tuple(i for i in candidates if not market.known[i]),
                            available=tuple(i for i in candidates if market.known[i]
                                            and codes[i] not in occupied and codes[i] not in blocked),
                            intents=tuple(chosen), filled=[], missing=[])
                self.slots[int(market.tape.clock[candidates[0]])] = slot
            budget = min(cash / len(chosen), maximum) if chosen else 0.
            instructions = [self._decision(i, budget) for i in chosen]
            self.decisions.extend(instructions)
            return [(x, budget, "") for x in instructions], slot

        instructions = self.schedule.get(day, ())
        if not instructions:
            return [], None
        # Frozen runs can only shrink the prespecified amounts. No redistribution
        # to a substitute or resizing after discovering a missing price.
        limits = [min(x["budget"], maximum) for x in instructions]
        factor = min(1., cash / sum(limits)) if sum(limits) > 0 else 0.
        result = []
        for x, ceiling in zip(instructions, limits):
            code = codes[x["event"]]
            amount = ceiling * factor
            if code in occupied or free == 0:
                reason = "occupied"
            elif code in blocked:
                reason = "cooldown"
            elif amount <= 1e-10:
                reason = "cash"
            else:
                free -= 1
                reason = ""
            result.append((x, 0. if reason else amount, reason))
        return result, None

    def _leg(self, day, event, side, mark, *, budget=0., units=0., blocked="", original=0.):
        """One attempted order, including rejected and unpriced orders."""
        market = self.market
        code = int(market.tape.codes[event])
        row = dict(event=event, clock=int(market.tape.clock[event]), step=day * CLOCK,
                   day=market.days[day], as_of=market.days[day-1], symbol=market.symbols[code],
                   side=side, budget=budget, original_budget=original, conversion=None)
        self.orders.append(row)
        history = market.liquidity.history(day, code)
        if not blocked:
            reference = float(market.tape.opens[day, code])
            if not valid(mark) or not valid(reference):
                blocked = "missing_entry" if side == "buy" else "missing_exit"
                self.no_price += 1
            elif not math.isclose(mark, reference, rel_tol=1e-9, abs_tol=1e-10):
                blocked = "price_basis_mismatch"
                self.quality += 1
            elif self.scenario != "fixed" and history is None:
                blocked = "missing_liquidity"
                self.no_history += 1
            elif side == "sell" and units * mark < 1e-8:
                blocked = "below_precision"
        if blocked:
            self.rejects[blocked] += 1
            row.update(requested=None, filled=0., reasons=[blocked], notional=0., cost=0.,
                       opening_price=mark if valid(mark) else None, fees={})
            return None
        result = market.liquidity.settle(self.scenario, mark, budget * self.capital,
                                         units, history, market.cfg["cost_bps"])
        if budget and budget < original - 1e-12:
            result["reasons"].append("budget_reduced")
        if "capacity" in result["reasons"]:
            self.capacity_hits += 1
        row.update(result)
        row["fees"] = {k: v / self.capital for k, v in result["fees"].items()}
        row["cost"] = sum(row["fees"].values())
        row["notional"] = abs(row["filled"]) * mark / self.capital
        self.requested += abs(row["requested"]) * mark / self.capital
        self.turnover += row["notional"]
        for k, v in row["fees"].items():
            self.charges[k] += v
        if side == "buy" and row["notional"] + row["cost"] > budget + 1e-12:
            raise ArithmeticError("成交金額超過委託時的含費現金預留。")
        return row

    def _buy(self, day, intent, budget, blocked):
        tape = self.market.tape
        i = intent["event"]
        code = int(tape.codes[i])
        mark = float(tape.delayed[i] if self.delay else tape.entry[i])
        leg = self._leg(day, i, "buy", mark, budget=budget, original=intent["budget"], blocked=blocked)
        if leg is None:
            return False
        if code in self.positions or leg["filled"] <= 0.:
            raise ArithmeticError("買入違反單股持倉或成交股數限制。")
        paid = leg["notional"] + leg["cost"]
        self.cash -= paid * self.capital
        # Quality information is a post-trade audit only. Never veto an order,
        # adjust its size, or select the next name based on future observations.
        bad = bool(tape.quality[i] or (self.delay and tape.delay_quality[i]))
        self.quality += int(bad)
        due = intent["scheduled_finish"] // CLOCK + self.delay
        trade = dict(event=i, symbol=intent["symbol"], clock=intent["clock"], start=day * CLOCK,
                     scheduled_finish=due * CLOCK, finish=None, exit_delayed=False,
                     units=leg["filled"], entry=mark, paid_before_cost=leg["notional"],
                     buy_cost=leg["cost"], paid=paid, proceeds=None, cost=leg["cost"],
                     gross=None, profit=None, exits=[], matched=False, quality_issue=bad)
        self.ledger.append(trade)
        self.positions[code] = Position(leg["filled"], mark, due, trade)
        return True

    def _sell(self, day):
        """Release actual sale proceeds only. Never assume the balance was liquidated."""
        tape = self.market.tape
        gross = 0.
        for code, pos in list(self.positions.items()):
            if pos.due != day:
                continue
            trade = pos.trade
            i = trade["event"]
            late = day * CLOCK > trade["scheduled_finish"]
            if late:
                self.retries += 1
            mark = float(tape.opens[day, code] if late or self.delay else tape.exit[i])
            leg = self._leg(day, i, "sell", mark, units=pos.remaining)
            if leg is None:
                pos.due = None
                trade["quality_issue"] = True
                continue
            qty = -leg["filled"]
            if not 0 < qty <= pos.remaining:
                raise ArithmeticError("沽售超出可用持倉。")
            proceeds = leg["notional"] - leg["cost"]
            self.cash += proceeds * self.capital
            gross += qty * (mark - pos.mark)
            trade["cost"] += leg["cost"]
            trade["exits"].append(dict(step=day * CLOCK, units=qty, price=mark,
                                       cost=leg["cost"], proceeds=proceeds))
            pos.remaining -= qty
            if pos.remaining > 0.:
                trade["exit_delayed"] = True
                pos.due = day + 1
                continue
            trade["finish"] = day * CLOCK
            trade["proceeds"] = sum(x["proceeds"] for x in trade["exits"])
            trade["profit"] = trade["proceeds"] - trade["paid"]
            trade["gross"] = trade["profit"] + trade["cost"]
            trade["matched"] = not trade["quality_issue"]
            del self.positions[code]
            if self.market.cooling:
                self.cooloff[code] = day + self.market.cooldown
        return gross

    def _mark(self, day, gross, order_start):
        """Independent mark-to-market P&L check against cash plus inventory."""
        exposure = 0.
        for code, pos in self.positions.items():
            close = float(self.market.tape.close[day, code])
            if not valid(close):
                self.stale += 1
                pos.trade["quality_issue"] = True
            elif pos.due is not None:
                gross += pos.remaining * (close - pos.mark)
                pos.mark = close
            exposure += pos.remaining * pos.mark
        legs = self.orders[order_start:]
        fees = sum(x["cost"] for x in legs)
        turnover = sum(x["notional"] for x in legs)
        self.peak_positions = max(self.peak_positions, len(self.positions))
        if self.cash < -1e-7 or len(self.positions) > self.market.slot_limit:
            raise ArithmeticError("未結算賣款或倉位被提前重用。")
        self.cash = max(0., self.cash)
        self.minimum_cash = min(self.minimum_cash, self.cash)
        nav = self.cash + exposure
        error = abs(nav - self.nav - gross + fees * self.capital) / self.capital
        if not valid(nav) or error > 1e-10:
            raise ArithmeticError("收市權益、逐筆毛損益和成本無法對帳。")
        self.audit = max(self.audit, error)
        self.daily.append(dict(day=self.market.days[day], index=day, step=day * CLOCK + 99,
                               cash=self.cash / self.capital, exposure=exposure / self.capital,
                               nav=nav / self.capital, cost=fees, turnover=turnover,
                               positions=len(self.positions), gross=gross / self.capital,
                               net=nav / self.nav - 1., audit_error=error))
        self.nav = nav

    def run(self, ranked, tick):
        for day in range(self.market.cfg["train_days"], len(self.market.days)):
            if day % 32 == 0:
                tick()
            batch, slot = self._reserve(day, ranked)
            order_start = len(self.orders)
            cash_before = self.cash
            gross = self._sell(day)
            # _reserve ran before _sell. Even if a sale occurred, today's new
            # positions cannot use its cash or slot until the next decision.
            if sum(x[1] for x in batch) * self.capital > cash_before + 1e-7:
                raise ArithmeticError("預留金額超過開盤前的可用資金。")
            for intent, budget, reason in batch:
                ok = self._buy(day, intent, budget, reason)
                if slot is not None:
                    slot["filled" if ok else "missing"].append(intent["event"])
            if slot is not None:
                for field in ("filled", "missing"):
                    slot[field] = tuple(slot[field])
            self._mark(day, gross, order_start)
        # A raw/adjusted close ratio is not observable at the open. Only after
        # the complete economic path is fixed, attach ex-post TCA unit factors.
        for row in self.orders:
            if row["filled"]:
                code = int(self.market.tape.codes[row["event"]])
                row["conversion"] = self.market.liquidity.quote_factor(row["step"] // CLOCK, code)
        return self.report()

    def report(self):
        closed = [t for t in self.ledger if t["finish"] is not None]
        comparable = len(self.decisions) - self.boundary
        matched = not (self.positions or self.stale or self.quality or self.no_price or self.no_history
                       or (self.boundary and not comparable))
        costs = sum(self.charges.values())
        net = self.nav / self.capital - 1
        if not self.positions:
            error = max(abs(net - sum(t["profit"] for t in closed)),
                        abs(costs - sum(t["cost"] for t in closed)))
            self.audit = max(self.audit, error)
            if error > 1e-10:
                raise ArithmeticError("逐筆已平倉損益與帳戶權益不一致。")
        daily = [x["net"] for x in self.daily]
        balance = np.asarray([x["nav"] for x in self.daily])
        fold = self.market.tape.daily_fold[self.market.cfg["train_days"]:]
        folds = [float(np.prod(1. + np.asarray(daily)[fold == i]) - 1.)
                 for i in range(1, self.market.cfg["folds"] + 1)]
        pnl = defaultdict(float)
        for trade in closed:
            pnl[trade["symbol"]] += trade["profit"]
        winners = sum(x for x in pnl.values() if x > 0)
        concentration = max(pnl.values()) / winners if winners else 0.
        if not matched:
            for row in self.daily:
                row["net"] = row["gross"] = None
        result = dict(
            variant=self.variant, scenario=self.scenario, capital=self.capital,
            basis="frozen" if self.frozen else "independent", matched=matched,
            days=len(daily), daily_returns=daily if matched else None,
            fold_returns=folds if matched else None,
            positive_folds=sum(x > 0. for x in folds) if matched else None,
            gross=net + costs if matched else None, net=net if matched else None,
            drawdown=replay._drawdown(balance) if matched else None,
            turnover=self.turnover, cost=costs, fees=self.charges,
            trades=len(closed), fills=len(self.ledger), intents=len(self.decisions),
            comparable_intents=comparable, boundary_excluded=self.boundary,
            full_coverage=not self.boundary, requested=self.requested,
            fill_pct=100. * self.turnover / self.requested if self.requested else None,
            capacity_hits=self.capacity_hits, exit_retries=self.retries,
            history_excluded=self.market.history_excluded, history_eligible=self.market.history_eligible,
            rejected=dict(self.rejects), unresolved=len(self.positions), stale_marks=self.stale,
            missing_prices=self.no_price, missing_liquidity=self.no_history, quality_issues=self.quality,
            active_names=len(pnl), concentration=concentration if matched else None,
            attribution=dict(pnl) if matched else {}, min_cash=self.minimum_cash / self.capital,
            peak_positions=self.peak_positions, max_audit_error=self.audit,
            intent_digest=digest(self.decisions), execution_digest=digest(self.orders),
            trades_sha256=digest(self.ledger), curve_sha256=digest(self.daily),
        )
        if not self.compact:
            result.update(ledger=self.ledger, slots=self.slots, daily=self.daily,
                          orders=self.orders, decisions=self.decisions)
        return result
