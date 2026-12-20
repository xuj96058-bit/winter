"""Does the same execution research transfer across the smaller original cohorts?"""
from __future__ import annotations
if __name__=='__main__':
    import runtime
    runtime.configure()
import json,gzip,statistics,math
from collections import Counter
import numpy as np
from ..alpha_lab import protocol
from ..phase11 import contract
from . import (models,material,bridge,diagnostic as diag,retest,method_trial as mt,execution_lab as ex,
    campaign,boundary as b,walk,wide_retest)
from .boundary import require
KIND='fusion_crosswalk'
MODULES=sorted(set(['crosswalk',*wide_retest.MODULES]))
GROUP=('price',*diag.METHODS)
SEEDS=tuple(range(431,455))
SPEC=dict(method=mt.SPEC,blocks='3,3,8 near-equal disjoint blocks from sealed segments, no inter-window prices, cash reset every block',
          intervals=[3,3,8],orders=diag.ORDER,group=GROUP,execution=ex.POLICY,placebo='Within each date shuffle original price scores including non-positives across permitted names. No future price, preserve count, distribution and trading terms.',
          association='Compare strict regime vs fixed original bundles and same-date permuted score nulls; no isolated assignment of market causality',
          seeds=SEEDS,comparability='no imputation; same chronology all choices. The 537-symbol trial overlaps this development data and is not a replicate.',
          attribution='aligned by previous close regime. Daily NAV changes include costs, shocks and exits. Relative weight exposure descriptive.')
def load_window(run,key,source,lo,hi):
    original,win,old=b.baseline(key)
    job=b.Run(key,run.rid,run.signed,run.protocol_hash,original,win,old,run.at)
    job.tick=run.tick
    job.note=lambda progress,msg:run.note(lo+(hi-lo)*progress,key+' · '+msg)
    job.admit()
    model=models.verified(key)
    ds=bridge.Dataset(job,material.verified(key))
    require(ds.tape_hash==model['tape']==source['tape'] and source['boundary']==job.boundary and
        source['dataset']==model['id'] and source['windows']==[ds.days[0],ds.days[-1]],'實驗邊界或行情改動')
    return ds,model
def seal_window(ds):
    require(contract.check(ds.run.key,b.PLAN,tick=ds.run.tick)[0]['signature']==ds.run.doc['signature'],'原研究窗口有變')
    return ds.run.boundary
def permute(scores,seed):
    gen=np.random.default_rng(seed)
    out={}
    for day,values in scores.items():
        names=sorted(values)
        v=[values[k] for k in names]
        out[day]=dict(zip(names,gen.permutation(v).tolist()))
    return out
def schedule(study):
    by={x:{} for x in GROUP}
    with gzip.open(b.artifact(study,'ranks.jsonl.gz'),'rt',encoding='utf8') as f:
        for raw in f:
            row=json.loads(raw)
            if row['variant'] in by:
                by[row['variant']][row['day']]=row.get('delta')
    dates=sorted(by['cost'])
    require(all(sorted(by[k])==dates for k in diag.METHODS),'配對日曆不一致')
    by['price']={d:0. if any(by[k][d] is not None for k in diag.METHODS) else None for d in dates}
    return by
def folded(model):
    entries={}
    for name,v in model['cash'].items():
        account=v['strict/regime']
        fixed=v.get('strict/fixed',dict(net=None,performance_usable=False))
        entries[name]=dict(net=account['net'],fixed=fixed['net'],fixed_valid=fixed['performance_usable'],
              gap=account['first_gap'],gross=account['gross'],dd=account['drawdown'],usable=account['performance_usable'],
              invested_days=account['invested_days'],exposure=account['mean_gross'],identity=model['hashes'].get(name),
              equivalent=account['decision_sha256'])
    full=[r for r in entries.values() if r['usable'] and r['net'] is not None]
    fixed=[r for r in entries.values() if r['fixed_valid'] and r['fixed'] is not None]
    both=[r for r in full if r['fixed'] is not None and r['fixed_valid']]
    unique=list({r['equivalent']:r for r in full}.values())
    return dict(complete=len(full),total=len(entries),positive=sum(q['net']>0 for q in full),
        unique_scores=len(set(r['identity'] for r in full if r['identity'])),unique_decisions=len(unique),
        lacks_static_vector=sum(not bool(r['identity']) for r in full),fixed_unavailable=[k for k,v in model['cash'].items() if 'strict/fixed' not in v],
        positive_distinct=sum(q['net']>0 for q in unique),mean_net=diag.mean(q['net'] for q in unique),
        before_cost_positive=sum(diag.plus(q['gross']) for q in full),fixed_complete=len(fixed),
        fixed_positive=sum(q['fixed']>0 for q in fixed),fixed_common=len(both),
        regime_beats_fixed=sum(q['net']>q['fixed'] for q in both),mean_change=diag.mean(q['net']-q['fixed'] for q in both),
        entries=entries)
def conditions(ds,records):
    result={}
    with gzip.open(b.artifact(records,'books.jsonl.gz'),'rt',encoding='utf8') as file:
        for line in file:
            row=json.loads(line)
            if row['method'] not in GROUP or row['rule']!='base' or not row['complete']:continue
            stats={}
            total=0.
            prev=100000.
            held=0.
            for i,(day,nav,net,exposure,fee,status,reason) in enumerate(row['series']):
                require(day==ds.days[i],'逐日紀錄不符')
                if i>0:
                    state=ds.after[ds.days[i-1]]['regime']
                    x=stats.setdefault(state,dict(days=0,net=0.,fees=0.,prior_exposure=0.,invested=0))
                    x['days']+=1
                    x['net']+=(nav-prev)/100000
                    x['fees']+=fee/100000
                    x['prior_exposure']+=held
                    x['invested']+=int(held>0)
                else:require(nav==prev,'第一日已有持倉')
                total+=(nav-prev)/100000
                prev=nav
                held=exposure
            require(abs(total-row['net'])<1e-8 and abs(sum(q['net'] for q in stats.values())-total)<1e-8,'市況金額不符')
            result[row['method']]=stats
    return result
def negative_control(run,feed,signals,study,fp):
    ref=study['books']['price']['base']
    check=ex.path(feed,signals,'base',tick=run.tick)
    require(check['ledger']==ref['ledger'] and check['decisions']==ref['decisions'],'原價格交易未能重現')
    rows=[]
    for seed in SEEDS:
        v=permute(signals,seed)
        r=ex.path(feed,v,'base',tick=run.tick,trace=True)
        ex.write(fp,dict(seed=seed,**r))
        rows.append(ex.compact(r))
    vals=[r['net'] for r in rows if r['complete']]
    return dict(n=len(rows),usable=len(vals),positive=sum(q>0 for q in vals),mean=diag.mean(vals),
        median=statistics.median(vals) if vals else None,maximum=max(vals,default=None),minimum=min(vals,default=None),
        exposure=diag.mean(r['exposure'] for r in rows),more_than_price=sum(q>ref['net'] for q in vals) if ref['complete'] else None,
        unverified_days=sorted({r['first_gap'] for r in rows if r['first_gap']}))
def evaluate():
    prior=campaign.checked(wide_retest.KIND)
    docs={k:retest.checked(k) for k in diag.ORDER}
    design=dict(SPEC,source_map={k:d['signature'] for k,d in docs.items()},method_check=prior['signature'])
    with campaign.registered(KIND,'三個原窗口的盲排對照及後續分段選題',prior['config'],prior['id'],design,MODULES,6500) as run:
        coverage={}
        histories=[]
        trials=[]
        results={}
        count=0
        summary=[]
        with ex.stream(run,'accounts.jsonl.gz') as fp,ex.stream(run,'shuffle.jsonl.gz') as null:
            for j,key in enumerate(diag.ORDER):
                study=docs[key]
                ds,model=load_window(run,key,study,.025+.31*j,.32+.31*j)
                numbers=retest.vectors(study)
                signals={k:models.signal(ds,numbers[k]) for k in GROUP}
                rows=schedule(study)
                feed=ex.Source(ds)
                blocks=np.array_split(np.arange(len(ds.days)),SPEC['intervals'][j])
                for i,ids in enumerate(blocks):
                    start,end=int(ids[0]),int(ids[-1])+1
                    run.note(.10+.31*j+.14*i/len(blocks),ds.days[start]+' 起，檢查 4 組預測和 9 種持倉規則')
                    count+=walk.evaluate_block(run,feed,signals,rows,start,end,fp,histories,trials,key+'_'+str(i))
                run.note(.25+.31*j,'打亂價格模型當日排序，核對同一市場及持倉規則')
                placebo=negative_control(run,feed,signals['price'],study,null)
                complete=folded(model)
                tags=conditions(ds,study)
                results[key]=dict(original=complete,permuted=placebo,attribution=tags,
                    regimes=dict(Counter(ds.after[d]['regime'] for d in ds.days)))
                summary.append(dict(期間=key,原帳戶盈利=str(complete['positive'])+'/'+str(complete['complete']),
                    不同決策數=complete['unique_decisions'],盲排盈利=str(placebo['positive'])+'/'+str(placebo['usable']),
                    盲排平均=diag.pct(placebo['mean']),無法核實=placebo['n']-placebo['usable']))
                coverage[key]=seal_window(ds)
                del ds,numbers,signals,feed
        report=walk.finish(run,histories,trials)
        run.boundary=dict(witness_quotes=0,independent_quotes=0,windows=coverage,new_exposure=False)
        run.note(.99,'逐段檢查事前選擇、交收與日期隔離')
        return campaign.close(run,dict(summary='原股票池的逐期研究和盲排對照，禁止跨期填補收益。',public_rows=summary,
           **report,tests=results,accounts=count,null_paths=len(SEEDS)*len(docs),blocks=len(histories),
           studies={k:v['id'] for k,v in docs.items()}),count+len(docs)*(1+len(SEEDS))+len(trials)*len(mt.VIEWS))
if __name__=='__main__':
    diag.offline()
    evaluate()
