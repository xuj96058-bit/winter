"""Feasible isolated round trips. Full account replay remains the decision measure."""
import math
import numpy as np
import pandas as pd
from ..alpha_lab.phase10.ten_exec_cost import Liquidity,CAPITAL
from ..phase11 import portfolio_risk as risk
from .boundary import require

SIZE=CAPITAL/risk.SLOTS
DESIGN=dict(reference_usd=SIZE,hold=10,fixed_entry='next_open',scheduled_exit='open_after_10_closes',
    adaptive_exit='first_open_after_missing_risk_or_binding_regime_stop_or_10_closes',
    fee='Phase 10 Liquidity two independent legs, verified against settlement',
    no_credit='partial capacity or missing entries/exits do not create fictitious returns',
    isolated=True,validation='full account including pending sales, cash, constraints, forced exits',
    incumbent='increment vs selling at first opening, including avoided sale fee',
    replacement='net buy less hold value',size='cash and risk capped after forecast')

def fee(mark,size,adv,sigma,spread,rates,friction=1.,selling=False):
    impact=rates['impact_k']*sigma*np.sqrt(size/np.maximum(1.,adv/mark))
    bp=rates['commission_bps']+rates['slippage_bps']+spread/2+(rates['sell_tax_bps'] if selling else 0.)
    return mark*size*friction*(impact+bp/10000)
def legs(op,op2,h1,h2,rates,*,usd=SIZE,friction=1.,liquidity=1.):
    """Full capacity only. Match the fee reserve on the actual number of shares."""
    adv,sig,sp=h1
    adv2,sig2,sp2=h2
    adv,adv2=adv*liquidity,adv2*liquidity
    with np.errstate(all='ignore'):
        want=usd/op
        cap=adv*rates['participation']/op
        fee0=fee(op,want,adv,sig,sp,rates,friction)
        units=want*usd/(usd+fee0)
        buy=fee(op,units,adv,sig,sp,rates,friction)
        sell=fee(op2,units,adv2,sig2,sp2,rates,friction,True)
        avoided=fee(op,units,adv,sig,sp,rates,friction,True)
        gross=(op2-op)*units/usd
        net=gross-(buy+sell)/usd
        hold=gross+(avoided-sell)/usd
        cap2=adv2*rates['participation']/op2
        ok=(op>0)&(op2>0)&(adv>0)&(adv2>0)&(sig>=0)&(sig2>=0)&(sp>0)&(sp2>0)&(want<=cap)&(units<=cap2)
        ok=ok&np.isfinite(net)&np.isfinite(hold)&np.isfinite(units)&(units>0)
    return net,hold,gross,units,ok

def actual_cost_at_close(ds):
    """Ex-ante one-way estimate from history available at the same close. No next opening price."""
    n=len(ds.run.names)
    days=pd.DatetimeIndex(ds.panel.day.unique())
    liq=Liquidity(ds.panel,days)
    def unshift(a):return np.vstack((a[1:],np.full((1,n),np.nan))).ravel()
    adv,sigma,spread=tuple(unshift(v) for v in (liq.adv,liq.sigma,liq.spread))
    close=ds.panel.close.to_numpy(float)
    with np.errstate(all='ignore'):
        cost=fee(close,SIZE/close,adv,sigma,spread,liq.rates)/SIZE
    return pd.DataFrame(dict(f_cost_entry=cost,f_cost_spread=spread,f_cost_adv=np.log1p(adv),
                    f_cost_risk20=sigma))

def calculate(ds):
    n=len(ds.run.names)
    dates=pd.DatetimeIndex(ds.panel.day.unique())
    shape=(len(dates),n)
    liq=Liquidity(ds.panel,dates)
    open_px=ds.panel.open.to_numpy(float).reshape(shape)
    traded=ds.frame.eligible.to_numpy(bool).reshape(shape)
    original=ds.frame.target.to_numpy(float).reshape(shape)
    days=dates.strftime('%Y-%m-%d')
    permitted=np.zeros(shape,bool)
    for i,day in enumerate(days):
        state=ds.after[day]
        if risk.REGIMES.get(state['regime'],0)>0:
            permitted[i]=[risk.risk_ok(state['stocks'].get(s)) for s in ds.run.names]
    step,stock=np.indices(shape)
    t0=step+1
    h=ds.cfg['horizon']
    require(h==DESIGN['hold'],'不支援的持有期')
    t1=step+h+1
    adaptive=t1.copy()
    # A stop is observed after the entry open and can only exit at a later opening.
    for lag in reversed(range(1,h)):
        stop=(step+lag<len(days))&~permitted[(step+lag).clip(max=len(days)-1),stock]
        adaptive[stop]=step[stop]+lag+1
    lookup=dates.to_numpy(dtype='datetime64[D]')
    results={}
    audit={}
    for name,last in [('cost',t1),('adaptive',adaptive)]:
        early=name=='adaptive'
        valid=traded&(last<len(days))
        if early:valid &= permitted
        i,j=np.nonzero(valid)
        entry=t0[i,j]
        exit=last[i,j]
        op,op2=open_px[entry,j],open_px[exit,j]
        first=tuple(arr[entry,j] for arr in (liq.adv,liq.sigma,liq.spread))
        final=tuple(arr[exit,j] for arr in (liq.adv,liq.sigma,liq.spread))
        net,hold,gross,units,ok=legs(op,op2,first,final,liq.rates)
        bad=~ds.panel.member.to_numpy(bool).reshape(shape)|~(ds.panel.close.to_numpy(float).reshape(shape)>0)
        prefix=np.vstack([np.zeros(n,int),bad.cumsum(axis=0)])
        # No synthetic corporate exit or credit. A counterfactual without complete marks is unavailable.
        ok &= (prefix[exit+1,j]==prefix[entry,j])
        ids=np.flatnonzero(ok)
        require(len(ids)>0,'沒有成熟標籤')
        picks=ids[np.linspace(0,len(ids)-1,min(161,len(ids)),dtype=int)]
        for k in picks:
            buy=liq.settle('base',op[k],SIZE,0.,liq.history(entry[k],j[k]),0.)
            sell=liq.settle('base',op2[k],0.,buy['filled'],liq.history(exit[k],j[k]),0.)
            real=((op2[k]-op[k])*buy['filled']-math.fsum(buy['fees'].values())-math.fsum(sell['fees'].values()))/SIZE
            require(abs(real-net[k])<1.e-10 and abs(buy['filled']+sell['filled'])<1.e-9,'成交成本核對不符')
        def gather(arr):
            x=np.full(shape,np.nan)
            x[i[ok],j[ok]]=arr[ok]
            return x.ravel()
        stamp=np.full(shape,np.datetime64('NaT','D'))
        stamp[i[ok],j[ok]]=lookup[exit[ok]]
        results[name]=pd.DataFrame(dict(target=gather(net),hold=gather(hold),gross=gather(gross),
                                 label_end=pd.to_datetime(stamp.ravel()),days=gather(exit-entry)))
        r=results[name]
        require((r.target.isna()==r.label_end.isna()).all() and (r.days.dropna()>=1).all(),'標籤時間無效')
        if not early:
            require(np.isfinite(original[i[ok],j[ok]]).all(),'成本標籤超出原評估範圍')
            require(((ds.frame.label_end==r.label_end)|r.label_end.isna()).all(),'成本標籤到期日有變')
        audit[name]=dict(candidates=int(valid.sum()),mature=len(ids),skipped=int(valid.sum()-len(ids)),checked=len(picks),
            earlier=int((r.days<h).sum()),average_days=float(r.days.mean()),median_fee_bp=float(10000*(r.gross-r.target).median()))
    return results,audit
