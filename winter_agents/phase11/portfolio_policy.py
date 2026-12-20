"""One-step, stateless close decisions. All memory belongs to the cash account."""
from __future__ import annotations

import math

from . import portfolio_neutral as neutral
from .portfolio_risk import BETA_LIMIT, EPS, MAX_NAME, REGIMES, SLOTS, VOL_LIMIT, finite, risk_ok


MODES = ("fixed","buffer","risk","regime","adjusted","neutral")
INTERVAL, ANCHOR, KEEP, SWAPS = 10, 20, 15, 2
DD1, DD2, STOP = .05, .08, .11
DAILY_STOP, PROBE_STOP, PAUSE, PROBE = .04, .02, 10, .25


def account_state(mode, state, account, step):
    if mode not in MODES or type(step) is not int or step < 0 or account["day"] != state["day"]:
        raise ValueError("未知策略、交易日或帳戶順序不符。")
    nav, cash, dd = account["nav"], account["cash"], account["drawdown"]
    weights, ages = account["weights"],account["ages"]
    if (type(account["valid"]) is not bool or not finite(nav) or nav <= 0
            or not finite(cash) or not 0 <= cash <= nav*(1+EPS)
            or not finite(dd) or not 0 <= dd <= 1
            or not all(isinstance(s,str) and finite(w) and w>=0 for s,w in weights.items())
            or any(type(ages.get(s)) is not int or ages[s]<0 for s,w in weights.items() if w)
            or math.fsum(weights.values()) + cash/nav > 1+EPS):
        raise ValueError("收市帳戶的權益、現金、持倉、持有日數或回撤無法核對。")
    previous = account.get("brake")
    if step:
        if (not isinstance(previous,dict) or previous.get("step") != step-1
                or previous.get("mode") != mode or not isinstance(previous.get("day"),str)
                or not previous["day"] or previous["day"] >= state["day"]
                or not finite(previous.get("nav")) or previous["nav"] <= 0
                or type(previous.get("halt_until")) is not int or previous["halt_until"]<0
                or type(previous.get("refill")) is not bool or type(previous.get("refill_n")) is not int
                or not 0 <= previous["refill_n"] <= SLOTS
                or not isinstance(previous.get("exits"),list)
                or any(not isinstance(s,str) or not s for s in previous["exits"])
                or "probe_peak" not in previous
                or previous.get("probe_peak") is not None and (
                    not finite(previous["probe_peak"]) or previous["probe_peak"]<=0)):
            raise ValueError("必須使用同組帳戶緊接上一交易日的完整制動狀態。")
    elif previous:
        raise ValueError("首次決策不可繼承另一段帳戶狀態。")
    old = {s:float(w) for s,w in weights.items() if w>0}
    if len(old)>SLOTS:
        raise ValueError("帳戶持有檔數超過既定上限。")
    ret = account.get("net")
    if account["valid"]:
        if ret is not None and not finite(ret):
            raise ValueError("帳戶當日回報無效。")
        if step:
            change = nav/previous["nav"]-1.
            if ret is not None and abs(change-ret)>EPS:
                raise ValueError("帳戶當日回報與權益歷史不符。")
            ret = change
    else:
        ret = None
    memory = dict(mode=mode, day=state["day"], step=step, nav=float(nav),
                  net=float(ret) if ret is not None else None, halt_until=0, probe_peak=None,
                  refill=False,refill_n=0,exits=[])
    return old, memory, previous or {}


def brake(mode, regime, account, old, memory, prior):
    """An absolute drawdown is retained even after a strictly capped re-entry."""
    if not account["valid"]:
        return 0.,False,"unverified_account"
    if mode in ("fixed","buffer"):
        return 1.,True,"normal"
    step, ret, nav = memory["step"],memory["net"],memory["nav"]
    dd = account["drawdown"]
    until = prior.get("halt_until",0)
    probe = prior.get("probe_peak")
    shock = ret is not None and ret <= -DAILY_STOP+EPS
    if until > step and not shock:
        memory["halt_until"] = until
        return 0.,False,"cooldown"
    if until and step >= until:
        if old:
            memory["halt_until"] = step+1
            return 0.,False,"await_flat"
        probe = nav
    if probe is not None:
        probe = max(nav,probe)
    relapse = probe is not None and nav <= probe*(1.-PROBE_STOP+EPS)
    if shock or relapse or probe is None and (dd >= STOP or (dd>=DD1 and not old)):
        memory["halt_until"] = step+PAUSE
        code = ("daily_stop" if shock else "probe_stop" if relapse else
                "drawdown_stop" if dd >= STOP else "flat_cooldown")
        return 0.,False,code
    ceiling, allow, status = 1.,True,"normal"
    if probe is not None and dd>=DD1:
        ceiling,status = PROBE,"probe"
        memory["probe_peak"] = probe
    elif dd>=DD2:
        ceiling,allow,status = .50,False,"drawdown_8"
    elif dd>=DD1:
        ceiling,allow,status = .75,False,"drawdown_5"
    if mode in ("regime","adjusted","neutral"):
        ceiling = min(ceiling,REGIMES.get(regime,0.))
        if ceiling==0:
            return 0.,False,"regime_stop"
    return ceiling,allow,status


def rank(mode, scores, stocks, reject):
    values = {}
    for s,x in scores.items():
        if s not in stocks:
            reject["outside_scope"] += 1
        elif not finite(x):
            reject["invalid_score"] += 1
        elif x<=0:
            reject["nonpositive"] += 1
        elif mode not in ("fixed","buffer") and not risk_ok(stocks[s]):
            reject["unverified_risk"] += 1
        else:
            val = neutral.adjusted(x,stocks[s]) if mode in ("adjusted","neutral") else float(x)
            if finite(val) and val>0:
                values[s] = val
            else:
                reject["invalid_score"] += 1
    return sorted(values,key=lambda s:(-values[s],s))


def select(mode, ranked, old, ages, refill, prior, sectors, reference):
    """Only scheduled dates may replace incumbents. A catch-up can fill vacancies."""
    replace = 0
    if refill:
        held = [s for s in old if s not in prior["exits"]]
        fresh = [s for s in ranked if s not in old]
        slots = min(prior["refill_n"],SLOTS-len(old))
    elif mode=="fixed":
        return ranked[:SLOTS],0
    else:
        incumbents = [s for s in ranked if s in old]
        fresh = [s for s in ranked if s not in old]
        protected = set(ranked[:KEEP])
        weak = [s for s in incumbents if s not in protected and ages[s]>=ANCHOR]
        replace = min(SWAPS,len(weak),max(0,len(fresh)-(SLOTS-len(incumbents))))
        drop = set(weak[-replace:]) if replace else set()
        held = [s for s in incumbents if s not in drop]
        slots = SLOTS-len(held)
    if mode=="neutral":
        extra = neutral.additions(held,fresh,slots,sectors,reference)
    else:
        extra = fresh[:slots]
    return held+extra,replace


def bounds(mode, names, stocks, old, can_buy, approved):
    caps = {}
    for s in names:
        if s not in stocks:
            continue
        limit = MAX_NAME
        if mode not in ("fixed","buffer"):
            if not risk_ok(stocks[s]):
                continue
            limit = min(limit,VOL_LIMIT/SLOTS/stocks[s]["vol"])
        elif can_buy and s in approved:
            limit = 1./SLOTS
        if not can_buy or s not in approved:
            limit = min(limit,old.get(s,0.))
        if limit>0:
            caps[s] = limit
    return caps


def limit(caps, gross_cap, stocks, risk):
    gross = math.fsum(caps.values())
    if gross <= 0 or gross_cap <= 0:
        return {}
    factor = min(1.,gross_cap/gross)
    if risk:
        exposure = math.fsum(w*abs(stocks[s]["beta"]) for s,w in caps.items())
        if exposure > 0:
            factor = min(factor,BETA_LIMIT/exposure)
    return {s:w*factor for s,w in caps.items() if w*factor > 0}


def fund(plan, old, cash_fraction, memory, reject, *, catchup, paired):
    """Do not release a slot or reinvest a sale before the account confirms it."""
    fresh = [s for s in plan if s not in old]
    free = max(0,SLOTS-len(old))
    blocked = set(fresh[free:])
    if blocked:
        reject["slot_reserved"] += len(blocked)
    needed = math.fsum(max(0.,w-old.get(s,0.)) for s,w in plan.items() if s not in blocked)
    shortage = needed > cash_fraction + 1e-13
    if shortage:
        reject["cash_reserved"] += 1
    if not shortage and not blocked:
        return plan
    sells = math.fsum(max(0.,w-plan.get(s,0.)) for s,w in old.items())
    schedule = sells>EPS and not catchup
    if paired and (blocked or schedule):
        # A transition day may be out of tolerance. Submit sales alone and
        # record the actual sleeve, never claim the eventual allocation.
        funded = {s:min(w,old[s]) for s,w in plan.items() if s in old}
    elif paired:
        # Scale the entire sleeve, preserving neutrality, if there is no
        # further catch-up. Only amounts above inventory need cash.
        lo,hi = 0.,1.
        for _ in range(35):
            mid = (lo+hi)*.5
            purchases = math.fsum(max(0.,w*mid-old.get(s,0.)) for s,w in plan.items())
            if purchases <= cash_fraction:
                lo = mid
            else:
                hi = mid
        funded = {s:w*lo for s,w in plan.items() if w*lo>1e-14}
    else:
        scale = min(1.,cash_fraction/needed) if needed>0 else 1.
        funded = {}
        for s,w in plan.items():
            if s in blocked:
                continue
            current = old.get(s,0.)
            amount = w if w<=current else current+(w-current)*scale
            if amount>0:
                funded[s] = amount
    if schedule:
        memory.update(refill=True,refill_n=sum(s not in funded for s in fresh),
                      exits=sorted(set(old)-set(plan)))
    return funded
