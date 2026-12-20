"""Run a chosen forecast, estimator change or component blend against ALL precommitted controls."""
from __future__ import annotations
import sys
if __name__=='__main__':
    import runtime
    runtime.configure()
import numpy as np
from ..alpha_lab import protocol
from ..phase11 import experiments
from . import (boundary as b,learning_memory as lm,diagnostic as dg,research_design as rd,probe_core as core,
        execution_lab as ex,goals_lab as goals,crosswalk,models,comparison,retest)
from .boundary import require
MODULES=sorted(set(['forecast_probe','goals_lab',*core.MODULES]))
ALLOWED=('target','learner','blend')
SPEC=dict(training=goals.SPEC,shared_window=dg.ORDER,reference='price and every constituent independently, no respecification',
          cash=ex.POLICY,legacy='13 compatibility criteria, reference is replaced component, qualification always off',
          improvement='all three windows must improve strict and doubled accounts vs each component, maintain or reduce drawdown, beat each component and price in selection and pass original 13, complete strict thin, sufficient lower bound.')
def assess(design,results):
    windows=len(dg.ORDER)
    positive=sum(dg.plus(v['pairs']['average_delta']) for v in results.values())
    advantage=sum(all(dg.plus(a['average_delta']) for a in v['alternatives'].values()) for v in results.values())
    matched=sum(all(a['net'] is not None for a in v['differences'].values()) for v in results.values())
    improved=sum(all(dg.plus(a['net']) for a in v['differences'].values()) for v in results.values())
    pressure=sum(all(dg.plus(a['double']) for a in v['differences'].values()) for v in results.values())
    robust=sum(v['strong'] for v in results.values())
    opposed=sum(dg.plus(v['pairs']['average_delta'])!=dg.plus(v['accounts']['base']['net']) for v in results.values() if v['accounts']['base']['complete'])
    goal=sum((v['target']['signal_vs_goal']['mean'] or 0)>(v['target']['original_vs_goal']['mean'] or 0) for v in results.values()
              if v['target']['signal_vs_goal']['mean'] is not None and v['target']['original_vs_goal']['mean'] is not None)
    state='keep' if robust==windows else 'blocked' if not matched else 'pause' if advantage<2 or improved<2 else 'open'
    family=design['family']
    prior=[]
    if opposed or advantage>improved:prior.append('schedule')
    if advantage<2:prior.append('blend' if family!='blend' else 'learner')
    if pressure<improved or not robust:prior.append('review')
    subject='組合' if family=='blend' else rd.GOAL[design['target']]+'模型'
    short=f"{subject}在 {advantage}/{windows} 段選股勝過所替換的全部對照，在 {improved}/{matched} 段可比帳戶提高費後回報。"
    return dict(state=state,short=short,prioritize=sorted(set(prior)),positive=positive,advantage=advantage,
        comparable=matched,improved=improved,pressure=pressure,opposite=opposed,strong=robust,target_ic=goal,
        why='只保留有證據的分項，暫停原組合。' if state=='pause' else '先處理交收或證據不足。' if state=='blocked' else '繼續尋找反例，保留原驗收流程。')
def work(run,plan,s,proof,choice):
    design=plan['design']
    parents=[design['parent']]
    if design['family']=='blend':parents.append(design['second'])
    name='new_'+plan['key'][:10]
    results={}
    trace=[]
    claims=[]
    tables=[]
    bounds={}
    used=0
    with ex.stream(run,'accounts.jsonl.gz') as fp,ex.stream(run,'paired.jsonl.gz') as file:
        for i,k in enumerate(dg.ORDER):
            window=s[k]
            ds,model=crosswalk.load_window(run,k,window,.058+.295*i,.338+.295*i)
            scores=retest.vectors(window)
            run.note(.144+.295*i,'以事前定義的目標重建訓練資料 · '+lm.SCOPE[k])
            raw,meta,info,labs=goals.predict(ds,model,design,scores)
            replica=[q for q,h in {**model['hashes'],**window['hashes']}.items() if h==info['signal']]
            np.savez_compressed(run.at/(k+'-forecast.npz'),score=raw)
            cal=comparison.Calendar(ds,labs)
            events,q=retest.compare_pair(cal,name,scores['price'],raw,file)
            alts={}
            difference={}
            signal=models.signal(ds,raw)
            feed=ex.Source(ds)
            run.note(.24+.295*i,'對照原分數、相同成交、風控及壓力帳戶 · '+lm.SCOPE[k])
            accounts=retest.books_for(run,feed,signal,ex.BASE_ARMS,name,fp,scope=k)
            checks=[]
            for parent in parents:
                _,comp=retest.compare_pair(cal,name+'~'+parent,scores[parent],raw,file)
                alts[parent]=comp
                old=window['books'][parent]
                difference[parent]=dict(**ex.diff(accounts['base'],old['base']),
                    double=lm.delta(accounts['double']['net'],old['double']['net']),
                    thin=lm.delta(accounts['thin']['net'],old['thin']['net']))
                change=difference[parent]
                checks.append(dg.plus(comp['average_delta']) and dg.plus(change['net']) and
                    dg.plus(change['double']) and dg.plus(change['thin']) and change['drawdown']<=0 and
                    comp['interval'] and comp['interval'][0]>0)
            legacy=retest.old_checks(run,ds,k,signal,events,q,alts[parents[0]],replica,meta['exploratory'],accounts['base'],accounts['double'])
            strong=bool(all(checks) and all(legacy['criteria'].values()) and dg.plus(accounts['double']['net']) and dg.plus(accounts['thin']['net']))
            r=dict(pairs=q,alternatives=alts,ablation=alts[parents[0]],accounts=accounts,differences=difference,training=meta,
                target=info,replica=replica,strong=strong,score_hash=info['signal'],**legacy)
            results[k]=r
            lm.inspect_candidate(claims,proof,name,k,r,accounts,window['books']['price'],window['books'][parents[0]],label=plan['question'])
            if len(parents)>1:
                zz=alts[parents[1]]['average_delta']
                lm.put(claims,'keep' if dg.plus(zz) else 'reject' if zz is not None else 'open',proof,name,k,'第二個分量對照',
                  '相對 '+dg.NAMES[parents[1]]+' 每期 '+dg.bp(zz)+' 基點。','model',details=alts[parents[1]])
            tables.append(dict(期間=lm.SCOPE[k],選股差基點=dg.bp(q['average_delta']),
                 各對照基點=' / '.join(dg.bp(v['average_delta']) for v in alts.values()),
                 嚴格=dg.pct(accounts['base']['net']),雙倍成本=dg.pct(accounts['double']['net']),
                 兼容檢查=str(sum(legacy['criteria'].values()))+'/13',研究層級=legacy['axes']['tier']))
            used+=len(meta['folds'])*(meta['requested']+1)+len(events)*(1+len(parents))+len(experiments.CASES)+len(accounts)+5
            bounds[k]=crosswalk.seal_window(ds)
            del ds,feed,raw,scores,signal,cal,labs
    run.boundary=dict(witness_quotes=0,independent_quotes=0,windows=bounds,new_exposure=False)
    summary=assess(design,results)
    lm.put(claims,{'keep':'keep','open':'open','blocked':'open','pause':'reject'}[summary['state']],proof,name,'small',
        '跨期反證',summary['short'],'identity' if summary['state']=='blocked' else 'window',details=summary)
    return dict(windows=results,name=name,parents=parents),summary,claims,tables,used
def execute(expected):
    return core.perform(expected,ALLOWED,MODULES,SPEC,work,10000)
if __name__=='__main__':
    dg.offline()
    execute(sys.argv[1])
