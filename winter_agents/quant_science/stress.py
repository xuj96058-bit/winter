"""Reproducible artificial US sessions. No market I/O, fitting, orders or sample registrations."""
from __future__ import annotations

from datetime import date
import numpy as np
import pandas as pd

from . import algebra,catalog,daily
from ..lab_data_sources import sessions,close_hour
from ..strategy_rsi import signals,portfolio

REGIMES={"null":"隨機漫步","up":"持續上升","down":"持續下跌","revert":"均值回歸",
         "switch":"波動切換","gap":"隔夜跳空","break":"相關性反轉"}
DAYS=21
SYMBOLS=("SYN1","SYN2","SYN3","SYN4")


def policy(seed):
    return dict(version=1,seeds=[int(catalog.fingerprint([seed,"simulation",j])[:8],16) for j in range(2)],
                days=DAYS,regimes=list(REGIMES),symbols=list(SYMBOLS),warmup=268)


def generate(seed,*,reverse=False,warmup=268):
    """Two separate paths in opposite regime order. All candidates share the exact same tape.

    Common and idiosyncratic Gaussian innovations. Allocate part of each increment to the
    overnight gap, then a conditional Brownian bridge to five-minute ticks. No future input.
    """
    order=list(REGIMES)[::(-1 if reverse else 1)]
    n=warmup+len(order)*DAYS
    k=len(SYMBOLS)
    rng=np.random.default_rng(seed)
    dates=pd.DatetimeIndex(list(sessions("XNYS",date(2015,1,2),date(2025,1,2)))[:n])
    if len(dates)!=n:
        raise ValueError("人工市場暖機長度不適用。")
    lengths=np.array([(60*close_hour("XNYS",d.date())-570)//5 for d in dates])
    bounds=np.r_[0,lengths.cumsum()]
    ids=np.repeat(np.arange(n),lengths)
    within=np.arange(len(ids))-bounds[ids]
    time=(dates[ids]+pd.to_timedelta(570+5*within,unit="min")).tz_localize("America/New_York")
    chunks={}
    level=np.zeros(k)
    increments=np.zeros((n,k))
    volatility=np.full(n,.012)
    gap=rng.normal(0.,.004,(n,k))
    for i in range(n):
        regime="warm" if i<warmup else order[(i-warmup)//DAYS]
        j=(i-warmup)%DAYS
        if i>=warmup and j==0:
            chunks[regime]=slice(int(bounds[i]),int(bounds[i+DAYS]))
            base=level.copy()
        drift={"up":.005,"down":-.005}.get(regime,0.)
        rho=.45
        sign=np.ones(k)
        if regime=="null":
            # Zero expected arithmetic daily change including the overnight variance.
            rho=0.
            drift=-.5*(volatility[i]**2+.004**2)
        elif regime=="revert":
            drift=-.55*(level-base)
        elif regime=="switch":
            volatility[i]=.006 if j<7 or j>16 else .042
        elif regime=="gap":
            if j in (4,14):
                gap[i,:]-=.095 if j==4 else .055
            if j==9:
                gap[i,:]+=.045
        elif regime=="break":
            rho=.94
            if j>=10:
                sign[2:]=-1
        surprise=np.sqrt(rho)*rng.normal()*sign+np.sqrt(1-rho)*rng.normal(size=k)
        increments[i]=drift+volatility[i]*surprise
        level+=gap[i]+increments[i]
    bridge=rng.standard_normal((len(ids),k))*(volatility[ids]/np.sqrt(lengths[ids]))[:,None]
    by_day=np.add.reduceat(bridge,bounds[:-1],axis=0)
    returns=bridge+((increments-by_day)/lengths[:,None])[ids]
    steps=returns.copy()
    steps[bounds[:-1]]+=gap
    close=np.exp(steps.cumsum(0))*np.array([35.,70.,100.,160.])
    op=close*np.exp(-returns)
    extra=rng.exponential(.00035,close.shape)
    high=np.maximum(op,close)*np.exp(extra)
    low=np.minimum(op,close)*np.exp(-extra)
    volume=rng.lognormal(11,.6,close.shape)*(1+30*np.abs(returns))
    frames={s:pd.DataFrame(dict(open=op[:,j],high=high[:,j],low=low[:,j],close=close[:,j],
                                  volume=np.rint(volume[:,j])),index=time) for j,s in enumerate(SYMBOLS)}
    return frames,chunks


def _frozen(locked):
    """Translate only the final development coefficients to the artificial clock."""
    origin="1900-01-01"
    def last(d):
        return {origin:d[max(d)]} if d else {}
    fitted=last(locked["fits"]["history"])
    return dict(asof=origin,history=last(locked["history"]),
                fits=dict(locked["fits"],asof=origin,history=fitted,seal=catalog.fingerprint(fitted)))


def _tape(seed,reverse,plan,frozen,inputs,tick):
    external=sorted(inputs-set(catalog.DEFS))
    warm=max([268]+[catalog.zoo()[k]["min_warmup_bars"]+40 for k in external])
    bars,chunks=generate(seed,reverse=reverse,warmup=warm)
    tick()
    table=daily.panel(bars)
    bank={}
    if inputs:
        bank,_=daily.compute(table,frozen["asof"],frozen,tick=tick)
        for k in external:
            bank[k]=daily.zoo_output(table,k)
    base=min(s.start for s in chunks.values())
    cuts={k:slice(t.start-base,t.stop-base) for k,t in chunks.items()}
    prepared={}
    for s,f in bars.items():
        a=signals.prepare(f,plan).iloc[base:].copy()
        a.loc[a.index[[t.start for t in cuts.values()]],"reset_state"]=True
        prepared[s]=a
        tick()
    return bank,prepared,cuts,warm


def run(plan,registered,locked,attempts,tick):
    """Separate cash book and strategy state per block. Features can use the preceding regime."""
    valid=[a for a in attempts if a.get("train")]
    inputs={k for a in valid for k in a.get("model",{}).get("inputs",[])}
    frozen=_frozen(locked)
    scores={f"V{a['index']+1}":dict(tests=[],breaches=[],errors=0) for a in valid}
    for j,seed in enumerate(registered["seeds"] if valid else []):
        bank,frames,cuts,warm=_tape(seed,j==1,plan,frozen,inputs,tick)
        for a in valid:
            tick()
            summary=scores[f"V{a['index']+1}"]
            try:
                use=frames
                if a.get("model"):
                    spec=a["model"]
                    score=algebra.compute(spec["formula"],{k:bank[k] for k in spec["inputs"]})
                    use=daily.project(score,frames)
                orders=signals.execute(a["source"],use)
                for name,t in cuts.items():
                    part={k:f.iloc[t] for k,f in use.items()}
                    out=portfolio.run(part,{k:v[t] for k,v in orders.items()},plan)
                    m=out["metrics"]
                    case={k:m[k] for k in ("trades","return_pct","drawdown_pct","cost_pct","days","unresolved")}
                    if m["days"]!=DAYS or m["unresolved"] or m["drawdown_pct"]>plan["max_dd"]:
                        summary["breaches"].append(f"{j+1}/{name}")
                    summary["tests"].append(dict(case,scenario=name,path=j+1))
            except (ValueError,ArithmeticError):
                summary["errors"]+=1
    for v in scores.values():
        v.update(active=sum(t["trades"]>0 for t in v["tests"]),
                 worst_dd=max((t["drawdown_pct"] for t in v["tests"]),default=None),
                 passed=not v["breaches"] and not v["errors"] and len(v["tests"])==len(REGIMES)*2)
    return dict(policy=registered,versions=scores,warmup=warm if valid else None,
                evaluations=sum(len(v["tests"]) for v in scores.values()),
                basis="兩條獨立人工路徑，情境順序相反。每段重置資金和策略狀態，指標沿用歷史。只能否決，不能證明有效。")
