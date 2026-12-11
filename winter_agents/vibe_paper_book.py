"""Pure long-only USD paper book for Winter's sector ETFs.

Inputs are an already verified signal and bars from the strategy service. This
module has no broker client, network code, order submission or filesystem I/O.
Reports are used only for protocol and provenance. Fills are calculated anew.
"""
from datetime import date
from hashlib import sha256
import json
import math


SYMBOLS = ("XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY")
VERSION = "winter-local-paper-v1"
MIN_ORDER_USD = 0.00002  # Same near-zero notional cutoff as the Qlib adapter.


def _hash(obj):
    return sha256(json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True,
                             separators=(",", ":")).encode("utf-8")).hexdigest()


def _number(x, name, *, lo=0, hi=math.inf):
    if type(x) not in (float, int) or not math.isfinite(x) or not lo <= x <= hi:
        raise ValueError("Invalid paper accounting field: " + name)
    return float(x)


def _day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected ISO trading session date")
    return value


def _bar(day, bars):
    if not isinstance(bars, dict) or set(bars) != set(SYMBOLS):
        raise ValueError("Paper session requires all 11 sector ETF bars")
    normalized = {}
    for s in SYMBOLS:
        item = bars[s]
        if not isinstance(item, dict) or item.get("date", day) != day:
            raise ValueError("Price and session date mismatch")
        opening, closing = (_number(item[k], k) for k in ("open", "close"))
        if opening <= 0 or closing <= 0:
            raise ValueError("Opening and closing prices must be positive")
        # Missing dividend fields are ambiguous. Require a known zero or amount.
        normalized[s] = dict(open=opening, close=closing, dividend=_number(item["dividend"], "dividend"))
    return normalized


def _decision(day, previous, source, *, count=None, direction=None):
    if not isinstance(source, dict) or source.get("trade_date") != day or source.get("signal_date") != previous:
        raise ValueError("A signal may fill only at its immediately following session open")
    selected = source.get("selected")
    if (not isinstance(selected, list) or not selected or len(set(selected)) != len(selected)
            or not set(selected) <= set(SYMBOLS) or (count is not None and len(selected) != count)):
        raise ValueError("Invalid paper basket or position count")
    normalized = dict(trade_date=day, signal_date=previous, selected=list(selected))
    if "ranking" in source:
        ordered = source["ranking"]
        if (not isinstance(ordered,list) or len(ordered)!=len(SYMBOLS)
                or {r["symbol"] for r in ordered} != set(SYMBOLS)):
            raise ValueError("Signal rankings do not cover the expected universe")
        ranks = [dict(symbol=r["symbol"],score=_number(r["score"],"rank score",lo=-math.inf)) for r in ordered]
        if direction:
            sign = -1 if direction=="strongest" else 1
            if sorted(ranks,key=lambda r:(sign*r["score"],r["symbol"]))!=ranks:
                raise ValueError("Signal ordering disagrees with its approved direction")
        if [r["symbol"] for r in ranks[:len(selected)]]!=selected:
            raise ValueError("Signal selection does not match ranked candidates")
        normalized["ranking"]=ranks
    return normalized


def prepare(report, prepared):
    """Package verified historical decisions and data only; caller owns risk/authorization."""
    days = [_day(d) for d in prepared["days"]]
    if not days or days != sorted(set(days)):
        raise ValueError("Invalid paper trading calendar")
    begin, end = _day(report["start"]), _day(report["end"])
    period = [d for d in days if begin <= d <= end]
    if (not period or period[0]!=begin or period[-1]!=end or len(period)!=report["sessions"]):
        raise ValueError("Research period differs from verified trading sessions")
    first_index = days.index(begin)
    prior = _day(days[first_index-1] if first_index else prepared["previous_day"])
    if prior >= begin or (prepared.get("report_id") is not None and report["id"] != prepared["report_id"]):
        raise ValueError("Paper preparation references the wrong period or report")
    if set(prepared["symbols"])!=set(SYMBOLS):
        raise ValueError("Invalid sector universe")
    count = report["strategy"]["top_k"]
    direction = report["direction"]
    if type(count) is not int or not 1 <= count <= len(SYMBOLS) or direction not in ("strongest","weakest"):
        raise ValueError("Invalid factor strategy")
    receipt = report["protocol"]
    capital = _number(receipt["capital"],"capital")
    if capital<=0:
        raise ValueError("Invalid paper capital")
    protocol = dict(capital=capital, commission_bps=_number(receipt["commission_bps"],"commission_bps",hi=100),
                    slippage_bps=_number(receipt["slippage_bps"],"slippage_bps",hi=100))
    previous = dict(zip(period,[prior,*period[:-1]]))
    decisions = {}
    for d in prepared["decisions"]:
        day = d["trade_date"]
        if day not in previous or day in decisions:
            raise ValueError("Unexpected or duplicate rebalance date")
        decisions[day] = _decision(day, previous[day], d, count=count, direction=direction)
    if begin not in decisions:
        raise ValueError("First eligible paper trade is missing")
    data = prepared["data"]
    bars = {d:_bar(d,{s:data[s][d] for s in SYMBOLS}) for d in period}
    plan = dict(mode="historical_replay", engine=VERSION,report_id=report["id"], factor_id=report["factor_id"],
                protocol=protocol,top_k=count,direction=direction,days=period,previous_day=prior,
                source_sha256=dict(report["source_sha256"]), decisions=decisions,bars=bars)
    return dict(plan, plan_sha256=_hash(plan))


def _state(capital,mode,strategy_id,previous_day,plan_sha):
    c = _number(capital,"capital")
    if c<=0 or not isinstance(strategy_id,str) or not strategy_id.strip():
        raise ValueError("Missing positive starting capital or strategy identity")
    if previous_day is not None:
        _day(previous_day)
    st = dict(mode=mode,engine=VERSION,strategy_id=strategy_id,plan_sha256=plan_sha,cursor=0,
              last_day=previous_day,capital=c,cash=c,holdings={},nav=c,peak=c,drawdown_pct=0.,
              max_drawdown_pct=0.,dividend_receivable=0.,total_commission=0.,total_slippage=0.,
              total_notional=0.,trade_count=0,rebalance_count=0)
    return dict(st,state_sha256=_hash(st))


def _verify_plan(plan):
    if (plan.get("mode")!="historical_replay" or plan.get("engine")!=VERSION
            or _hash({k:v for k,v in plan.items() if k!="plan_sha256"})!=plan.get("plan_sha256")):
        raise ValueError("Paper research plan changed. Rebuild and review the plan.")


def initial(plan):
    _verify_plan(plan)
    return _state(plan["protocol"]["capital"],"historical_replay",plan["report_id"],plan["previous_day"],plan["plan_sha256"])


def initial_forward(capital, *, strategy_id, previous_day=None):
    return _state(capital,"forward_paper",strategy_id,previous_day,None)


def _target(opened, selected, cash, fee, slip):
    # Solve the budget equation by piecewise linearity. Within each interval
    # every held value's buy vs. sell direction is fixed and the root is linear.
    # Receivables never enter the funding calculation.
    b, s = (1+slip)*(1+fee), (1-slip)*(1-fee)
    basket = set(selected)
    outside = math.fsum(v for ticker,v in opened.items() if ticker not in basket)
    starting = sorted(opened[ticker] for ticker in selected)
    for i in range(len(starting)+1):
        low = starting[i-1] if i else 0.
        high = starting[i] if i<len(starting) else math.inf
        root = (cash + outside*s + math.fsum(starting[:i])*b + math.fsum(starting[i:])*s)/(i*b+(len(starting)-i)*s)
        if low-1e-8 <= root <= high+1e-8:
            return max(0.,root)
    raise ValueError("No affordable paper target")


def _apply(state,day,bars,decision,*,previous_day,commission_bps,slippage_bps,approved_orders=None):
    old = {k:v for k,v in state.items() if k!="state_sha256"}
    if state.get("engine")!=VERSION or state.get("state_sha256")!=_hash(old):
        raise ValueError("Paper account state digest mismatch")
    _day(day)
    previous=_day(previous_day)
    if previous>=day or state["last_day"] not in (previous,None):
        raise ValueError("State cursor does not match preceding exchange session")
    quotes = _bar(day,bars)
    d = None if decision is None else _decision(day,previous,decision)
    fee = _number(commission_bps,"commission_bps",hi=100)/10000
    slip = _number(slippage_bps,"slippage_bps",hi=100)/10000
    holding = dict(old["holdings"])
    cash = old["cash"]
    receivable = old["dividend_receivable"]
    fills, dividends = [], []
    for t,n in sorted(holding.items()):
        div = quotes[t]["dividend"]
        if div:
            amount=n*div
            receivable+=amount
            dividends.append(dict(date=day,symbol=t,shares=n,per_share=div,amount=amount))
    opened = {t:holding.get(t,0.)*quotes[t]["open"] for t in SYMBOLS}
    opening_nav = math.fsum(opened.values()) + cash + receivable
    selected = d["selected"] if d else []
    if d:
        if approved_orders is None:
            target = _target(opened,selected,cash,fee,slip)
            changes = [(t, ((target if t in selected else 0.)/quotes[t]["open"] - holding.get(t,0.))) for t in SYMBOLS]
        else:
            changes = [(t, order["shares"] if order["side"] == "buy" else -order["shares"])
                       for t, order in approved_orders.items()]
        for t,delta in sorted(changes,key=lambda pair:(pair[1]>0,pair[0])):
            op=quotes[t]["open"]
            if abs(delta*op)<=MIN_ORDER_USD:
                continue
            buying = delta>0
            price=op*(1+slip if buying else 1-slip)
            shares=abs(delta)
            notional=shares*price
            commission=notional*fee
            slippage=shares*abs(price-op)
            if approved_orders is not None:
                limit_price = approved_orders[t]["limit_price"]
                if buying and (price > limit_price or notional + commission > cash + 1e-8):
                    continue
                if not buying and (price < limit_price or shares > holding.get(t, 0.)):
                    continue
            cash+=(-notional if buying else notional)-commission
            after=holding.get(t,0.)+delta
            if after<0:
                raise ValueError("Short positions are disabled")
            if after:
                holding[t]=after
            else:
                holding.pop(t,None)
            fills.append(dict(date=day,signal_date=previous,symbol=t,side="buy" if buying else "sell",
                              shares=shares,open=op,price=price,notional=notional,commission=commission,slippage=slippage))
    # Tiny residuals are ordinary IEEE-754 arithmetic, not margin financing.
    if cash < -max(1e-7,1e-12*opening_nav):
        raise ValueError("Paper rebalance would borrow cash")
    cash=max(0.,cash)
    nav=cash+receivable+math.fsum(n*quotes[t]["close"] for t,n in holding.items())
    peak=max(old["peak"],nav)
    drawdown=100*(1-nav/peak)
    gross=math.fsum(f["notional"] for f in fills)
    holdings=dict(sorted(holding.items()))
    new=dict(old,cursor=old["cursor"]+1,last_day=day,cash=cash,holdings=holdings,nav=nav,peak=peak,
             drawdown_pct=drawdown,max_drawdown_pct=max(old["max_drawdown_pct"],drawdown),
             dividend_receivable=receivable,total_notional=old["total_notional"]+gross,
             total_commission=old["total_commission"]+math.fsum(f["commission"] for f in fills),
             total_slippage=old["total_slippage"]+math.fsum(f["slippage"] for f in fills),
             trade_count=old["trade_count"]+len(fills),rebalance_count=old["rebalance_count"]+int(bool(d)))
    if not all(math.isfinite(x) for x in (nav,opening_nav,gross)) or min(nav,opening_nav)<=0:
        raise ValueError("Invalid paper account valuation")
    mark_open={s:shares*quotes[s]["open"] for s,shares in holdings.items()}
    after_open_nav=cash+receivable+math.fsum(mark_open.values())
    journal=dict(mode=state["mode"],date=day,signal_date=previous if d else None,selected=selected,
                 strategy_id=state["strategy_id"],plan_sha256=state["plan_sha256"], signal_sha256=_hash(d) if d else None,
                 bars_sha256=_hash(quotes), fills=fills, dividends=dividends, holdings=dict(holdings),
                 nav=nav,cash=cash,drawdown_pct=drawdown,dividend_receivable=receivable,
                 opening_nav=opening_nav,opening_nav_after_cost=after_open_nav,gross_notional=gross,
                 turnover_pct=gross/opening_nav*100,
                 open_target_weights={s:v/after_open_nav for s,v in mark_open.items()})
    return dict(new,state_sha256=_hash(new)),journal


def apply_bar(state,day,bars,decision,*,previous_day,commission_bps,slippage_bps,approved_orders=None):
    """Forward-only; caller verifies the source, authorization and exchange calendar before applying."""
    if state.get("mode")!="forward_paper":
        raise ValueError("Forward bar requires a dedicated forward paper account")
    return _apply(state,day,bars,decision,previous_day=previous_day,commission_bps=commission_bps,
                  slippage_bps=slippage_bps,approved_orders=approved_orders)


def step(plan,state,*,skip_rebalance=False):
    """Calculate one historical session without changing inputs; the caller commits atomically."""
    _verify_plan(plan)
    if state.get("mode")!="historical_replay" or state.get("plan_sha256")!=plan["plan_sha256"]:
        raise ValueError("Paper account is not bound to this historical plan")
    i = state["cursor"]
    if type(i) is not int or not 0<=i<len(plan["days"]):
        raise ValueError("No remaining archived session in the approved plan")
    day=plan["days"][i]
    previous=plan["days"][i-1] if i else plan["previous_day"]
    if type(skip_rebalance) is not bool:
        raise ValueError("Expected a boolean for the paper rebalance override")
    decision=None if skip_rebalance else plan["decisions"].get(day)
    return _apply(state,day,plan["bars"][day],decision,previous_day=previous,
                  commission_bps=plan["protocol"]["commission_bps"],slippage_bps=plan["protocol"]["slippage_bps"])
