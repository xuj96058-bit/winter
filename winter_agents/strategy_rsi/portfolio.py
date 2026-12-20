"""One synchronized cash ledger across symbols. No model-defined sizing or scoring rules."""
from __future__ import annotations

from collections import Counter, defaultdict
import math

import numpy as np
import pandas as pd

from ..lab_data_sources import close_hour

DEFAULTS = dict(initial_cash=100000., max_slots=4, allocation_pct=20., risk_pct=2.,
                trade_risk_pct=.5, max_hold=78, fee_bps=5., slip_bps=5., profit_pct=0.)
BOUNDS = dict(initial_cash=(100,1e10),max_slots=(1,16),allocation_pct=(.05,100),
              risk_pct=(.01,50),trade_risk_pct=(.01,5),max_hold=(1,780),
              fee_bps=(0,100),slip_bps=(0,100),profit_pct=(0,1000))


def checked(parameters):
    if not isinstance(parameters,dict) or set(parameters)-set(DEFAULTS):
        raise ValueError("資金或成本設定包含不支援的欄位。")
    opts = {**DEFAULTS,**parameters}
    for name,(low,high) in BOUNDS.items():
        x = opts[name]
        if (type(x) not in (int,float) or not low<=x<=high
                or name in ("max_slots","max_hold") and type(x) is not int):
            raise ValueError(f"{name} 須介乎 {low} 與 {high}，持有棒數及持倉上限須為整數。")
    # Omitting a disabled target keeps pre-existing sealed plan hashes stable.
    if opts["profit_pct"]==0:
        opts.pop("profit_pct")
    return opts


def _round(x):
    return round(float(x),6)


def _summary(trades, curve, stats, equity, p, benchmark):
    start = p["initial_cash"]
    pnl = np.array([r["pnl"] for r in trades],dtype=float)
    counts = Counter(r["reason"] for r in trades)
    costs = sum(r["cost"] for r in trades)
    by_symbol = defaultdict(float)
    total = equity-start
    for tr in trades:
        by_symbol[tr["symbol"]] += tr["pnl"]
    markers = np.array([start]+[point[1] for point in curve])
    daily = markers[1:]/markers[:-1]-1
    sd = daily.std(ddof=1) if len(daily)>1 else 0.
    winners = pnl[pnl>0].sum()
    net_winners = sum(max(0,p) for p in by_symbol.values())
    gains = sum(max(0,x) for x in daily)
    return dict(trades=len(trades),return_pct=_round(100*total/start),end_equity=_round(equity),
                expectancy=_round(pnl.mean()) if len(pnl) else None, costs=_round(costs),
                cost_pct=_round(100*costs/start),gross_pct=_round(100*(total+costs)/start),
                benchmark_pct=_round(benchmark),excess_pct=_round(100*total/start-benchmark),
                win_pct=_round(100*np.mean(pnl>0)) if len(pnl) else None,
                profit_factor=_round(winners/-pnl[pnl<0].sum()) if (pnl<0).any() else None,
                sharpe=_round(np.sqrt(252)*daily.mean()/sd) if sd>1e-12 else None,
                exit_reasons=dict(counts),active_symbols=len(by_symbol),
                by_symbol={s:_round(x) for s,x in sorted(by_symbol.items())},
                largest_symbol_share=_round(max(by_symbol.values())/net_winners) if net_winners else None,
                best_day_share=_round(max(daily)/gains) if gains else None,
                positive_blocks=sum(bool(block.sum()>0) for block in np.array_split(daily,3)),
                days=len(curve),**stats)


def run(frames, outputs, plan, *, stress=1.0):
    """Signal at close → next scheduled open. Exit cash can fund entries at that open.

    Ranking uses only values fixed at the preceding close. Intrabar stop proceeds
    cannot fund another order at the same bar's open. Quantities are whole shares.
    An unavailable opening print cancels entries, never silently fills stale quotes.
    """
    p = checked(plan.get("book",{}))
    if not frames or set(frames) != set(outputs) or stress not in (1.,2.):
        raise ValueError("行情和訊號標的未能對齊。")
    slip, fee = p["slip_bps"]*stress/10000, p["fee_bps"]*stress/10000
    symbols = sorted(frames)
    clock = pd.DatetimeIndex(np.unique(np.concatenate([f.index.as_unit("ns").asi8 for f in frames.values()])),
                             tz="UTC").tz_convert("America/New_York")
    ticks = len(clock)
    if not ticks:
        raise ValueError("沒有共同回測時段。")
    date_label = clock.strftime("%Y-%m-%d").to_numpy()
    dates, ids = np.unique(date_label,return_inverse=True)
    ends = np.array([60*close_hour("XNYS",pd.Timestamp(d).date()) for d in dates])[ids]
    last_open = clock.hour.to_numpy()*60+clock.minute.to_numpy() == ends-5
    last_tick = np.r_[date_label[1:] != date_label[:-1],True]
    session_begin = np.r_[True,date_label[1:] != date_label[:-1]]
    # Build a sparse open queue. The next *observed* tick may be separated by a gap.
    queue = defaultdict(list)
    lookup, prices, gaps, delay = {}, {}, {}, {}
    skipped = Counter()
    signals = 0
    passive = 0.
    for s in symbols:
        f = frames[s]
        arr = outputs[s]
        if arr.shape != (len(f),6) or not np.isfinite(arr).all():
            raise ValueError("策略訊號與資料筆數不符。")
        pos = clock.get_indexer(f.index)
        ix = np.full(ticks,-1,dtype=int)
        ix[pos] = np.arange(len(f))
        lookup[s] = ix
        prices[s] = f[["open","low","close","volume","high"]].to_numpy(dtype="float64")
        gaps[s] = f.reset_state.to_numpy(dtype=bool)
        delay[s] = (f.first_minute.to_numpy(dtype=int) if "first_minute" in f else np.zeros(len(f),dtype=int))
        usable = np.flatnonzero(prices[s][:,3]>0)
        if len(usable):
            passive += prices[s][usable[-1],2]*(1-slip)*(1-fee)/(prices[s][usable[0],0]*(1+slip)*(1+fee))-1
        for j in np.flatnonzero(arr[:,0]):
            signals += 1
            if arr[j,1]:
                skipped["conflict"] += 1
            elif j+1 == len(f) or gaps[s][j+1]:
                skipped["missing_next"] += 1
            elif plan.get("flat_daily") and date_label[pos[j]] != date_label[pos[j+1]]:
                skipped["session"] += 1
            else:
                queue[pos[j+1]].append((-arr[j,3],s,j+1,arr[j,2]))
    cash = peak = equity = min_cash = float(p["initial_cash"])
    book, trades, curve = {}, [], []
    max_open = exposure = max_gross = dd = turnover = 0.
    late = unobserved = unresolved = competing = overnight_breaches = 0
    step = pd.Timedelta(minutes=5)

    def sell(s, raw, when, reason):
        nonlocal cash, turnover
        b = book.pop(s)
        price = raw*(1-slip)
        q = b["shares"]
        proceeds = q*price*(1-fee)
        turnover += q*price
        cash += proceeds
        costs = b["charges"]+q*(raw-price+price*fee)
        trades.append(dict(symbol=s,signal=b["signal"],entry_time=b["time"],exit_time=when.isoformat(),
                           shares=q,entry=_round(b["entry"]),exit=_round(price),stop=_round(b["stop"]),
                           pnl=_round(proceeds-b["paid"]),cost=_round(costs),bars=b["age"],reason=reason,
                           rank=_round(b["rank"]),cash_after=_round(cash)))

    def sell_open(s,t,b,i):
        nonlocal late
        op,_,_,volume,_ = prices[s][i]
        if volume<=0:
            return False
        why = ("gap_stop" if op <= b["stop"] else "gap_target" if op >= b["target"] else b["due"] or
               ("session" if plan.get("flat_daily") and (last_open[t] or session_begin[t]) else ""))
        if not why:
            return False
        delta = int(delay[s][i])
        late += int(delta>0)
        sell(s, op, clock[t]+pd.Timedelta(minutes=delta), why)
        return True

    for t in range(ticks):
        # Auction phase. Proceeds with a later first observed minute are unavailable at minute zero.
        already = set(book)
        open_value = cash
        delayed_sales = []
        for s,b in list(book.items()):
            i = lookup[s][t]
            if i<0 or prices[s][i,3]<=0:
                unobserved += 1
                open_value += b["last"]*b["shares"]
            elif delay[s][i]:
                open_value += b["last"]*b["shares"]
                delayed_sales.append((int(delay[s][i]),s,i))
            elif sell_open(s,t,b,i):
                open_value += b["shares"]*prices[s][i,0]*(1-slip)*(1-fee)
            else:
                open_value += prices[s][i,0]*b["shares"]
        orders = sorted(queue.get(t,()))
        if len(orders)>1:
            competing += 1
        for neg,s,i,anchor in orders:
            if s in already:
                skipped["held"] += 1
                continue
            op,_,_,vol,_ = prices[s][i]
            if len(book)>=p["max_slots"]:
                skipped["slots"] += 1
                continue
            if vol<=0 or op<=anchor or (plan.get("flat_daily") and last_open[t]):
                skipped["invalid_open"] += 1
                continue
            if delay[s][i]:
                # A decision at minute zero cannot use the price of a later print to size other orders.
                skipped["absent_open"] += 1
                continue
            entry = op*(1+slip)
            stop = max(anchor,entry*(1-p["risk_pct"]/100))
            unit = entry*(1+fee)
            loss = unit-stop*(1-slip)*(1-fee)
            available = min(cash,open_value*p["allocation_pct"]/100)
            qty = math.floor(min(available/unit,open_value*p["trade_risk_pct"]/100/loss))
            if qty<=0:
                skipped["cash"] += 1
                continue
            cost = qty*unit
            cash -= cost
            if cash < -.00001:
                raise ValueError("共享資金帳不平衡。")
            min_cash = min(min_cash,cash)
            turnover += qty*entry
            book[s] = dict(signal=(frames[s].index[i-1]+step).isoformat(),
                           time=clock[t].isoformat(),
                           entry=entry,rank=-neg,stop=stop,paid=cost,charges=qty*(unit-op),
                           target=entry*(1+p["profit_pct"]/100) if p.get("profit_pct") else math.inf,
                           shares=qty,age=0,due="",last=op)
        max_open = max(max_open,len(book))
        exposure += int(bool(book))
        if book:
            gross = sum(b["last"]*b["shares"] for b in book.values())
            max_gross = max(max_gross,gross/max(cash+gross,1e-9))
        for _,s,i in sorted(delayed_sales):
            sell_open(s,t,book[s],i)
        # Intrabar phase. A stop that is hit on the entry bar counts immediately.
        for s,b in list(book.items()):
            i = lookup[s][t]
            if i<0 or prices[s][i,3]<=0:
                continue
            _,low,close,_,high = prices[s][i]
            b["age"] += 1
            b["last"] = close
            if low <= b["stop"]:
                sell(s,b["stop"],clock[t]+step,"stop")
            elif high >= b["target"]:
                # Without a known intrabar sequence the stop has priority over the target.
                sell(s,b["target"],clock[t]+step,"target")
            elif outputs[s][i,1]:
                b["due"] = "rule"
            elif b["age"] >= p["max_hold"]:
                b["due"] = "timeout"
        if plan.get("flat_daily") and last_tick[t] and book:
            # Missing final prints can defeat an otherwise valid session exit. Never
            # fabricate the missing fill, or certify a trade that violated the mandate.
            overnight_breaches += len(book)
            for b in book.values():
                b["due"] = "session"
        if t == ticks-1:
            for s,b in list(book.items()):
                i = lookup[s][t]
                stale = i<0 or prices[s][i,3]<=0
                unresolved += int(stale)
                sell(s,b["last"],clock[t]+step,"stale_mark" if stale else "end")
        value = sum(b["shares"]*b["last"] for b in book.values())
        equity = cash+value
        peak = max(peak,equity)
        dd = max(dd,1-equity/peak)
        if last_tick[t]:
            curve.append([str(date_label[t]),_round(equity),_round(cash),len(book)])
    if abs(sum(row["pnl"] for row in trades)-(equity-p["initial_cash"])) > .001+len(trades)*.000001:
        raise ValueError("共享資金與逐筆損益未能對帳。")
    stats = dict(drawdown_pct=_round(100*dd),signal_count=signals,skipped=dict(skipped),
                 competing_bars=competing,peak_positions=int(max_open),min_cash=_round(min_cash),
                 exposure_pct=_round(100*exposure/ticks),max_gross_pct=_round(100*max_gross),
                 turnover=_round(turnover/p["initial_cash"]),missing_held=unobserved,late_prints=late,
                 overnight_breaches=overnight_breaches,unresolved=unresolved,stress=stress)
    metrics = _summary(trades,curve,stats,equity,p,100*passive/len(symbols))
    return dict(metrics=metrics,trades=trades,curve=curve)
