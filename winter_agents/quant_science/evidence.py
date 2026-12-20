"""Outcomes only. No target, threshold or allocation in this module controls an order.

Sharpe, MinTRL and shortfall conventions informed by 51bodila/quant-trading-math 19e5237
(docs/qtmath-LICENSE.txt). Thresholds, chronology and admissibility are local to Winter.
"""
from __future__ import annotations

from statistics import NormalDist
import math
import numpy as np
import pandas as pd

from . import calibration, daily, estimators


def recovery(x):
    """Daily closing equity, first high to trough, first recovery, and longest submerged streak."""
    v=np.r_[1.,np.cumprod(1+x.to_numpy())]
    if not np.isfinite(v).all() or (v<=0).any():
        raise ValueError("淨值路徑無法核對。")
    peak=1.
    high=longest=stretch=worst=before=0
    mdd=0.
    for j,y in enumerate(v):
        if y>=peak:
            peak,high,stretch=y,j,0
        else:
            stretch+=1
            longest=max(longest,stretch)
            if 1-y/peak>mdd:
                worst,before,mdd=j,high,1-y/peak
    hit=next((j for j in range(worst,len(v)) if v[j]>=v[before]),None)
    def label(j):
        return str(x.index[j-1].date()) if j else "期初"
    return dict(total=float(v[-1]-1),mdd=float(mdd),underwater=longest,open_days=stretch,
                peak=label(before),trough=label(worst),recovered=hit is not None,
                recovery_day=label(hit) if hit is not None else None,
                days_from_trough=hit-worst if hit is not None else None,
                days_from_peak=hit-before if hit is not None else None)


def confidence(x,hac,benchmark=None):
    """Daily, excess over zero. Selection benchmark is held fixed for the length diagnostic."""
    a=x.to_numpy(float)
    n=len(a)
    out=dict(n=n,benchmark=benchmark,minimum=None,remaining=None,reason="",confidence=.95)
    if not hac or n<12 or not np.isfinite(a).all() or np.std(a,ddof=1)<=1e-12:
        out["reason"]="可用日數或收益變異不足"
        return out
    s=float(a.mean()/a.std(ddof=1))
    z=(a-a.mean())/a.std()
    v=float(1-s*np.mean(z**3)+s*s*(np.mean(z**4)-1)/4)
    out.update(sr=s,t=s*math.sqrt(n),lo_t=hac["lo_t"],lags=hac["lags"])
    if out["lo_t"] is not None:
        out.update(annual=s*math.sqrt(252),lo_sharpe=out["lo_t"]*math.sqrt(252/n))
    if not v>0:
        out["reason"]="Sharpe 方差無法估算"
        return out
    normal=NormalDist()
    def length(b):
        return 1+v*(normal.inv_cdf(.95)/(s-b))**2 if s>b else None
    out.update(psr=normal.cdf(s*math.sqrt((n-1)/v)),minimum_zero=length(0.))
    if benchmark is None:
        out["reason"]="缺少可比較策略的搜尋基準"
    else:
        out["adjusted"]=normal.cdf((s-benchmark)*math.sqrt((n-1)/v))
        out["minimum"]=length(benchmark)
        if out["minimum"] is None:
            out["reason"]="未超過搜尋基準，按現有估計無有限達標期"
        else:
            out["remaining"]=max(0,math.ceil(out["minimum"])-n)
    return out


def benchmarks(frames):
    """Per-side, fill-only implementation shortfall. Prices include simulated slippage already.

    A buy decision has an explicit signal close. A rule/timeout sale uses the preceding observed
    close only if adjacent. Stops, auction exits, marks and missing intervals get no invented price.
    The following six bars are ex-post diagnostics and never enter the feature matrix.
    """
    reports={}
    for s,f in frames.items():
        typical=(f.high+f.low+f.close)/3
        volume=f.volume.where(f.volume>0)
        def window(x):
            return x.rolling(6).sum().shift(-5)
        length=pd.Timedelta(minutes=25)
        t=f.index.to_series()
        ok=t.shift(-5)-t==length
        vwap=(window(typical*volume)/window(volume)).where(ok)
        twap=(window(typical.where(volume.notna()))/6).where(ok)
        reports[s]=(f.index,f.close.to_numpy(),vwap.to_numpy(),twap.to_numpy())
    return reports


def execution(outcome,reports,fee_bps):
    res={}
    for side,sign in (("entry",1),("exit",-1)):
        totals=np.zeros((3,2))
        count=covered=0
        for trade in outcome["trades"]:
            if side=="exit" and trade["reason"] not in ("rule","timeout"):
                continue
            idx,px,vw,tw=reports[trade["symbol"]]
            stamp=pd.Timestamp(trade[side+"_time"]).tz_convert("America/New_York").floor("5min")
            decision=pd.Timestamp(trade["signal"]) if side=="entry" else stamp
            try:
                prev=idx.get_loc(decision-pd.Timedelta(minutes=5))
                i=idx.get_loc(stamp)
            except KeyError:
                continue
            if decision>stamp or i<=prev:
                continue
            fill=trade[side]
            count+=1
            refs=[px[prev]]
            if np.isfinite(vw[i]) and np.isfinite(tw[i]):
                refs.extend([vw[i],tw[i]])
                covered+=1
            for j,ref in enumerate(refs):
                amount=trade["shares"]
                totals[j]+=amount*np.array([sign*(fill-ref)+fill*fee_bps/1e4,ref])
        def bp(j):
            return round(float(1e4*totals[j,0]/totals[j,1]),6) if totals[j,1]>0 else None
        res[side]=dict(filled=len(outcome["trades"]),matched=count,omitted=len(outcome["trades"])-count,
             window_matches=covered,shortfall_bp=bp(0),vwap_bp=bp(1),twap_bp=bp(2),
             shortfall_cash=round(float(totals[0,0]),6) if count else None)
    return dict(**res,bars=6,fees_included=True,unfilled_opportunity_cost=None,
                basis="已成交可配對部分。落差正值為成本，VWAP/TWAP 用成交棒起六根連續五分鐘典型價。")


def _weights(cov):
    """Capped long-only GMV by projected gradient. Refuse unstable or unconverged results."""
    if (cov.ndim!=2 or cov.shape[0]!=cov.shape[1] or len(cov)<3 or not np.isfinite(cov).all()
            or not np.allclose(cov,cov.T,atol=1e-14,rtol=1e-10)):
        return None
    top=np.linalg.eigvalsh(cov)
    if top[-1]<=1e-16 or top[0]<top[-1]*1e-8:
        return None
    w=np.full(len(cov),1./len(cov))
    for _ in range(400):
        q=w-cov@w/top[-1]
        a,b=q.min()-.4,q.max()
        for _ in range(43):
            mid=(a+b)/2
            if np.clip(q-mid,0,.4).sum()>1:
                a=mid
            else:
                b=mid
        u=np.clip(q-(a+b)/2,0,.4)
        if np.max(np.abs(u-w))<1e-9:
            return u/u.sum()
        w=u
    return None


def allocation(panel):
    """Prior 63 days, every 21 closes. Compare realized risk on subsequent complete blocks.
    Never splice incomplete periods into an equity curve and never write weights to a broker.
    """
    data=panel["close"].pct_change(fill_method=None)
    matrix=data.to_numpy(float)
    n=matrix.shape[1]
    records=[]
    references=[]
    for i in range(63,len(data),21):
        sample=matrix[i-62:i+1]
        valid=sample[np.isfinite(sample).all(1)]
        date=str(data.index[i].date())
        if len(valid)<42 or n<3:
            records.append(dict(date=date,status="insufficient"))
            continue
        cov,shrink=estimators.shrink_cov(valid)
        raw=np.cov(valid,rowvar=False)
        condition=float(np.linalg.cond(raw))
        w=_weights(cov)
        if w is None:
            records.append(dict(date=date,status="unstable"))
            continue
        equal=np.full(n,1./n)
        var=float(w@cov@w)
        if var>equal@cov@equal+1e-12 or w.max()>.400000001 or w.min()<0 or abs(w.sum()-1)>1e-8:
            raise ValueError("最小方差組合超出約束。")
        references.append(dict(returns=valid.tolist(),matrix=cov,shrink=shrink))
        item=dict(date=date,n=len(valid),shrink=shrink,status="ok",
                  raw_condition=condition if np.isfinite(condition) else None,
                  condition=float(np.linalg.cond(cov)),variance=var,weights=dict(zip(data.columns,w.tolist())))
        future=matrix[i+1:i+22]
        if len(future)==21 and np.isfinite(future).all():
            def realized(target):
                nav=np.r_[1.,np.cumprod(1+future,axis=0)@target]
                return float(np.std(np.diff(nav)/nav[:-1],ddof=1))
            item.update(realized=realized(w),equal=realized(equal),end=str(data.index[i+21].date()))
        records.append(item)
    good=[r for r in records if "realized" in r]
    return dict(rebalances=records,cap=.4,blocks=len(good),lower=sum(r["realized"]<r["equal"] for r in good),
                scope="限開發診斷，股票等權與限權最小方差比較。只評後續完整 21 日未扣費風險。"),references


def _segments(a):
    cuts=np.diff(np.r_[False,np.isfinite(a),False].astype(int))
    yield from (a[i:j] for i,j in zip(*[np.flatnonzero(cuts==v) for v in (1,-1)]) if j-i>=40)


def verification(tables,rows,*,market=None):
    """Numeric replicas, never a second vote on a held-out trading sample."""
    from .lab import _worker
    pairs=[]
    tests=[]
    forecasts=[]
    portfolio=[]
    variances=[]
    n=0
    if market:
        panel,bank,allocation,portfolio=market
        variances=[r["variance"] for r in allocation["rebalances"] if r["status"]=="ok"]
        x=np.log(panel["close"])
        peer=daily._other(x)
        if not (x.index.equals(bank["coint"].index) and x.columns.equals(bank["coint"].columns)):
            raise ValueError("協整核對的日期或股票範圍不一致。")
        for k in x:
            sample=bank["coint"][k].to_numpy()
            valid=np.flatnonzero(np.isfinite(sample))
            for i in valid[np.unique(np.linspace(0,len(valid)-1,min(len(valid),3),dtype=int))]:
                pair=np.column_stack([x[k].to_numpy(),peer[k].to_numpy()])[i-63:i+1]
                pairs.append(pair.tolist())
                tests.append(float(sample[i]))
            if "garch_fit" in bank:
                error=x[k].diff()/bank["garch_fit"][k].shift()
                span=max(_segments(error.to_numpy()),key=len,default=None)
                if span is not None:
                    forecasts.append(span.tolist())
        n=len(tests)
    if market and not tests:
        # Numerical smoke control, not a claimed test on unavailable market data.
        a=np.random.default_rng(9181).standard_normal((64,2)).cumsum(0)
        tests.append(float(estimators.stationarity(a[:,0],a[:,1])[2][-1]))
        pairs.append(a.tolist())
    paths=[dict(path=list(tables[k].astype(float)),benchmark=rows[k]["evidence"]["benchmark"],
                totals=rows[k].get("trade_totals")) for k in tables]
    result=_worker(dict(op="verify",pairs=pairs,returns=paths,
                        portfolios=[dict(returns=a["returns"]) for a in portfolio],
                        residuals=forecasts),reference=True)
    errors=[]
    checks=0
    def compare(label,x,y,atol=2e-8):
        nonlocal checks
        checks+=1
        if x is None and y is None:
            return
        if x is None or y is None or not math.isclose(x,y,rel_tol=1e-6,abs_tol=atol):
            errors.append(label)
    def match(label,xx,yy,atol=2e-8):
        if len(xx)!=len(yy):
            errors.append(label+".length")
        for i,(x,y) in enumerate(zip(xx,yy)):
            compare(f"{label}.{i}",x,y,atol)
    match("MacKinnon",calibration.CRITICAL,result["critical"],1e-10)
    match("Engle-Granger",tests,result["statistics"])
    match("GMV",variances,[r["variance"] for r in result["risk"]],1e-11)
    for j,(left,right) in enumerate(zip(portfolio,result["risk"])):
        checks+=1
        matrix=np.asarray(right["matrix"],float)
        if matrix.shape!=left["matrix"].shape or not np.allclose(matrix,left["matrix"],rtol=2e-7,atol=1e-12):
            errors.append(f"covariance.{j}")
        if np.ptp(np.linalg.eigvalsh(left["matrix"]))>1e-10:
            compare(f"shrinkage.{j}",left["shrink"],right["shrink"])
    if (len(result["metrics"])!=len(paths) or len(result["integrated"])!=len(pairs)
            or len(result["residuals"])!=len(forecasts)):
        errors.append("missing_reference")
    for k,got in zip(tables,result["metrics"]):
        item=rows[k]
        r=item["recovery"]
        expect={t:r[t] for t in ("total","mdd","underwater")}
        expect.update(var=item["var95_pct"]/100,es=item["es95_pct"]/100)
        if item.get("trade_totals") is not None:
            expect["kelly"]=item["quarter_kelly"]
        e=item["evidence"]
        if "sr" in e:
            expect.update({t:e[t] for t in ("sr","t","lo_t","psr","adjusted") if t in e})
            if "adjusted" in e:
                expect["minimum"]=e["minimum"]
        if set(expect)!=set(got):
            errors.append(k+".fields")
        for key in expect:
            compare(k+"."+key,expect[key],got.get(key),5.01e-7 if key=="kelly" else 2e-8)
    plausible=result["integrated"][:n]
    residuals=result["residuals"]
    return dict(passed=not errors and bool(paths),mismatches=errors,checks=checks,paths=len(paths),
                environment=result["environment"],allocations=len(variances),
                coint=dict(n=n,synthetic=bool(tests and not n),critical=calibration.CRITICAL,
                           plausible=sum(plausible),passed=sum(t<calibration.CRITICAL[1] and good
                               for t,good in zip(tests,plausible)),
                           basis="每股最多三窗。雙方水準 ADF 不拒絕、差分拒絕單根才解讀 5% 協整檢驗。"),
                innovations=dict(records=residuals,flagged=sum(r["squared_p"] is not None and r["squared_p"]<.05 for r in residuals),
                           basis="每股最長連續自估 GARCH 標準化殘差平方，五階 Ljung–Box。只作假設診斷。"))
