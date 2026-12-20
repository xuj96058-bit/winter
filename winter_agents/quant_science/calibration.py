"""Dated challengers for the existing fixed models. The lab, not the author, owns the fit."""
from __future__ import annotations

from datetime import date
import math
import numpy as np
import pandas as pd

from . import catalog,estimators

# MacKinnon (2010), N=2, constant in the levels regression, 64 levels / 63 changes.
# See 51bodila/quant-trading-math 19e5237, docs/qtmath-LICENSE.txt. Verified against statsmodels.
CRITICAL=[b+c/63+d/63**2 for b,c,d in (
    (-3.89644,-10.9519,-33.527),(-3.33613,-6.1101,-6.823),(-3.04445,-4.2412,-2.720))]
POLICY=dict(first=126,stride=84,window=210,inner=21,states=[2,3,4],garch_starts=2,
            scale=100,order="volatility",asof="completed_close",hmm_rule="bic_cap_paired_se_three_blocks",
            iid_comparisons=2,version=1)
FIELDS=("hmm_fit","garch_fit")


def _array(x):
    return np.where(np.isfinite(x),x.astype(object),None).tolist()


def _parameters(m):
    if "hmm" in m:
        h=m["hmm"]
        k=h["k"]
        p,mu,s,init=(np.asarray(h[x],float) for x in ("p","mu","sd","prior"))
        if (k not in POLICY["states"] or p.shape!=(k,k) or any(v.shape!=(k,) for v in (mu,s,init))
            or not np.all(np.isfinite(mu+s+init)) or not (p>0).all() or not np.allclose(p.sum(1),1)
            or not np.isclose(init.sum(),1) or (init<=0).any() or (s<=0).any() or (np.diff(s)<0).any()):
            raise ValueError("HMM 的狀態、順序或轉移概率無效。")
    if "garch" in m:
        w,a,b=m["garch"]["theta"]
        if not (math.isfinite(w) and w>0 and a>=0 and b>=0 and a+b<1):
            raise ValueError("GARCH 參數不穩定。")


def _density(x,mu,s):
    return np.maximum(1e-120,np.exp(-.5*((x-mu)/s)**2)/(s*np.sqrt(2*np.pi)))


def _replay(x,z,dates,history,fixed_h,fixed_g):
    """Same learned weights on new stocks, independent state per series. Gaps reset, never fill."""
    h,g,dh,dg=np.full((4,*x.shape),np.nan)
    m={}
    used=None
    # A future-only slice (forward, artificial stress or witness) gets the last past fit.
    changes=iter(sorted(history))
    stamp=next(changes,None)
    for i,when in enumerate(dates):
        while stamp and stamp<=when:
            used=stamp
            stamp=next(changes,None)
        if used and history[used]["winner"] is not m:
            m=history[used]["winner"]
            _parameters(m)
            if "hmm" in m:
                p,mu,sd,initial=(np.asarray(m["hmm"][k],float) for k in ("p","mu","sd","prior"))
                prior=np.tile(initial,(x.shape[1],1))
            if "garch" in m:
                w,a,b=m["garch"]["theta"]
                v0=w/(1-a-b)
                state=np.full(x.shape[1],v0)
        if "hmm" in m:
            y=z[i]
            ok=np.isfinite(y)
            mass=prior*_density(y[:,None],mu,sd)
            den=mass.sum(1)
            posterior=mass/den[:,None]
            h[i,ok]=posterior[ok,-1]
            if i and used!=when:
                # Compare an actual prediction issued before observing y, never the fitting bar.
                prev=fixed_h[i-1]
                high=estimators.high_prior(prev)
                lo_sd,hi_sd=estimators.HMM_SD
                ref=(1-high)*_density(y,0,lo_sd)+high*_density(y,0,hi_sd)
                valid=ok&np.isfinite(h[i-1])&np.isfinite(ref)&(ref>0)&(prev>=0)&(prev<=1)
                dh[i,valid]=np.log(den[valid])-np.log(ref[valid])
            prior=np.where(ok[:,None],posterior@p,initial)
        if "garch" in m:
            u=x[i]*100.
            ok=np.isfinite(u)
            if i and used!=when:
                ref=(100.*fixed_g[i-1])**2
                valid=ok&np.isfinite(g[i-1])&np.isfinite(ref)&(ref>1e-12)
                v,r=state[valid],ref[valid]
                dg[i,valid]=.5*(np.log(r/v)+u[valid]**2*(1/r-1/v))
            state=np.where(ok,w+a*u*u+b*state,v0)
            g[i,ok]=np.sqrt(state[ok])/100.
    return (h,g),(dh,dg)


def _compare(gain):
    valid=np.isfinite(gain)
    count=valid.sum(axis=1)
    a=np.nansum(gain,axis=1)[count>0]/count[count>0]
    blocks=[round(float(b.mean()),9) for b in np.array_split(a,3) if len(b)]
    return dict(pairs=int(valid.sum()),days=len(a),blocks=blocks,mean=round(float(a.mean()),9) if len(a) else None,
                better=bool(len(a)>=30 and a.mean()>0 and sum(t>0 for t in blocks)>=2))


def apply(r,z,fixed_h,fixed_g,last,locked=None):
    """Fit at predeclared closes inside development only. A frozen replay never invokes fitting."""
    dates=r.index.strftime("%Y-%m-%d").tolist()
    cutoff=last or dates[-1]
    size=sum(t<=cutoff for t in dates)
    x=r.to_numpy(dtype=float)
    y=np.clip(z.to_numpy(dtype=float),-12.,12.)
    if set(r.columns)!=set(z.columns) or not z.columns.equals(r.columns) or not r.index.equals(z.index):
        raise ValueError("學習輸入沒有對齊。")
    if locked is not None:
        frozen=locked["fits"]
        history=frozen["history"]
        if (frozen["asof"]!=cutoff or frozen["policy"]!=POLICY or
                any(date.fromisoformat(t)>date.fromisoformat(cutoff) for t in history)
                or frozen["seal"]!=catalog.fingerprint(history)):
            raise ValueError("參數時間或版本與開發期封存不符。")
    else:
        history={}
        indices=list(range(POLICY["first"]-1,size,POLICY["stride"]))
        if indices:
            from .lab import _worker
            result=_worker(dict(op="learn",r=_array(x[:size]),z=_array(y[:size]),indices=indices),reference=True)
            if len(result["history"])!=len(indices):
                raise ValueError("參數估計缺少登記日期。")
            for i,record in zip(indices,result["history"]):
                if len(record["trials"])!=7:
                    raise ValueError("參數估計嘗試遺漏。")
                record.update(begin=dates[max(0,i-POLICY["window"]+1)],fit_end=dates[i-POLICY["inner"]],
                              inner_start=dates[i-POLICY["inner"]+1])
                history[dates[i]]=record
    values,gains=_replay(x,y,dates,history,fixed_h.to_numpy(),fixed_g.to_numpy())
    if locked is None:
        if history:
            for k,arr in zip(("hmm","garch"),values):
                replay=np.asarray(result[k],dtype=float)
                if replay.shape!=x[:size].shape or not np.allclose(replay,arr[:size],equal_nan=True,rtol=2e-7,atol=1e-10):
                    raise ValueError("跨環境獨立濾波或條件方差核對失敗。")
        compared={k:_compare(a[:size]) for k,a in zip(FIELDS,gains)}
        for k,item in compared.items():
            latest=history[max(history)] if history else {}
            kind=k.removesuffix("_fit")
            item["available"]=kind in latest.get("winner",{})
            item["selection"]=latest.get("selection",{}).get(kind,dict(supported=False,reason="short_sample"))
            item["better"]=item["better"] and item["available"] and item["selection"]["supported"]
        frozen=dict(asof=cutoff,history=history,seal=catalog.fingerprint(history),policy=dict(POLICY),
                    trials=sum(len(v["trials"]) for v in history.values()),
                    evaluations=sum(t["evaluations"] for v in history.values() for t in v["trials"]),
                    compared=compared,
                    verified_cells={k:int(np.isfinite(a[:size]).sum()) for k,a in zip(FIELDS,values)})
    return {k:pd.DataFrame(a,index=r.index,columns=r.columns) for k,a in zip(FIELDS,values)},frozen
