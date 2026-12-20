"""Pairs are chosen on the signal calendar BEFORE looking at either endpoint."""
from __future__ import annotations
import math, hashlib
from collections import Counter,defaultdict
import numpy as np
import pandas as pd
from ..phase11 import portfolio_risk as risk
from ..alpha_lab import protocol
from ..alpha_lab.phase10.ten_exec_cost import Liquidity,CAPITAL
from .targets import fee
from .boundary import require

DESIGN=dict(anchor=10,entry=1,exit=11,min_stocks=8,slots=10,gross_ceiling=.8,vol_limit=risk.VOL_LIMIT,
    beta_limit=risk.BETA_LIMIT,bootstrap=1000,block=3,seed=protocol.SEED,
    signal='common formula-passing permitted names, exact forecast-days and price control',
    matched='long-only equal notional, identical gross, shared worst estimated risk cap, no score threshold',
    outcome='round-trip at two actual opens, cost by exact leg and lagged liquidity, no netting',
    attribution='cash replacement of each name in turn, no replenishment',
    neutrality='cross-sectionally partial out contemporaneously reported industry and beta from both ranks',
    caveat='development-only, overlapping models, no multiplicity-adjusted evidence, unresolved dates quarantined')
def mean(seq):
    rows=[float(x) for x in seq if x is not None and np.isfinite(x)]
    return float(np.mean(rows)) if rows else None
def interval(values):
    v=np.asarray(values,float)
    if len(v)<12:return None
    b=DESIGN['block']
    # Moving circular blocks of neighbouring non-overlapping anchors, no bootstrap across windows.
    rng=np.random.default_rng(DESIGN['seed'])
    a=rng.integers(0,len(v),(DESIGN['bootstrap'],math.ceil(len(v)/b)))
    ids=((a[:,:,None]+np.arange(b))%len(v)).reshape(DESIGN['bootstrap'],-1)[:,:len(v)]
    return np.quantile(v[ids].mean(axis=1),[.025,.975]).tolist()
def correlation(ranks):
    denom=np.linalg.norm(ranks,axis=0)
    if not (denom>1.e-9).all():return None
    return float(np.clip(ranks[:,0]@ranks[:,1]/(denom[0]*denom[1]),-1.,1.))
def ranks(pred,real,beta,sectors):
    valid=np.isfinite(pred)&np.isfinite(real)
    if int(valid.sum())<DESIGN['min_stocks']:return None,None,0
    def rank(mask):
        v=pd.DataFrame({'a':pred[mask],'b':real[mask]}).rank().to_numpy(float)
        return v-v.mean(axis=0)
    raw=correlation(rank(valid))
    complete=valid&np.isfinite(beta)&(sectors!='')
    count=int(complete.sum())
    if count<DESIGN['min_stocks']:return raw,None,count
    cats,id=np.unique(sectors[complete],return_inverse=True)
    x=np.column_stack([np.eye(len(cats))[id],beta[complete]])
    v=rank(complete)
    coef,_,dof,_=np.linalg.lstsq(x,v,rcond=None)
    if count-int(dof)<4:return raw,None,count
    return raw,correlation(v-x@coef),count
def match_budget(left,right,vol,beta):
    """Equal gross. Both baskets satisfy the same ex-ante absolute risk constraints."""
    total=min(len(left),len(right))
    if not total:return 0.
    cost=min(DESIGN['gross_ceiling']/total,risk.MAX_NAME)
    for idx in (left,right):
        cost=min(cost,risk.VOL_LIMIT/max(1.e-10,float(vol[idx].sum())),
                 risk.BETA_LIMIT/max(1.e-10,float(np.abs(beta[idx]).sum())))
    return cost
def order(score,ids,k):
    # Sorted input symbols break exact ties lexicographically.
    return ids[np.argsort(-score[ids],kind='stable')[:k]]
def pnl(ds0,chosen,weight):
    i,j=ds0['index'],chosen
    op,op2=ds0['open'][i+1,j],ds0['open'][i+11,j]
    if not (np.isfinite(ds0['label'][j]).all() and (op>0).all() and (op2>0).all()):return None
    liq=ds0['liq']
    units=weight*CAPITAL/op
    gross=units*(op2-op)/CAPITAL
    charge=np.zeros_like(gross)
    for t,px,sell in [(i+1,op,False),(i+11,op2,True)]:
        adv=liq.adv[t,j]
        if not (units*px<=adv*liq.rates['participation']).all():return None
        charge+=fee(px,units,adv,liq.sigma[t,j],liq.spread[t,j],liq.rates,selling=sell)/CAPITAL
    if not (np.isfinite(gross).all() and np.isfinite(charge).all() and charge.sum()+weight*len(j)<1.):return None
    return gross,charge

class Calendar:
    def __init__(self,ds,labels):
        self.ds=ds
        self.names=np.asarray(ds.run.names,dtype=str)
        self.n=len(self.names)
        self.shape=(len(ds.panel)//self.n,self.n)
        self.offset=self.shape[0]-len(ds.days)
        self.days=ds.days
        self.label=labels['cost'].target.to_numpy(float).reshape(self.shape)
        self.open=ds.panel.open.to_numpy(float).reshape(self.shape)
        self.liq=Liquidity(ds.panel,pd.DatetimeIndex(ds.panel.day.unique()))
        self.context=[]
        self.rows=0
        for a in range(0,len(self.days),DESIGN['anchor']):
            i=a+self.offset
            day=self.days[a]
            prior=ds.after[day]
            stats=prior['stocks']
            vols=np.array([(stats.get(s) or {}).get('vol') for s in self.names],float)
            beta=np.array([(stats.get(s) or {}).get('beta') for s in self.names],float)
            sector=np.array([ds.sectors[day].get(s) or '' for s in self.names])
            ready=np.array([s in ds.permitted[day] for s in self.names],bool)
            self.context.append(dict(day=day,index=i,open=self.open,ready=ready,sector=sector,regime=prior['regime'],
                      beta=beta,vol=vols,liq=self.liq,label=self.label[i]))
    def compare(self,variant,base,score):
        x=np.asarray(score,float).reshape(self.shape)
        y=np.asarray(base,float).reshape(self.shape)
        records=[]
        for state in self.context:
            i=state['index']
            day=state['day']
            b,v=state['beta'],state['vol']
            mask=state['ready']&np.isfinite(x[i])&np.isfinite(y[i])
            common=np.flatnonzero(mask)
            real=state['label']
            row=dict(variant=variant,day=day,regime=state['regime'],year=day[:4],common=len(common),
                    labeled=int(np.isfinite(real[common]).sum()),status='pending',neutral_n=0)
            records.append(row)
            if i+11>=self.shape[0]:
                row['status']='not_mature'
                continue
            if len(common)<DESIGN['min_stocks']:
                row['status']='few_candidates'
                continue
            for tag,z in [('model',x[i]),('base',y[i])]:
                row[tag+'_ic'],row[tag+'_neutral_ic'],row['neutral_n']=ranks(z[mask],real[mask],b[mask],state['sector'][mask])
            ids=np.flatnonzero(mask&np.isfinite(b)&np.isfinite(v)&(v>0))
            row['eligible']=len(ids)
            if len(ids)<DESIGN['min_stocks']:
                row['status']='risk_unknown'
                continue
            k=min(DESIGN['slots'],len(ids)//2)
            left=order(x[i],ids,k)
            right=order(y[i],ids,k)
            w=match_budget(left,right,v,b)
            require(w>0 and w*k<=DESIGN['gross_ceiling']+1.e-10,'共同預算錯誤')
            row.update(stocks=k,weight=w,exposure=w*k,overlap=len(set(left)&set(right)),status='outcome_unavailable',
                       selected=','.join(self.names[left]),control=','.join(self.names[right]))
            pa,pb=pnl(state,left,w),pnl(state,right,w)
            if pa is None or pb is None:continue
            contributions=Counter()
            for tag,j,(gross,fees),sign in [('model',left,pa,1.),('base',right,pb,-1.)]:
                net=gross-fees
                row[tag+'_gross']=float(gross.sum())
                row[tag+'_net']=float(net.sum())
                row[tag+'_fee']=float(fees.sum())
                row[tag+'_beta']=float(w*b[j].sum())
                row[tag+'_vol_bound']=float(w*v[j].sum())
                require(abs(row[tag+'_beta'])<=risk.BETA_LIMIT+1.e-10 and row[tag+'_vol_bound']<=risk.VOL_LIMIT+1.e-10,
                        '超過共同風險預算')
                for s,amount in zip(self.names[j],net):contributions[str(s)]+=float(sign*amount)
            gap=row['model_net']-row['base_net']
            require(abs(sum(contributions.values())-gap)<1.e-10,'個股差異核對失敗')
            row.update(status='paired',delta=gap,double_delta=gap-row['model_fee']+row['base_fee'],
                       raw_delta=row['model_gross']-row['base_gross'],contribution=dict(contributions))
        return records,summarise(records)
def summarise(rows):
    valid=[r for r in rows if r.get('status')=='paired']
    pnl0=[r['delta'] for r in valid]
    fiscal=defaultdict(list)
    regime=defaultdict(list)
    by_stock=Counter()
    for r in valid:
        by_stock.update(r['contribution'])
        fiscal[r['year']].append(r['delta'])
        regime[r['regime']].append(r['delta'])
    leader=by_stock.most_common(1)
    gains=sum(max(0,x) for x in by_stock.values())
    influence={s:(math.fsum(pnl0)-val)/len(valid) for s,val in sorted(by_stock.items())} if valid else {}
    def breakdown(x):
        return {k:dict(days=len(v),avg=mean(v),win_rate=mean([r>0 for r in v])) for k,v in sorted(x.items())}
    def rank_summary(k):
        eligible=[r for r in rows if r.get('model_'+k) is not None and r.get('base_'+k) is not None]
        return dict(days=len(eligible),model=mean(r['model_'+k] for r in eligible),price=mean(r['base_'+k] for r in eligible),
                    increment=mean(r['model_'+k]-r['base_'+k] for r in eligible))
    return dict(calendar=len(rows),statuses=dict(Counter(r['status'] for r in rows)),
        available=sum(r['common'] for r in rows),mature=sum(r['labeled'] for r in rows),
        pairs=len(valid),dates_hash=protocol.digest([r['day'] for r in valid]),ic=rank_summary('ic'),
        neutral=rank_summary('neutral_ic'),average_delta=mean(pnl0),interval=interval(pnl0),
        raw_delta=mean(r['raw_delta'] for r in valid),stress_delta=mean(r['double_delta'] for r in valid),
        mean_gross=mean(r['exposure'] for r in valid),fraction_better=mean(r>0 for r in pnl0),
        annual=breakdown(fiscal),regime=breakdown(regime),
        positive_years=sum(mean(v)>0 for v in fiscal.values()),stock_count=len(by_stock),
        main_stock=leader[0][0] if leader and gains>0 else None,
        largest_share=max(0.,leader[0][1])/gains if gains>0 else None,
        min_deleted=min(influence.values(),default=None),
        mean_abs_beta_difference=mean(abs(r['model_beta']-r['base_beta']) for r in valid),
        mean_vol_bound=mean(r['model_vol_bound'] for r in valid),
        control_vol_bound=mean(r['base_vol_bound'] for r in valid))
