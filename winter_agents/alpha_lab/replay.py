"""Cash-constrained, chronological validation. Scores never receive a fill or exit column."""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import math

import numpy as np
import pandas as pd

from .events import CLOCK
from .protocol import digest, SEED, GUARDS, POLICIES
from . import regimes


def _drawdown(values):
    peak = np.maximum.accumulate(np.r_[1., values])[1:]
    return float(np.max(1. - values / peak, initial=0.))


class Tape:
    """Events have one decision time. Order ranking and exit marking are different operations."""
    def __init__(self, events, panel, folds, witness, cfg, *, reference=None):
        self.cfg = cfg
        self.days = pd.DatetimeIndex(panel.day.unique())
        self.names = np.asarray(panel.symbol.unique())
        self.codes = pd.Index(self.names).get_indexer(events.symbol)
        self.diagnostic = events.symbol.isin(witness).to_numpy()
        self.active = events.eligible.to_numpy()
        self.quality = (events.quality_issue.to_numpy(dtype=bool) if "quality_issue" in events
                        else np.zeros(len(events), dtype=bool))
        self.intraday = cfg["mode"] == "breakout"
        self.states = regimes.classify(panel,witness,self.intraday,reference=reference)
        self.routes = {route:tuple(events[route+"_"+leg].to_numpy(float) for leg in ("entry","delayed","exit"))
                       for route in ("open1m","vwap1m") if route+"_entry" in events}
        self.delay_quality = (events.delay_fill_issue.to_numpy(dtype=bool) if "delay_fill_issue" in events
                              else np.zeros(len(events),dtype=bool))
        self.close = panel.close.to_numpy().reshape(len(self.days), -1)
        self.opens = panel.open.to_numpy().reshape(len(self.days), -1)
        self.clock = events.clock.to_numpy(dtype=np.int64)
        self.step = events.entry_step.to_numpy(dtype=np.int64)
        self.end = events.exit_step.to_numpy(dtype=np.int64)
        self.entry = events.entry.to_numpy(float)
        self.exit = events.exit.to_numpy(float)
        self.delayed = events.delayed.to_numpy(float)
        self.fold = np.asarray(folds, dtype=int)
        if (len(events) != len(self.fold) or (self.codes < 0).any()
                or (np.diff(self.clock) < 0).any() or (self.clock < 0).any()
                or (self.clock >= len(self.days)*CLOCK).any()):
            raise ValueError("分段與候選事件未對齊。")
        self.daily_fold = np.zeros(len(self.days), dtype=int)
        for i, block in enumerate(np.array_split(np.arange(cfg["train_days"],len(self.days)), cfg["folds"]), 1):
            self.daily_fold[block] = i
        if not np.array_equal(self.daily_fold[self.clock//CLOCK], self.fold):
            raise ValueError("回測時間與機器學習分段不一致。")
        self.tiebreak = np.array([int(digest([SEED, str(s)])[:8], 16) for s in self.names], dtype="uint64")

    def offers(self, scores, witness, delayed, *, method=None, policy="standard", dynamic=False):
        # Only clock, membership and scores are consulted here. A missing trade label never
        # gives another security its slot. End-of-study boundaries are known at registration.
        scores = np.asarray(scores,dtype=float)
        if scores.shape!=self.fold.shape or policy not in POLICIES:
            raise ValueError("分數或下單規則未對齊。")
        buffered = policy in ("buffer","combined") and method not in ("raw","turnover","simple","formula")
        cutoff = self.cfg.get("buffer_bps",10)/10000 if buffered else 0.
        ok = (self.active & (self.fold > 0) & np.isfinite(scores) & (scores > cutoff)
              & (self.diagnostic == witness))
        if policy in ("regime","combined"):
            ok &= self.states[self.clock//CLOCK] < regimes.WEAK_STRESS
        elif dynamic:
            ok &= self.states[self.clock//CLOCK] != regimes.UNKNOWN
        last = len(self.days)*CLOCK
        if not self.intraday:
            ok &= self.step + (self.cfg["horizon"] + int(delayed))*CLOCK < last
        ids = np.flatnonzero(ok)
        # Seeded rotation for equal scores. All versions see exactly the same tie break.
        key = (self.tiebreak[self.codes[ids]] ^ (self.clock[ids].astype("uint64")*2654435761)) % 4294967291
        return ids[np.lexsort((key, -scores[ids], self.clock[ids]))]

    def run(self, scores, *, witness=False, friction=1., delay=False, quotas=None, tick=lambda:None,
            method=None, policy=None, fill="base", dynamic=False):
        """Fixed slots, no borrowing. If an exit is unobservable, freeze at the last known mark
        and fail admission; neither a windfall nor an invented liquidation is posted.
        """
        base = self.cfg
        policy = base.get("policy","standard") if policy is None else policy
        ids = self.offers(scores,witness,delay,method=method,policy=policy,dynamic=dynamic)
        if fill!="base" and (not self.intraday or fill not in self.routes):
            raise ValueError("缺少一分鐘成交路線。")
        first,second,exits = self.routes[fill] if fill!="base" else (self.entry,self.delayed,self.exit)
        blocked_until = np.full(len(self.names),-1,dtype=int)
        cooling = policy in ("buffer","combined")
        cooldown = regimes.cooldown(base) if cooling else 0
        state_pnl = {s:dict(trades=0,profit=0.,return_sum=0.,wins=0) for s in regimes.STATES}
        cooldown_skips = 0
        times = self.step[ids] + int(delay)*(1 if self.intraday else CLOCK)
        boundaries = np.flatnonzero(np.r_[True, times[1:] != times[:-1]]) if len(ids) else []
        by_slot = dict(zip(times[boundaries], np.split(ids, boundaries[1:]))) if len(ids) else {}
        per_day = defaultdict(list)
        for t in by_slot:
            per_day[int(t)//CLOCK].append(int(t))
        fee = base["cost_bps"] * friction / 20_000
        capital, costs, gross, turnover = 1., 0., 0., 0.
        cash, slots = capital, base["top_k"]
        max_weight = min(1/slots, .20)
        qty = np.zeros(len(self.names))
        marks = np.zeros(len(self.names))
        positions, intents, closed, skipped = {}, {}, [], Counter()
        balances, daily = [], []
        pnl = defaultdict(float)
        stale = 0
        flagged = 0
        # Fix the cash budget and occupied slots before the next opening auction.
        # Same-time sales release buying power only for a subsequent timestamp.
        for d in range(base["train_days"], len(self.days)):
            if d % 40 == 0:
                tick()
            pending = set(per_day.get(d, ()))
            pending.update(e for _, e, *_ in positions.values() if e//CLOCK == d)
            while pending:
                t = min(pending)
                pending.remove(t)
                budget = max(0.,cash)
                occupied = set(positions)
                for s, (event, finish, price, paid, start, units) in list(positions.items()):
                    if finish != t:
                        continue
                    if not math.isfinite(price) or price <= 0:
                        skipped["missing_exit"] += 1
                        # Never release unavailable capital. Retain the position, block promotion.
                        positions[s] = (event, -1, price, paid, start, units)
                        continue
                    proceeds = units * price
                    leg = proceeds * fee
                    cash += proceeds - leg
                    costs += leg
                    turnover += proceeds
                    profit = proceeds - leg - paid
                    gross += proceeds - paid / (1+fee)
                    pnl[s] += profit
                    bucket = state_pnl[regimes.STATES[self.states[self.clock[event]//CLOCK]]]
                    bucket["trades"] += 1
                    bucket["profit"] += profit
                    bucket["return_sum"] += profit/paid
                    bucket["wins"] += int(profit>0)
                    if cooling:
                        blocked_until[s] = d+cooldown
                    closed.append((int(event), int(start), int(finish), round(paid,12),
                                   round(proceeds-leg,12), round(profit,12)))
                    del positions[s]
                    qty[s] = 0.
                if t not in by_slot or budget <= 1e-10:
                    continue
                limit = slots - len(occupied)
                if quotas is not None:
                    limit = min(limit, quotas.get(t, 0))
                if limit <= 0:
                    continue
                selected = []
                chosen = occupied
                for k in by_slot[t]:
                    s = int(self.codes[k])
                    if s in chosen:
                        continue
                    if cooling and d<=blocked_until[s]:
                        cooldown_skips += 1
                        continue
                    selected.append((int(k),s))
                    chosen.add(s)
                    if len(selected) >= limit:
                        break
                if not selected:
                    continue
                intents[t] = len(selected)
                # Fixed dollar/notional assumption. Sizing uses last close NAV, never a future
                # exit, an unknown price to scale other orders, or proceeds of an open position.
                budget_per_order = min(budget / len(selected), capital * max_weight)
                for k, s in selected:
                    signal_state = self.states[self.clock[k]//CLOCK]
                    amount = budget_per_order * (GUARDS["stress_sizing"] if dynamic and signal_state in (1,3) else 1.)
                    op = float(second[k] if delay else first[k])
                    if not math.isfinite(op) or op <= 0 or amount <= 1e-12:
                        skipped["no_fill"] += 1
                        continue
                    finish = int(self.end[k])
                    price = float(exits[k])
                    if delay and not self.intraday:
                        finish += CLOCK
                        price = float(self.opens[finish//CLOCK,s])
                    if finish <= t:
                        skipped["exit_already_due"] += 1
                        continue
                    value = amount/(1+fee)
                    # This post-close audit can disqualify results, never rerank an order.
                    flagged += int(self.quality[k] or (delay and self.delay_quality[k]))
                    units = value/op
                    cash -= amount
                    costs += value*fee
                    turnover += value
                    qty[s], marks[s] = units, op
                    positions[s] = (k, finish, price, amount, int(t), units)
                    if finish//CLOCK == d:
                        pending.add(finish)
                    if cash < -1e-9 or len(positions) > slots:
                        raise ArithmeticError("現金或倉位對帳失敗。")
            if not self.intraday:
                for s in positions:
                    if positions[s][1] < 0:
                        continue
                    price = self.close[d,s]
                    if math.isfinite(price) and price > 0:
                        marks[s] = price
                    else:
                        stale += 1
            nav = cash + float(qty @ marks)
            if nav <= 0 or not math.isfinite(nav):
                raise ArithmeticError("投資組合權益無效。")
            daily.append(nav/capital-1)
            balances.append(nav)
            capital = nav
        if not positions and abs((capital-1) - (gross-costs)) > 1e-8:
            raise ArithmeticError("毛收益、成本與資金對帳失敗。")
        if positions:
            # Reconcile open inventory explicitly, flagged as non-comparable below.
            gross = capital-1+costs
        daily = np.asarray(daily)
        balances = np.asarray(balances)
        checks = self.daily_fold[base["train_days"]:]
        returns = [float(np.prod(1+daily[checks==i])-1) for i in range(1,base["folds"]+1)]
        wins = sum(x for x in pnl.values() if x > 0)
        attribution = {str(self.names[k]): round(x,10) for k,x in pnl.items()}
        concentration = max(pnl.values(),default=0.)/wins if wins > 0 else 0.
        result = dict(trades=len(closed), intents=sum(intents.values()), gross=gross, cost=costs,
                      net=capital-1, drawdown=_drawdown(balances), turnover=turnover,
                      positive_folds=sum(x > 0 for x in returns), fold_returns=returns,
                      concentration=concentration, active_names=len(pnl), unresolved=len(positions),
                      stale_marks=stale, rejected=dict(skipped), attribution=attribution,
                      days=len(daily), quality_issues=flagged, matched=not positions and not stale and not flagged,
                      trades_sha256=digest(closed), state_pnl=state_pnl, cooldown_skips=cooldown_skips,
                      policy=policy, fill=fill, dynamic=dynamic,
                      curve_sha256=hashlib.sha256(balances.astype("<f8").tobytes()).hexdigest())
        return result,daily,intents


def compare(events, panel, scores, witness, cfg, agenda, *, tick=lambda:None):
    tape = Tape(events, panel, scores.fold, witness, cfg)
    primary = agenda["primary"]
    books, returns = {}, {}
    quota = None
    for method in [k for k in scores if k!="fold"] + ["turnover"]:
        if method=="turnover":
            # Same order budgets per timestamp as the prespecified primary. Never condition on
            # realized P&L or require an oracle match of turnover after fills.
            values = scores.raw if primary not in ("filtered","xgb_filtered") else (scores.formula > 0).astype(float)
            limits = quota
        else:
            values, limits = scores[method], None
        base,r,limits_used = tape.run(values, quotas=limits, tick=tick,method=method)
        if method == primary:
            quota = limits_used
        stressed = tape.run(values, friction=2., quotas=limits, tick=tick,method=method)[0]
        diag = tape.run(values, witness=True, tick=tick,method=method)[0] if method!="turnover" else {}
        base.update(stress_net=stressed["net"], stress_matched=stressed["matched"] and not stressed["rejected"].get("no_fill"),
                    witness_net=diag.get("net") if diag.get("trades") and diag.get("matched") else None,
                    witness_trades=diag.get("trades",0), witness_unresolved=diag.get("unresolved",0))
        if method in (primary,agenda["control"]):
            delayed = tape.run(values, delay=True, tick=tick,method=method)[0]
            middle = tape.run(values, friction=1.5, tick=tick,method=method)[0]
            base.update(delayed_net=delayed["net"], delayed_trades=delayed["trades"],
                        delayed_matched=delayed["matched"] and not delayed["rejected"].get("no_fill"),
                        higher_cost_net=middle["net"])
        returns[method] = r
        books[method] = base
    return books,returns
