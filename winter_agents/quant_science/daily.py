"""Separate the feature clock from the P&L clock. No bfill, no raw vendor scores, no labels."""
from __future__ import annotations

import numpy as np
import pandas as pd
from . import catalog, estimators as est
from ..lab_data_sources import sessions, close_hour

COLS=["open","high","low","close","volume"]


def _calendar(bars):
    a=min(f.index[0].date() for f in bars.values())
    b=max(f.index[-1].date() for f in bars.values())
    idx=pd.DatetimeIndex(list(sessions("XNYS",a,b)))
    if len(idx)>2000 or len(bars)>32 or len(idx)==0:
        raise ValueError("日頻模型輸入超出研究限制。")
    lengths=np.array([(close_hour("XNYS",d.date())*60-570)//5 for d in idx])
    return idx,lengths


def dates(index):
    if not isinstance(index,pd.DatetimeIndex) or index.tz is None:
        raise ValueError("行情缺少交易時區。")
    return index.tz_convert("America/New_York").tz_localize(None).normalize()


def panel(bars):
    """An incomplete session stays missing. Projection uses only the previous session's value."""
    cal,lengths=_calendar(bars)
    starts=np.r_[0,np.cumsum(lengths)[:-1]]
    daily={}
    for symbol in sorted(bars):
        f=bars[symbol][COLS].astype(float)
        idx=f.index.tz_convert("America/New_York")
        day=dates(idx)
        ids=cal.get_indexer(day)
        minutes=idx.hour.to_numpy()*60+idx.minute.to_numpy()-570
        if (not idx.is_unique or not idx.is_monotonic_increasing or (ids<0).any()
            or (minutes<0).any() or (minutes%5!=0).any() or (minutes>=lengths[ids]*5).any()
            or (idx.second!=0).any() or not np.isfinite(f.to_numpy()).all()
            or (f[COLS[:4]]<=0).any().any() or (f.volume<0).any()):
            raise ValueError("五分鐘價格、時段或順序無效。")
        g=f.groupby(day)
        d=g.agg(dict(open="first",high="max",low="min",close="last",volume="sum")).reindex(cal)
        z=np.log(f.close)
        delta=z.groupby(day).diff().fillna(np.log(f.close/f.open))
        d["rv"]=np.sqrt((delta**2).groupby(day).sum())
        d["amount"]=(((f.high+f.low+f.close)/3)*f.volume).groupby(day).sum()
        # Last two completed 48-slot bars, anchored at the start of the registered study.
        slot=starts[ids]+minutes//5
        k=slot//48
        count=np.bincount(k)
        last=(slot%48==47)&(count[k]>=47)
        four=pd.Series(f.close.to_numpy()[last],index=k[last])
        last_id=(starts+lengths)//48-1
        hi=four.reindex(last_id).to_numpy()
        lo=four.reindex(last_id-1).to_numpy()
        d["roc4h"]=hi/lo-1.
        n=np.bincount(ids,minlength=len(cal))
        closing=np.zeros(len(cal),bool)
        closing[ids[minutes==(lengths[ids]-1)*5]]=True
        opening=np.zeros(len(cal),bool)
        opening[ids[minutes==0]]=True
        # Each measurement has its own clock. An incomplete intraday path cannot invalidate
        # an actually observed close, nor can a partial path pretend to supply a full day's RV.
        d.loc[(n<.97*lengths)|~closing|~opening,["high","low","volume","amount","rv"]]=np.nan
        d.loc[~closing,["close","roc4h"]]=np.nan
        d.loc[~opening,"open"]=np.nan
        daily[symbol]=d
    return {key:pd.DataFrame({s:f[key] for s,f in daily.items()},index=cal) for key in (*COLS,"rv","amount","roc4h")}


def _other(x):
    if len(x.columns)<2:
        return x*np.nan
    return x.rsub(x.sum(axis=1,min_count=len(x.columns)),axis=0)/(len(x.columns)-1)


def _divide(a,b):
    return a/b.where(b.abs()>est.EPS)


def existing(close):
    """Delegate to Winter's pinned research math on contiguous complete inputs only.

    Retain numerical cross-sectional scores. Never delegate allocation, execution or time selection.
    """
    from .. import quant_papers
    out={k:pd.DataFrame(np.nan,index=close.index,columns=close.columns) for k in ("tsmom","bab","statarb")}
    valid=np.r_[False,np.isfinite(close.to_numpy()).all(1),False]
    changes=np.diff(valid.astype(int))
    for first,end in zip(np.flatnonzero(changes==1),np.flatnonzero(changes==-1)):
        if end-first<61:
            continue
        a=np.ascontiguousarray(close.iloc[first:end].to_numpy())
        r=a[1:]/a[:-1]-1
        m=r.mean(axis=1)
        if a.shape[1]>=2:
            z,_=quant_papers._residual_scores(r,m,60)
            out["statarb"].iloc[first+60:end]=-z
        if len(a)>252:
            out["tsmom"].iloc[first+252:end]=quant_papers._tsmom(a,r,252)
            if a.shape[1]>=2:
                out["bab"].iloc[first+252:end]=quant_papers._bab(r,m,252)
    return out


def compute(d,train_last,locked=None,*,tick=lambda:None):
    """Return histories known at each close and all dated parameters to freeze."""
    close=d["close"]
    price=np.log(close)
    r=price.diff()
    volume=d["volume"]
    amplitude=np.log(d["high"]/d["low"])
    ew=np.sqrt((r*r).ewm(alpha=.06,adjust=False,min_periods=12,ignore_na=False).mean()).where(r.notna())
    z=_divide(r,ew.shift())
    other=_other(price)
    reference=other.diff()
    from .algebra import _flow
    transfer=_flow(reference,r)-_flow(r,reference)
    beta=_divide(r.rolling(40).cov(reference),reference.rolling(40).var())
    intercept=r.rolling(40).mean()-beta*reference.rolling(40).mean()
    resid=r-intercept.shift()-beta.shift()*reference
    adv=d["amount"].rolling(20).mean()
    h,js,mi=est.information(r)
    risk,pca=est.common(r)
    wrap=lambda a:pd.DataFrame(a,index=r.index,columns=r.columns)
    out=dict(mom=price.diff(20),ret=r,gap=np.log(d["open"]/close.shift()),volume=_divide(volume,volume.rolling(20).mean()),
             range=amplitude,rv=d["rv"],ewma=ew,roc4h=d["roc4h"],entropy=h,js=js,mi=mi,beta=beta,resid=resid,
             parkinson=np.sqrt((amplitude**2).rolling(20).mean()/(4*np.log(2))),
             efficiency=_divide(price.diff(20),r.abs().rolling(20).sum()),
             drawdown=close/close.rolling(21).max()-1,
             amihud=_divide(close.pct_change(fill_method=None).abs(),d["amount"]/1e6).rolling(20).mean(),
             impact=1e4*.5*r.rolling(20).std()*np.sqrt(10000./adv.where(adv>0)),
             vr=_divide(price.diff(5).rolling(60).var(),5*r.rolling(60).var()),
             shrink=wrap(risk),pca=wrap(pca),peer=reference,transfer=transfer)
    more={}
    for s in close.columns:
        tick()
        a=price[s].to_numpy()
        b=r[s].to_numpy()
        v=ew[s].to_numpy()
        vals=dict(kalman=est.kalman(a,v),adaptive=est.kalman(a,v,True),hurst=est.variogram(a),
                  har=est.har(d["rv"][s].to_numpy()))
        vals["hurst_rs"],vals["dfa"]=est.scaling(b)
        vals["hmm"],vals["cusum"],vals["hawkes"],vals["garch"]=est.states(b,z[s].to_numpy())
        vals["adf"],vals["kpss"],vals["coint"],vals["ou"],vals["half"]=est.stationarity(a,other[s].to_numpy())
        for name,values in vals.items():
            more.setdefault(name,{})[s]=values
    out.update({k:pd.DataFrame(v,index=r.index) for k,v in more.items()})
    models,weights=est.supervised(out,r,train_last=train_last,locked=locked)
    out.update(models)
    from . import calibration
    tick()
    learned,weights["fits"]=calibration.apply(r,z,out["hmm"],out["garch"],train_last,locked)
    out.update(learned)
    tick()
    out.update(existing(close))
    if set(out)!=set(catalog.DEFS):
        raise ValueError("模型註冊表與計算核心不一致。")
    for k,f in out.items():
        f=f.replace([np.inf,-np.inf],np.nan).where(close.notna())
        n=catalog.DEFS[k][2]
        f.iloc[:n-1]=np.nan
        out[k]=f
    return out,weights


def zoo_output(d,key):
    """Use Winter's pinned, offline, separate Vibe worker. Every score sees its own prefix."""
    from ..vibe_factor_worker import required_fields,MAX_SIGNALS
    from ..vibe_factors import _request
    meta=catalog.zoo().get(key)
    if not meta or not catalog.compatible(meta,len(d["close"])):
        raise ValueError("外部因子未登記、缺乏支援或暖機不足。")
    ref=d["close"]
    dates=ref.index.strftime("%Y-%m-%d").tolist()
    fields=required_fields(meta)
    block={}
    for k in sorted(fields):
        val=ref.pct_change(fill_method=None) if k=="returns" else d[k]
        block[k]=val.astype(object).where(np.isfinite(val),None).values.tolist()
    raw=[]
    try:
        for start in range(0,len(dates),MAX_SIGNALS):
            end=min(len(dates),start+MAX_SIGNALS)
            request=dict(op="extended",id=key,panel={k:r[:end] for k,r in block.items()},
                         dates=dates[:end],symbols=list(ref.columns),points=list(range(start,end)))
            chunk=_request(request,timeout=60)
            if not isinstance(chunk,list) or len(chunk)!=end-start or any(
                    not isinstance(row,list) or len(row)!=len(ref.columns) for row in chunk):
                raise ValueError("外部因子回傳維度有誤。")
            raw.extend(chunk)
    except (RuntimeError,TypeError,OSError):
        raise ValueError("外部因子運算失敗或逾時。") from None
    result=pd.DataFrame(raw,index=ref.index,columns=ref.columns,dtype=float)
    return result.replace([np.inf,-np.inf],np.nan).where(ref.notna())


def project(score,frames):
    """Clock lock. Scores computed with today's close reach the strategy tomorrow, even at the open."""
    result={}
    shifted=score.shift(1)
    for s,frame in frames.items():
        if s not in shifted.columns:
            raise ValueError("研究結果缺少標的。")
        days=dates(frame.index)
        if not days.isin(shifted.index).all():
            raise ValueError("研究訊號和成交日曆未對齊。")
        f=frame.copy(deep=False)
        f["qs_score"]=shifted[s].reindex(days).to_numpy()
        result[s]=f
    return result
