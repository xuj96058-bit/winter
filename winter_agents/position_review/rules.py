"""Apply a single, locked headroom rule to an existing long-only instruction."""
from __future__ import annotations
from collections import Counter,defaultdict
import math
from ..phase11 import portfolio
from ..phase11 import portfolio_risk as outer

RESERVE=.8
E=outer.EPS
SLEEVE=outer.SECTOR_TOL*RESERVE
SENSITIVITY=outer.BETA_TOL*RESERVE
BETA=outer.BETA_LIMIT*RESERVE
NAME=outer.MAX_NAME*RESERVE
SINGLE=outer.VOL_LIMIT/outer.SLOTS*RESERVE


def _max_gross(caps,stock,sector,benchmark):
    """Search the fixed shortlist at a given gross, keeping cash and all rights out of exposures.

    Fill each required sector first, then the remaining room, in ascending and descending
    beta order. For each given gross these give the two reachable extremes. Interpolate
    without extrapolation, preferring the reference beta when inside the interval.
    """
    if not caps or not benchmark["verified"]:
        return {}
    target=benchmark["beta"]
    groups=benchmark["sectors"]
    names=sorted(caps)
    if any(sector.get(s) not in groups or s not in stock for s in names):
        return {}
    if any(share>SLEEVE and g not in {sector[s] for s in names} for g,share in groups.items()):
        return {}
    order=sorted(names,key=lambda s:(stock[s]["beta"],s))
    def side(order,gross):
        available={s:caps[s]/gross for s in names}
        w=dict.fromkeys(names,0.)
        own=defaultdict(float)
        for band in (-SLEEVE,SLEEVE):
            for s in order:
                g=sector[s]
                capacity=max(0.,groups[g]+band-own[g])
                amount=min(available[s]-w[s],capacity,max(0.,1.-math.fsum(w.values())))
                if amount>0.:
                    w[s]+=amount
                    own[g]+=amount
            if band<0 and any(own[g]+SLEEVE<v-2.e-13 for g,v in groups.items()):
                return None
        if abs(math.fsum(w.values())-1.)>2.e-13:
            return None
        return w,math.fsum(w[s]*stock[s]["beta"] for s in names)
    def solve(gross):
        a,b=side(order,gross),side(order[::-1],gross)
        if a is None or b is None:
            return None
        lo,hi=a[1],b[1]
        if lo>target+SENSITIVITY+1.e-13 or hi<target-SENSITIVITY-1.e-13:
            return None
        share=min(1.,max(0.,(target-lo)/(hi-lo))) if hi>lo else 0.
        return {s:gross*((1.-share)*a[0][s]+share*b[0][s]) for s in names}
    low,high=0.,math.fsum(caps.values())
    if high<=E:
        return {}
    answer=solve(high)
    if answer is None:
        for _ in range(32):
            probe=(low+high)/2
            attempt=solve(probe)
            if attempt is None:
                high=probe
            else:
                answer=attempt
                low=probe
        if low<=E:
            return {}
    return {s:w for s,w in answer.items() if w>0.}


def tighten(state,sectors,instruction,relative):
    if not instruction:
        return {}
    stocks=state["stocks"]
    if any(not outer.finite(v) or v<0 or not outer.risk_ok(stocks.get(s)) for s,v in instruction.items()):
        raise ValueError("不允許未核實風險或無效的目標。")
    if len(instruction)>outer.SLOTS or math.fsum(instruction.values())>1.+E:
        raise ValueError("原目標超出資金或持股名額。")
    cap={s:min(w,NAME,SINGLE/stocks[s]["vol"]) for s,w in instruction.items() if w>E}
    bounded=_max_gross(cap,stocks,sectors,outer.benchmark(state,sectors)) if relative else cap
    value=math.fsum(v*abs(stocks[s]["beta"]) for s,v in bounded.items())
    scale=BETA/value if value>BETA else 1.
    bounded={s:v*scale for s,v in bounded.items()}
    if not bounded or math.fsum(bounded.values())<=E:
        return {}
    if any(w<0 or w>cap[s]+E for s,w in bounded.items()):
        raise ArithmeticError("內層控制不可擴大原目標。")
    audit=portfolio.audit(state,bounded,sectors)
    if (not audit["risk_limits"] or audit["abs_beta"]>BETA+E or audit["largest"]>NAME+E
        or audit["vol_budget"]>RESERVE*outer.VOL_LIMIT+E
        or relative and (not audit["neutral"] or abs(audit["beta_gap"])>SENSITIVITY+E or audit["sector_gap"]>SLEEVE+E)):
        raise ArithmeticError("預留目標不符合新的內層限制。")
    return bounded


def target(action,view,state,sectors,relative):
    proposal=action["targets"]
    held=view["weights"]
    # No new exposure between original reviews. A drifting neutral portfolio can only reduce.
    breach=bool(relative and held and not portfolio.audit(state,held,sectors)["neutral"])
    if proposal is None and not breach:
        return None
    if proposal is None:
        proposal=held
    result=tighten(state,sectors,proposal,relative)
    buys=math.fsum(max(0.,v-held.get(s,0.)) for s,v in result.items())
    if (buys>view["cash"]/view["nav"]+E or math.fsum(result.values())>action["gross_cap"]+E
        or len(held.keys() | result.keys())>outer.SLOTS):
        raise ArithmeticError("超過可用資金、原風險或名額。")
    return result


def deviations(state,weights,sectors,relative):
    """Attribute outer-limit violations to unrounded closing weights. Counts can overlap."""
    if not weights:
        return [],None
    stocks=state["stocks"]
    missing=[s for s in weights if not outer.risk_ok(stocks.get(s))]
    issues=[]
    if max(weights.values())>outer.MAX_NAME+E:
        issues.append("name")
    if math.fsum(weights.values())>1+E or len(weights)>outer.SLOTS:
        issues.append("gross")
    excess=None
    if missing:
        issues.append("risk_unknown")
    else:
        terms=[w*stocks[s]["vol"] for s,w in weights.items()]
        excess=max(0.,max(terms)-outer.VOL_LIMIT/outer.SLOTS)
        if excess>E:
            issues.append("single_vol")
        if math.fsum(terms)>outer.VOL_LIMIT+E:
            issues.append("total_vol")
        if math.fsum(w*abs(stocks[s]["beta"]) for s,w in weights.items())>outer.BETA_LIMIT+E:
            issues.append("beta")
    report=portfolio.audit(state,weights,sectors)
    if report["risk_limits"]!=bool(not issues):
        raise ArithmeticError("持倉超限分解與外層審計不一致。")
    if relative and not report["neutral"]:
        issues.append("relative")
    return issues,excess


def attribute(book,states,sectors,relative):
    counts=Counter()
    seen=observed=bad=0
    excess=[]
    for day in book["daily"]:
        if not day["valid"] or not day["weights"]:
            continue
        stamp=day["day"]
        state=states[stamp]
        if relative:
            state=portfolio.verified_state(state,sectors[stamp])
        seen+=1
        causes,over=deviations(state,day["weights"],sectors[stamp],relative)
        counts.update(causes)
        bad+=int(any(k!="relative" for k in causes))
        if over is not None:
            observed+=1
            excess.append(over)
    return dict(invested=seen,evaluable=observed,violations=bad,causes=dict(counts),
                largest_single_vol_excess=max(excess,default=None),risk_share=(seen-bad)/seen if seen else None,
                neutral_share=(seen-counts["relative"])/seen if relative and seen else None)
