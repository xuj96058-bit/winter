"""Pre-committed cohort-wide counterexamples for the rank advantage. No name veto or imputed proceeds."""
from __future__ import annotations
from collections import Counter
from itertools import product
import json,gzip,math
import numpy as np
import pandas as pd
from ..alpha_lab import protocol
from .boundary import require,artifact
from . import issuer_clock as issuers,challenge as ch, breadth as wide, campaign, broad_pool as pool
KIND='fusion_issuer'
MODULES=ch.MODULES+['issuer_clock','issuer_study']
ARMS=['price','relative','defensive','lottery']
POLICIES=['known','disclosed','volatility','combined']
CASES=['base','double','thin']
CYCLES=[10,11]
DESIGN=dict(subject='After rank study, does the differential survive removing agreed corporate and low-volatility exposures?',
     roles='application of pre-set risk screens; no use of observed exit tickers, unresolved names, event terms or future membership in signals',
     controls=ARMS,goals=POLICIES,clock=issuers.RULES,cap='same daily weight across four arms within policy only',
     known='identifiable companies only',disclosed='known companies less firms with specified SEC filing in previous 365 calendar days',
     volatility='no issuer screen, annualized 20 session return volatility at least 10 percent, including unlinked issuers',
     combined='known & not flagged & at least 10 percent annualized volatility',double='fixed rankings with doubled costs',
     schedule=CYCLES,cases=CASES,writeoff=False,liquidation='credit no unsourced proceeds',standard=ch.RULES,gate=False)
def masks(ok,known,event,vol):
    sufficient=(vol>=.1)&np.isfinite(vol)
    return dict(known=ok&known,disclosed=ok&known&~event,volatility=ok&sufficient,combined=ok&known&~event&sufficient)
def analyse(schedule,run,ds,known,event):
    indices={s:j for j,s in enumerate(run.names)}
    counts={m:Counter() for m in ARMS}
    for i,row in schedule.items():
        for m in ARMS:
            j=np.array([indices[s] for s in row['plan'][m]])
            rec=counts[m]
            rec.update(positions=len(j),unknown=int((~known[i,j]).sum()),event=int(event[i,j].sum()),
                     low_volatility=int((ds.vol[i,j]<.1).sum()),both=int(((ds.vol[i,j]<.1)&event[i,j]).sum()))
    return {m:dict(c) for m,c in counts.items()}
def basket(run,ds,mask,y,liq,op,forecasts):
    names=np.asarray(run.names)
    start=int(np.flatnonzero(wide.anchors_for(run.cal))[0])
    schedule={}
    counts=[]
    for i in range(start,len(y)-11):
        day=run.cal[i]
        if i%50==0:run.tick()
        allowed=mask[i]
        counts.append(int(allowed.sum()))
        require(allowed.sum()>=20 and all(np.isfinite(f[i,allowed]).all() for f in forecasts.values()),'可比候選不足')
        chosen={m:wide.balanced.choose(names,10,allowed,None if m=='lottery' else forecasts[m][i],day) for m in ARMS}
        v,b=ds.vol[i],ds.beta[i]
        w=min(min(wide.paired.match_budget(j,j,v,b),wide.risk.VOL_LIMIT/wide.risk.SLOTS/v[j].max()) for j in chosen.values())
        require(w>0 and w<=.08+1.e-12,'風險上限錯誤')
        plan={m:dict.fromkeys(names[idx].tolist(),w) for m,idx in chosen.items()}
        values={}
        state=dict(index=i,open=op,label=y[i],liq=liq)
        for m,idx in chosen.items():
            pnl=wide.paired.pnl(state,idx,w)
            values[m]=None if pnl is None else [float((pnl[0]-pnl[1]).sum()),float((pnl[0]-2*pnl[1]).sum())]
        schedule[i]=dict(day=day,offset=(i-start)%10,plan=plan,payoffs=values)
    return schedule,dict(signal_dates=len(schedule),stock_dates=sum(counts),min_count=min(counts),max_count=max(counts))
def outcomes(rows):
    result={}
    for cycle,case in product(CYCLES,CASES):
        path={(r['method'],r['offset']):r for r in rows if r['cycle']==cycle and r['case']==case}
        require(len(path)==cycle*len(ARMS),'缺少帳戶')
        def values(m):
            return [path[m,i]['book']['net'] for i in range(cycle)]
        retention={}
        for m in ARMS:
            series=values(m)
            paired=[a-b for a,b in zip(series,values('price')) if a is not None and b is not None]
            retention[m]=dict(accounts=cycle,complete=sum(v is not None for v in series),paired=len(paired),
                 mean_all=wide.paired.mean(series) if None not in series else None,mean_verified=wide.paired.mean(series),
                 complete_pair_delta=wide.paired.mean(paired),positive_pairs=sum(v>0 for v in paired),
                 positive=sum(v is not None and v>0 for v in series),
                 mean_drawdown=wide.paired.mean(path[m,i]['book']['drawdown'] for i in range(cycle)),
                 full_trades=sum(path[m,i]['book']['trades'] for i in range(cycle) if path[m,i]['book']['matched']))
        result[str(cycle)+'_'+case]=retention
    return result
def evaluate():
    old=campaign.checked(wide.KIND)
    previous=campaign.checked(ch.KIND)
    require(previous['registration']['design']['upstream']==old['signature'],'反證來源不符')
    pre=pool.preflight()
    design=dict(DESIGN,upstream=old['signature'],challenge=previous['signature'])
    with campaign.registered(KIND,'公司申報、低波動與費後排名',old['config'],previous['id'],design,MODULES,2000) as run:
        ch.reserve_archived(run,old,pre)
        days=pd.DatetimeIndex(run.cal)
        known,flagged,logs,audit=issuers.signals(run,days)
        (run.at/'matched-filings.jsonl.gz').write_bytes(gzip.compress(('\n'.join(map(protocol.encode,logs))+'\n').encode(),mtime=0))
        panel,member,info=wide.panel_for(run)
        liq=wide.Liquidity(panel,days)
        ds=wide.features(panel,member,days,run.names,liq,ch.no_external_features())
        y,op=wide.targets_for(panel,ds.eligible,member,liq)
        forecasts=ch.reestimate(run,ds,y,old)
        schedule,compared=ch.build(run,ds,y,liq,op,forecasts,old)
        start=min(schedule)
        audit.update(eligible=int(ds.eligible[start:-11].sum()),known=int((ds.eligible&known)[start:-11].sum()),
                     flagged=int((ds.eligible&flagged)[start:-11].sum()),files=run.src.used)
        positions=analyse(schedule,run,ds,known,flagged)
        feed=ch.Tape(run,panel,liq,start)
        for m,x in positions.items():require(x['positions']==len(schedule)*10,'原始名單長度不符')
        raw=ch.sensitivity(schedule)
        require(raw==previous['isolated']['price'],'原有差額未能重現')
        sets=masks(ds.eligible,known,flagged,ds.vol)
        results={}
        count=0
        total=sum(CYCLES)*len(ARMS)*len(POLICIES)*len(CASES)
        with (run.at/'books.jsonl.gz').open('xb') as fp,gzip.GzipFile(fileobj=fp,mode='wb',compresslevel=4,mtime=0) as stream:
            for policy in POLICIES:
                trial,dims=basket(run,ds,sets[policy],y,liq,op,forecasts)
                views={m:ch.sensitivity(trial,base=m) for m in ARMS if m!='relative'}
                rows=[]
                for cycle,case in product(CYCLES,CASES):
                    run.note(.60+.36*count/total,'全體統一規則 '+policy+'，'+str(cycle)+' 日週期 '+case)
                    for offset,arm in product(range(cycle),ARMS):
                        row=ch.account(run,feed,trial,arm,cycle,offset,case)
                        row['policy']=policy
                        stream.write((protocol.encode(row)+'\n').encode('utf8'))
                        row.pop('series')
                        rows.append(row)
                        count+=1
                results[policy]=dict(available=dims,pairs=views,accounts=outcomes(rows),checked=len(rows),
                    complete=sum(r['book']['matched'] for r in rows),selection=protocol.digest({str(i):r['plan'] for i,r in trial.items()}))
        require(count==total,'試驗數量不符')
        run.note(.98,'分開統計資料覆蓋、逐筆比較及完整現金帳，不補未核實的收購回報')
        # No exit evidence has entered any score or buy, sale, mark, transfer or cash ledger above.
        (run.at/'exit-evidence.json').write_text(protocol.encode(issuers.EXIT_EVIDENCE),encoding='utf8')
        return campaign.close(run,dict(controls=positions,archive=compared,results=results,source_coverage=audit,
             cash_paths=count,complete=sum(v['complete'] for v in results.values()),development_only=True,held_out_opened=False,
             post_selection=True,official_terms_for_audit_only=True,may_use_broker=False),
             count+len(ch.FIT)*8+len(POLICIES)*len(ARMS)*20)
if __name__=='__main__':
    import runtime
    runtime.configure()
    d=evaluate()
    print(d['cash_paths'],d['complete'],d['source_coverage']['matches'],flush=True)
