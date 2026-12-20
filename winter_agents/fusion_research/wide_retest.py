"""Re-open the 537-symbol ranking direction, using only the pre-debited names and dates."""
from __future__ import annotations
if __name__=='__main__':
    import runtime
    runtime.configure()
from collections import Counter
import gc,math
import numpy as np
import pandas as pd
from ..alpha_lab import protocol
from . import (broad_pool as pool,breadth as wide,issuer_study as issuer,issuer_clock as clock,
               challenge as ch,campaign,diagnostic as diag,execution_lab as ex,retest,method_trial as mt,walk)
from .boundary import require

KIND='fusion_wide_retest'
MODULES=sorted(set(['wide_retest','method_trial','walk',*issuer.MODULES,*retest.MODULES]))
METHODS=('price','relative')
DESIGN=dict(subject='same annual rank and price XGBoost models, same dated universe as registered broad cohort',
    exact=ch.RULES,screen=issuer.DESIGN,reference='price',signal='positive raw model score within identical screen, no future outcome filter',
    sessions='2017 train/warmup then 2018-2025. Annual reset panel on combined eligibility, separate full span with and without screen.',
    exposure='no industry-neutral or unverified-sector claim. Market estimated on previous members as in breadth, 95% coverage, rolling 20-session cumulative trend and vol vs prior 63 sessions 75th percentile.',
    execution=ex.POLICY,comparison=mt.SPEC,isolated='same initial 10-session grid, only outcomes maturing in the block; gaps excluded and counted',
    selection='No continuous account is inferred from the short blocks. Full rows kept separately even when incomplete.',
    risk='No use of market or beta from outside the previously admitted development cohort. No unobserved exit credit.')
def regimes(market):
    series=pd.Series(market)
    with np.errstate(invalid='ignore',divide='ignore'):
        trend=np.expm1(np.log1p(series).rolling(20).sum()).to_numpy()
    vol=series.rolling(20).std()
    threshold=vol.shift(1).rolling(63).quantile(.75).to_numpy()
    return [('up' if t>=0 else 'down')+('_stress' if v>q else '_calm')
             if math.isfinite(t) and math.isfinite(v) and math.isfinite(q) and min(v,q)>1e-10 else 'unknown'
            for t,v,q in zip(trend,vol.to_numpy(),threshold)]
class Feed(ex.Source):
    def __init__(self,run,panel,liq,start,ds,member):
        self.tape=ch.Tape(run,panel,liq,start)
        self.events=self.tape.events
        self.refs={}
        self.days=run.cal
        self.states={}
        self.sectors={}
        status=regimes(ds.market)
        for i in range(start,len(self.days)):
            if i%100==0:run.tick()
            day=self.days[i]
            self.sectors[day]={}
            eligible=member[i]&np.isfinite(self.tape.close[i])&(self.tape.close[i]>0)
            stats={run.names[j]:dict(vol=float(ds.vol[i,j]) if np.isfinite(ds.vol[i,j]) else None,
                         beta=float(ds.beta[i,j]) if np.isfinite(ds.beta[i,j]) else None) for j in np.flatnonzero(eligible)}
            self.states[day]=dict(day=day,regime=status[i],scope='full',stocks=stats)
    def quotes(self,t,symbols):
        return self.tape.quotes(t,symbols)
def scores(run,forecasts,mask,start):
    result={name:{} for name in METHODS}
    for i in range(start,len(run.cal)):
        idx=np.flatnonzero(mask[i])
        for name in METHODS:
            values=forecasts[name][i]
            require(np.isfinite(values[idx]).all(),'股票排名缺少可用預測')
            result[name][run.cal[i]]={run.names[j]:float(values[j]) for j in idx}
    return result
def paired(schedule):
    gaps={name:{} for name in METHODS}
    for row in schedule.values():
        if row['offset']:continue
        a,b=row['payoffs']['relative'],row['payoffs']['price']
        ok=a is not None and b is not None
        gaps['relative'][row['day']]=a[0]-b[0] if ok else None
        gaps['price'][row['day']]=0. if ok else None
    return gaps

def evaluate():
    old=campaign.checked(wide.KIND)
    prev=campaign.checked(ch.KIND)
    registered=campaign.checked(issuer.KIND)
    require(prev['registration']['design']['upstream']==old['signature'] and
        registered['registration']['design']['challenge']==prev['signature'],'先前排名研究的登記不符')
    pre=pool.preflight()
    design=dict(DESIGN,upstream=old['signature'],issuer=registered['signature'],challenge=prev['signature'])
    with campaign.registered(KIND,'537 個證券代碼的選股、交易及逐年決策對照',old['config'],registered['id'],design,MODULES,50000) as run:
        ch.reserve_archived(run,old,pre)
        require(len(run.names)==537,'股票範圍不同')
        days=pd.DatetimeIndex(run.cal)
        known,flagged,logs,audit=clock.signals(run,days)
        del logs
        panel,member,info=wide.panel_for(run)
        liq=wide.Liquidity(panel,days)
        ds=wide.features(panel,member,days,run.names,liq,ch.no_external_features())
        y,op=wide.targets_for(panel,ds.eligible,member,liq)
        forecasts=ch.reestimate(run,ds,y,old)
        np.savez_compressed(run.at/'annual.npz',**{k:forecasts[k] for k in METHODS})
        schedule,reproduced=ch.build(run,ds,y,liq,op,forecasts,old)
        start=min(schedule)
        raw=ch.sensitivity(schedule)
        require(raw==prev['isolated']['price'],'排名重測與原逐日配對不一致')
        del schedule
        combined=issuer.masks(ds.eligible,known,flagged,ds.vol)['combined']
        trial,coverage=issuer.basket(run,ds,combined,y,liq,op,forecasts)
        tested=ch.sensitivity(trial)
        require(tested==registered['results']['combined']['pairs']['price'],'原申報篩選配對有變')
        gaps=paired(trial)
        del trial,y,op,known,flagged
        np.savez_compressed(run.at/'eligible.npz',original=ds.eligible,screened=combined)
        feed=Feed(run,panel,liq,start,ds,member)
        del panel,member,liq
        gc.collect()
        count=0
        span={}
        history=[]
        trials=[]
        with ex.stream(run,'accounts.jsonl.gz') as fp:
            signals=scores(run,forecasts,combined,start)
            byyear=ex.days_by_year(run.cal)
            for i,year in enumerate(range(2018,2026)):
                first,end=byyear[str(year)]
                require(first>=start and (year!=2018 or first==start),'年份劃分錯誤')
                run.note(.60+i*.034,str(year)+' 年先寫下決策，再驗算固定預測的交易組合')
                count+=walk.evaluate_block(run,feed,signals,gaps,first,end,fp,history,trials,str(year))
            results=walk.finish(run,history,trials)
            for label,mask in [('combined',combined),('original',ds.eligible)]:
                if label=='original':
                    del signals
                    gc.collect()
                    signals=scores(run,forecasts,mask,start)
                span[label]={}
                for name in METHODS:
                    rules=ex.VARIANTS if label=='combined' else ex.BASE_ARMS
                    run.note(.88+.025*sum(len(x) for x in span.values()),'核對連續 8 年嚴格帳戶 · '+label+' · '+name)
                    span[label][name]=retest.books_for(run,feed,signals[name],rules,name,fp,start=start,scope=label)
                    count+=len(rules)
        days_used=Counter(z['regime'] for z in feed.states.values())
        require(sum(days_used.values())==len(run.cal)-start and len(trials)==7 and len(history)==8,'期間長度不符')
        annual=[dict(年份=t['begin'][:4],研究組合=t['actions']['C']['pair'],研究回報=diag.pct(t['actions']['C']['net']),
             固定價格=diag.pct(t['actions']['fixed']['net']),只改模型=diag.pct(t['actions']['A']['net']),
             只改交易=diag.pct(t['actions']['B']['net'])) for t in trials]
        run.note(.99,'核對選題資訊截止日和完整帳戶，缺口不估算')
        return campaign.close(run,dict(summary='重現擴展排名，按年重設本金，並獨立核對全段帳。歷史開發重播。',public_rows=annual,
             **results,initial=raw,screened=tested,coverage=coverage,archived_anchors=reproduced,
             archives=[old['id'],prev['id'],registered['id']],universe=len(run.names),folds=8,model_fits=8*len(ch.FIT),
             account_count=count,span=span,regime_days=dict(days_used),continuous_years=8,sector_neutral=False,
             screened_accounts_only_in_walk=True,years=[run.cal[start],run.cal[-1]],reuses_prior_development=True),
             int(count+len(ch.FIT)*8+len(ch.ARMS)*raw['anchors']+len(issuer.ARMS)*tested['anchors']+len(trials)*len(mt.VIEWS)))
if __name__=='__main__':
    diag.offline()
    evaluate()
