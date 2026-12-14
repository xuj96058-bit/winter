"""USD fractional paper books. Everything here is an estimate, never a broker fill.

The signal owns target weights. A simulated open uses the opening mark and
lagged liquidity, never the day's close or full-day volume to size the fill.
"""
from __future__ import annotations

from math import isclose, sqrt
import numpy as np

DEFAULT = dict(commission_bps=5., sell_tax_bps=0., spread_bps=8., slippage_bps=1.,
               impact_k=.5, participation=.01, opening_participation=.05, borrow_penalty_bps=500.)
SCENARIOS = {
    "base": {}, "double": {"friction": 2.}, "thin": {"liquidity": .25},
    "delay": {"delay": 1}, "10x": {"scale": 10.}, "100x": {"scale": 100.},
}
CHARGES = ("commission", "tax", "half_spread", "slippage", "impact", "borrow")


def settings(overrides=None):
    rates = dict(DEFAULT, **(overrides or {}))
    if set(rates) != set(DEFAULT):
        raise ValueError("未知成本欄位")
    for key, value in rates.items():
        maximum = (.25 if "participation" in key else 5. if key == "impact_k"
                   else 10000. if key == "borrow_penalty_bps" else 500.)
        if type(value) not in (int, float) or not 0 <= value <= maximum:
            raise ValueError("無效成本參數 " + key)
    return rates


def initial(capital):
    return dict(cash=capital, nav=capital, qty={})


def _fees(size, mark, rates, spread, sigma, adv, friction):
    impact = rates["impact_k"] * sigma * sqrt(abs(size) / max(adv, 1)) * 10000
    per_bp = friction * abs(size) * mark / 10000
    return dict(commission=per_bp*rates["commission_bps"],
                tax=per_bp*rates["sell_tax_bps"] if size < 0 else 0.,
                half_spread=per_bp*spread/2, slippage=per_bp*rates["slippage_bps"],
                impact=per_bp*impact)


def advance(book, target, tape, rates, scenario="base"):
    """One open-to-close settlement. None keeps positions, {} targets cash.

    Dividend per new share and split factor (new units / old) apply before open.
    Outstanding unfilled instructions expire. Opportunity is a signed diagnostic
    at the close, never debited again. No reuse of a later signal.
    """
    stress = SCENARIOS[scenario]
    friction, liquidity = stress.get("friction", 1.), stress.get("liquidity", 1.)
    if target is not None and (set(target) - set(tape) or sum(map(abs, target.values())) > 1.000001):
        raise ValueError("超出標的或總曝險限制")
    if set(book["qty"]) - set(tape):
        raise ValueError("缺少持倉行情")
    cash, prior = book["cash"], book["nav"]
    legs, start = {}, {}
    for symbol, quote in tape.items():
        qty = book["qty"].get(symbol, 0.) * quote["split"]
        start[symbol] = qty
        rate = quote["borrow_bps"]
        fallback = rate is None and qty < 0
        rental = (rates["borrow_penalty_bps"] if rate is None else rate)
        borrow = max(-qty, 0.) * quote["prev"] * rental / 10000 / 252 * friction
        cash += qty * quote["dividend"] - borrow
        legs[symbol] = dict(borrow=borrow, fallback_borrow=fallback, dividend=qty*quote["dividend"])
    opening = cash + sum(start[s]*tape[s]["open"] for s in tape)
    if opening <= 0:
        raise ValueError("開盤權益非正，模擬暫停")
    for symbol, q in tape.items():
        qty, mark = start[symbol], q["open"]
        delta = 0. if target is None else target.get(symbol, 0.) * opening / mark - qty
        if abs(delta*mark) < 1e-8:
            delta = 0.
        adv = q["adv"] * liquidity
        cap, reason = rates["participation"] * adv, []
        if q["open_volume"] is not None:
            cap = min(cap, q["open_volume"] * liquidity * rates["opening_participation"])
        if q["halted"]:
            cap = 0.
            if delta:
                reason.append("halt")
        elif abs(delta) > cap:
            reason.append("capacity")
        size = min(cap, max(-cap, delta))
        # Missing locate or fee blocks *increasing* a short, never closing a long.
        locate = (q["locate"] or 0.) if q["borrow_bps"] is not None else 0.
        allowed = max(qty, 0.) + locate
        if size < -allowed:
            size = -allowed
            reason.append("locate")
        spread = rates["spread_bps"] if q["spread_bps"] is None else q["spread_bps"]
        fee = _fees(size, mark, rates, spread, q["sigma"], adv, friction)
        legs[symbol].update(requested=delta, filled=size, opening_price=mark, reasons=reason,
                            cap=cap, spread_bps=spread, effective_adv=adv, lagged_sigma=q["sigma"],
                            estimated_spread=q["spread_bps"] is None,
                            missing_open_volume=q["open_volume"] is None, **fee)
    # Fund all sells first. Scale buys together, avoiding ticker-order bias.
    available, buys = cash, 0.
    for leg in legs.values():
        charge = sum(leg[k] for k in CHARGES[:-1])
        amount = leg["filled"] * leg["opening_price"] + charge
        if leg["filled"] > 0:
            buys += amount
        else:
            available -= amount
    factor = min(1., max(0., available) / buys) if buys else 1.
    holdings, pnl, exposure, turnover, requested = {}, 0., 0., 0., 0.
    for symbol, leg in legs.items():
        q = tape[symbol]
        mark, size = leg["opening_price"], leg["filled"]
        if size > 0 and factor < 1.:
            size *= factor
            leg.update(filled=size, **_fees(size, mark, rates, leg["spread_bps"],
                                          q["sigma"], leg["effective_adv"], friction))
            leg["reasons"].append("cash")
        fees = sum(leg[k] for k in CHARGES[:-1])
        cash -= size * mark + fees
        qty = start[symbol] + size
        if qty:
            holdings[symbol] = qty
        gross = start[symbol]*(mark-q["prev"]) + qty*(q["close"]-mark) + leg["dividend"]
        net = gross - fees - leg["borrow"]
        leg.update(gross_pnl=gross, net_pnl=net, closing_qty=qty, opportunity=(leg["requested"]-size)*(q["close"]-mark))
        turnover += abs(size*mark)
        requested += abs(leg["requested"]*mark)
        exposure += abs(qty*q["close"])
        pnl += net
    nav = cash + sum(n*tape[s]["close"] for s,n in holdings.items())
    if not isclose(nav, prior+pnl, abs_tol=1e-6, rel_tol=1e-10) or not nav > 0:
        raise ValueError("持倉現金與獨立損益核對失敗，模擬暫停")
    return dict(book=dict(qty=holdings, cash=cash, nav=nav), pnl=pnl, net_return=nav/prior-1,
                gross_exposure=exposure/nav, net_exposure=(nav-cash)/nav, traded=turnover,
                requested=requested, turnover=turnover/prior, audit_error=abs(nav-prior-pnl),
                fees={k:sum(x[k] for x in legs.values()) for k in CHARGES},
                opportunity=sum(x["opportunity"] for x in legs.values()),
                legs={s:x for s,x in legs.items() if start[s] or x["requested"]})


def compare(books, benchmark, dates=None):
    """Paired moving-block interval on compounded excess return, descriptive only."""
    if not books or len(books) != len(benchmark):
        raise ValueError("比較需要相同觀察窗口")
    r, b = [np.array([d["net_return"] for d in x]) for x in (books, benchmark)]
    path = np.cumprod(np.r_[1., 1+r])
    dd = 1 - path / np.maximum.accumulate(path)
    longest = streak = 0
    for value in dd:
        streak = streak + 1 if value > 1e-12 else 0
        longest = max(streak, longest)
    n = len(r)
    sd = r.std(ddof=1) if n > 1 else 0.
    tracking = (r-b).std(ddof=1) if n > 1 else 0.
    beta = alpha = interval = None
    if n >= 20 and b.std() > 1e-10:
        beta = float(np.cov(r,b)[0,1]/np.var(b, ddof=1))
        alpha = float((r.mean()-beta*b.mean())*25200)
    if n >= 63 and tracking > 1e-12:
        starts = np.random.default_rng(1847).integers(n, size=(2000,(n+4)//5,1))
        idx = ((starts+np.arange(5)) % n).reshape(2000,-1)[:,:n]
        sims = 100*(np.prod(1+r[idx], axis=1)-np.prod(1+b[idx], axis=1))
        interval = np.quantile(sims,[.025,.975]).tolist()
    notional = sum(x["requested"] for x in books)
    net = {}
    for day in books:
        legs = day["leg_pnl"] if "leg_pnl" in day else {s:leg["net_pnl"] for s,leg in day["legs"].items()}
        for s,pnl in legs.items():
            net[s] = net.get(s,0.) + pnl
    gains = sum(max(0.,p) for p in net.values())
    periods = {}
    if dates is not None:
        if len(dates)!=n or list(dates)!=sorted(set(dates)):
            raise ValueError("績效日期錯置")
        for month in sorted({d[:7] for d in dates}):
            use = np.array([d.startswith(month) for d in dates])
            periods[month] = dict(sessions=int(use.sum()),
                                  net_pct=float((np.prod(1+r[use])-1)*100),
                                  excess_pp=float((np.prod(1+r[use])-np.prod(1+b[use]))*100))
    # Ex-post conditional averages, not forecasts or simulated timing rules.
    regime = {}
    for name,use in (("up",b>0),("down",b<0),("flat",b==0)):
        if use.any():
            regime[name] = dict(sessions=int(use.sum()),mean_daily_pct=float(r[use].mean()*100),
                                mean_daily_excess_pp=float((r[use]-b[use]).mean()*100))
    return dict(sessions=n, return_pct=float((path[-1]-1)*100),
                excess_pp=float((path[-1]-np.prod(1+b))*100), interval_95_pp=interval,
                max_drawdown_pct=float(dd.max()*100), underwater_days=longest,
                sharpe=float(r.mean()/sd*np.sqrt(252)) if n >= 20 and sd > 1e-12 else None,
                annual_vol_pct=float(sd*np.sqrt(252)*100) if n >= 20 else None,
                information_ratio=float((r-b).mean()/tracking*np.sqrt(252)) if n >= 20 and tracking>1e-12 else None,
                beta=beta, annual_intercept_pct=alpha,
                gross_exposure_pct=sum(x["gross_exposure"] for x in books)*100/n,
                net_exposure_pct=sum(x["net_exposure"] for x in books)*100/n,
                turnover=sum(x["turnover"] for x in books),
                costs={k:sum(x["fees"][k] for x in books) for k in CHARGES},
                opportunity=sum(x["opportunity"] for x in books),
                fill_pct=100*sum(x["traded"] for x in books)/notional if notional else None,
                traded_days=sum(x["traded"]>0 for x in books),
                net_pnl_by_symbol=net, best_two_share_positive_pct=(
                    100*sum(sorted((v for v in net.values() if v>0),reverse=True)[:2])/gains if gains else None),
                without_top_five_pct=float((np.prod(1+np.sort(r)[:-5])-1)*100) if n>=20 else None,
                by_month=periods,by_qqq_direction=regime,
                max_audit_error=max(x["audit_error"] for x in books))
