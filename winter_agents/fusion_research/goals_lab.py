"""Build maturity-stamped counterfactual targets on the original price, capacity and fee tape."""
from __future__ import annotations
import math
import numpy as np
import pandas as pd
from . import (targets,modeling,retest,comparison,followup,diagnostic as dg,research_design as rd)
from .boundary import require
SPEC=dict(horizon=rd.OPERATING['intervals'],prices='open t+1 through open t+h+1. Missing quote, membership or capacity implies unlabelled.',
           mark='never form a target with knowledge beyond its stated liquidation date',
           net='liquidity and actual entry and sale fees',probability='indicator of positive net, score fitted probability minus .5',
           downside='negative worst close-to-entry shortfall in holding period including exit. Ranking above the same-day median.',
           rank='midrank on known eligible cross-section. Only windows sharing the same maturity.',
           risk_adjusted='net divided by ex-ante twenty-session volatility, floor .001',
           hold='value of keeping the position to scheduled exit instead of selling at the opening',
           blend='arithmetic mean of daily centred fractional ranks where both forecasts are available; no hindsight scaling')
def horizon(ds,h):
    require(type(h) is int and h in SPEC['horizon'],'不支援這個預測期')
    n=len(ds.run.names)
    dates=pd.DatetimeIndex(ds.panel.day.unique())
    liq=targets.Liquidity(ds.panel,dates)
    shape=(len(dates),n)
    op=ds.panel.open.to_numpy(float).reshape(shape)
    close=ds.panel.close.to_numpy(float).reshape(shape)
    member=ds.panel.member.to_numpy(bool).reshape(shape)
    possible=ds.frame.eligible.to_numpy(bool).reshape(shape)
    i,j=np.nonzero(possible[:max(0,len(dates)-h-1)])
    a=i+1
    z=a+h
    begin=op[a,j]
    end=op[z,j]
    leg=lambda k:tuple(v[k,j] for v in (liq.adv,liq.sigma,liq.spread))
    net,hold,gross,units,ok=targets.legs(begin,end,leg(a),leg(z),liq.rates)
    miss=~member|~np.isfinite(close)|(close<=0)
    prefix=np.vstack((np.zeros(n,int),miss.cumsum(axis=0)))
    ok &= prefix[z+1,j]==prefix[a,j]
    minpx=end.copy()
    for lag in range(h):minpx=np.minimum(minpx,close[a+lag,j])
    with np.errstate(all='ignore'):worst=np.minimum(0.,minpx/begin-1.)
    idx=np.flatnonzero(ok)
    require(len(idx)>0 and np.isfinite(worst[idx]).all(),'沒有可驗收的已到期觀測')
    checks=idx[np.linspace(0,len(idx)-1,min(61,len(idx)),dtype=int)]
    for t in checks:
        buy=liq.settle('base',begin[t],targets.SIZE,0.,liq.history(a[t],j[t]),0.)
        sell=liq.settle('base',end[t],0.,buy['filled'],liq.history(z[t],j[t]),0.)
        actual=((end[t]-begin[t])*buy['filled']-math.fsum(buy['fees'].values())-math.fsum(sell['fees'].values()))/targets.SIZE
        require(abs(actual-net[t])<1.e-10 and abs(sell['filled']+buy['filled'])<1.e-9,'不同持有期的費率不一致')
    def scatter(v):
        y=np.full(shape,np.nan)
        y[i[ok],j[ok]]=v[ok]
        return y.ravel()
    stamp=np.full(shape,np.datetime64('NaT','D'))
    stamp[i[ok],j[ok]]=dates.to_numpy(dtype='datetime64[D]')[z[ok]]
    out=pd.DataFrame(dict(target=scatter(net),gross=scatter(gross),hold=scatter(hold),downside=scatter(worst),
                          label_end=pd.to_datetime(stamp.ravel())))
    require((out.target.isna()==out.label_end.isna()).all() and not out.target.iloc[-(h+1)*n:].notna().any(),'到期日或結尾有變')
    return out,dict(horizon=h,eligible=len(i),mature=len(idx),skipped=len(i)-len(idx),fee_checks=len(checks),
                    latest=str(out.label_end.max().date()))
def target(base,frame,tag):
    require(tag in rd.GOAL,'未登記預測目標')
    if tag=='rank':return retest.relative_label(base,frame)
    if tag=='net':return base
    if tag in ('downside','hold'):value=base[tag]
    elif tag=='probability':value=(base.target>0).astype(float).where(base.target.notna())
    elif tag=='risk_adjusted':value=base.target/frame.f_cost_risk20.clip(lower=.001)
    else:raise ValueError('預測目標錯誤')
    z=base.assign(target=value,label_end=base.label_end.where(value.notna()))
    require(not np.isinf(value.to_numpy(float)).any() and (z.target.notna()==z.label_end.notna()).all(),'目標缺少成熟證據')
    return z

def midrank(values,n):
    mat=pd.DataFrame(np.asarray(values,float).reshape(-1,n))
    count=mat.notna().sum(axis=1)
    out=(mat.rank(axis=1,method='average')-.5).div(count.where(count>=2),axis=0)-.5
    return out.to_numpy(float).ravel()
def blend(left,right,n):
    ok=np.isfinite(left)&np.isfinite(right)
    return (midrank(np.where(ok,left,np.nan),n)+midrank(np.where(ok,right,np.nan),n))*.5
def ic(left,right,n,offset,stride=10):
    x=np.asarray(left,float).reshape(-1,n)[-offset::stride]
    y=np.asarray(right,float).reshape(-1,n)[-offset::stride]
    rows=[]
    for a,b in zip(x,y):
        valid=np.isfinite(a)&np.isfinite(b)
        if valid.sum()<comparison.DESIGN['min_stocks']:continue
        ranks=pd.DataFrame({'a':a[valid],'b':b[valid]}).rank().to_numpy(float)
        v=comparison.correlation(ranks-ranks.mean(axis=0))
        if v is not None:rows.append(v)
    return dict(anchors=len(x),ranked=len(rows),mean=dg.mean(rows),positive=sum(t>0 for t in rows))
def predict(ds,source,design,stored):
    frame,groups,inventory=modeling.setup(ds)
    labs,audit=targets.calculate(ds)
    require(audit==source['target_audit'],'成本標籤已變')
    n=len(ds.run.names)
    parent=stored[design['parent']]
    h=design['horizon']
    y,info=horizon(ds,h)
    if h==10:
        original=labs['cost']
        require(np.array_equal(original.target.to_numpy(),y.target.to_numpy(),equal_nan=True)
            and original.label_end.equals(y.label_end),'跨期標籤不能重現原十日淨回報')
    if design['family']=='blend':
        second=stored[design['second']]
        scores=blend(parent,second,n)
        stats=dict(algorithm='rank_mean',separate_scores=ic(parent,second,n,len(ds.days)),requested=2,exploratory=False,
            base1=modeling.fingerprint_array(parent),base2=modeling.fingerprint_array(second),folds=[])
        selected=labs['cost']
    else:
        tag=design['target']
        selected=target(y,frame,tag)
        labs['trial']=selected
        spec=(design['learner'],tuple(design['blocks']),'trial')
        raw,stats=modeling.model(ds,frame,groups,labs,spec)
        require(not stats['exploratory'] and all(row['last_label']<row['price_cutoff']<row['first_forecast']
                for row in stats['folds']),'資料或訓練截止日不符')
        if tag=='probability':scores=np.clip(raw,0.,1.)-.5
        elif tag=='downside':scores=midrank(raw,n)
        elif design['transform']=='hurdle':
            require(tag=='net','成本只可從淨收益扣除')
            scores=raw-2*frame.f_cost_entry.to_numpy(float)
        else:scores=raw
    require(not np.isinf(scores).any() and not (np.isfinite(scores)&~np.isfinite(stored['price'])).any(),'分數越界')
    info.update(goal=design['target'],signal_vs_goal=ic(scores,selected.target,n,len(ds.days),max(10,h)),
            original_vs_goal=ic(parent,selected.target,n,len(ds.days),max(10,h)),
            price_vs_goal=ic(stored['price'],selected.target,n,len(ds.days),max(10,h)),
            availability=int(np.isfinite(scores).sum()),parent_count=int(np.isfinite(parent).sum()),
            signal=modeling.fingerprint_array(scores))
    return scores,stats,info,labs
